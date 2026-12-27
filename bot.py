import asyncio
import gc
import hashlib
import html
import io
import logging
import os
import re
import time
from collections import defaultdict
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    BusinessConnection,
    BusinessMessagesDeleted,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import config
import database as db
import security
import tools
from groups import group_night_worker, groups_router
from panel import PRESET_TEXTS, generate_html_history, is_xhronos_active, panel_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

bot = Bot(token=config.BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

debug_router = Router()


@debug_router.message(F.chat.type == "private")
async def debug_rejected_dm(msg: Message):
    uid = msg.from_user.id if msg.from_user else 0
    logging.warning(
        f"[DEBUG] Сообщение в ЛС от ID={uid} проигнорировано фильтром! "
        f"OWNER_ID={config.OWNER_ID}. Текст: {msg.text}"
    )


user_cooldowns: dict[int, float] = {}
trigger_cooldowns: dict[int, float] = {}
lockdown_cooldowns: dict[int, float] = {}
active_checks: set[int] = set()
flood_tracker: dict[int, list[float]] = defaultdict(list)
media_flood_tracker: dict[int, list[float]] = defaultdict(list)
_last_ram_warn: float = 0.0

TOPIC_CATEGORIES = {
    "threats": "Угрозы и Карантин",
    "deleted": "Удалённые",
    "edits": "Правки",
    "contacts": "Контакты и Спуфинг",
    "system": "Бэкапы и Система",
}


def build_incident_kb(user_id: int) -> InlineKeyboardMarkup:
    trusted = db.is_trusted(user_id)
    muted = db.is_muted(user_id)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="[-] Убрать довер." if trusted else "[+] Доверить", callback_data=f"inc:trust:{user_id}"),
            InlineKeyboardButton(text="[+] Размутить" if muted else "[!] Мут", callback_data=f"inc:mute:{user_id}"),
        ],
        [
            InlineKeyboardButton(text="Досье CRM", callback_data=f"crm:view:{user_id}"),
            InlineKeyboardButton(text="HTML-архив", callback_data=f"crm:act:html:{user_id}"),
        ],
    ])


def resolve_log_destination(category: str) -> tuple[int, int | None]:
    route = db.get_log_route(category)
    if route:
        return route[0], (route[1] if route[1] != 0 else None)
    return (config.LOG_CHANNEL_ID if config.LOG_CHANNEL_ID != 0 else config.OWNER_ID), None


async def send_log(text: str, category: str = "system", reply_markup: InlineKeyboardMarkup | None = None):
    chat_id, thread_id = resolve_log_destination(category)
    try:
        await bot.send_message(chat_id, text, message_thread_id=thread_id, reply_markup=reply_markup, parse_mode="HTML")
    except Exception as e:
        logging.warning(f"Ошибка отправки лога ({category}): {e}")
        if chat_id != config.OWNER_ID:
            try:
                await bot.send_message(config.OWNER_ID, text, reply_markup=reply_markup, parse_mode="HTML")
            except Exception:
                pass


def estimate_account_age(user_id: int) -> str:
    if user_id < 500_000_000:
        return "Старый (до 2018)"
    if user_id < 1_500_000_000:
        return "Средний (2018-2020)"
    if user_id < 5_500_000_000:
        return "Свежий (2021-2023)"
    return "Новый (2024-2026+)"


def parse_duration(token: str) -> int | None:
    m = re.fullmatch(r"(\d+)([smhd])", token.lower().strip())
    if not m:
        return None
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


async def safe_delete_business_msg(conn_id: str, msg_ids: list[int]):
    for i in range(0, len(msg_ids), 100):
        try:
            await bot.delete_business_messages(business_connection_id=conn_id, message_ids=msg_ids[i : i + 100])
        except Exception as e:
            logging.warning(f"Не удалось удалить сообщения: {e}")


async def safe_read_business_msg(conn_id: str, chat_id: int, msg_id: int):
    if not db.get_bool_setting("mod_auto_read_spam", True):
        return
    try:
        await bot.read_business_message(business_connection_id=conn_id, chat_id=chat_id, message_id=msg_id)
    except Exception:
        pass


async def send_macro_to_chat(conn_id: str, chat_id: int, macro_data: tuple[str, str, str | None], peer_name: str = "", peer_username: str = ""):
    raw_content, mtype, fid = macro_data
    content = tools.format_template(raw_content or "", peer_name, peer_username)
    if mtype == "text" or not fid:
        await bot.send_message(chat_id=chat_id, text=content, business_connection_id=conn_id)
    elif mtype == "photo":
        await bot.send_photo(chat_id=chat_id, photo=fid, caption=content or None, business_connection_id=conn_id)
    elif mtype == "document":
        await bot.send_document(chat_id=chat_id, document=fid, caption=content or None, business_connection_id=conn_id)
    elif mtype == "video":
        await bot.send_video(chat_id=chat_id, video=fid, caption=content or None, business_connection_id=conn_id)
    elif mtype == "voice":
        await bot.send_voice(chat_id=chat_id, voice=fid, caption=content or None, business_connection_id=conn_id)


# ================= ФОНОВЫЕ ВОРКЕРЫ =================
async def reminder_worker():
    while True:
        try:
            for _, chat_id, target_name, rtext in db.pop_due_reminders():
                await send_log(f"[НАПОМИНАНИЕ] ({html.escape(target_name)}, <code>{chat_id}</code>):\n{html.escape(rtext)}", category="system")
        except Exception as e:
            logging.error(f"reminder_worker: {e}")
        await asyncio.sleep(5)


async def scheduled_worker():
    while True:
        try:
            for _, conn_id, chat_id, text_content in db.pop_due_scheduled():
                try:
                    await bot.send_message(chat_id=chat_id, text=text_content, business_connection_id=conn_id)
                except Exception as e:
                    logging.warning(f"Ошибка отложенной отправки в {chat_id}: {e}")
        except Exception as e:
            logging.error(f"scheduled_worker: {e}")
        await asyncio.sleep(5)


async def send_daily_digest():
    stats = db.get_today_stats()
    open_tasks = db.get_open_tasks(5)
    _, _, open_cnt, k_cnt = db.get_runtime_counts()
    task_lines = "\n".join(f"  - [{html.escape(p)}] {html.escape(t)}" for _, p, t in open_tasks) or "  <i>Открытых задач нет</i>"
    text = (
        f"<b>Ежедневный дайджест XHronos {config.VERSION}</b>\n\n"
        f"- Проверено сообщений: <b>{stats['checked']}</b>\n"
        f"- Угроз заблокировано: <b>{stats['threats']}</b>\n"
        f"- Удалений перехвачено: <b>{stats['deleted']}</b>\n"
        f"- Новых контактов: <b>{stats['new_users']}</b> (всего в CRM: {k_cnt})\n"
        f"- БД: <code>{db.get_db_size_mb()} МБ</code>\n\n"
        f"<b>Открытые задачи ({open_cnt}):</b>\n{task_lines}"
    )
    await send_log(text, category="system")


async def schedule_worker():
    while True:
        try:
            now_dt = datetime.now()
            today_str = now_dt.strftime("%Y-%m-%d")
            if db.get_bool_setting("mod_daily_digest", True) and now_dt.hour >= 21:
                if db.get_setting("last_digest_date", "") != today_str:
                    db.set_setting("last_digest_date", today_str)
                    await send_daily_digest()

            is_weekend = now_dt.weekday() >= 5
            if db.get_bool_setting("weekend_enabled", False):
                w_applied = db.get_bool_setting("weekend_applied", False)
                if is_weekend and not w_applied:
                    db.set_setting("preset", "weekend")
                    db.set_setting("msg2_text", PRESET_TEXTS["weekend"][1])
                    db.set_setting("weekend_applied", "1")
                    await asyncio.sleep(60)
                    continue
                if not is_weekend and w_applied:
                    db.set_setting("preset", "std")
                    db.set_setting("msg2_text", PRESET_TEXTS["std"][1])
                    db.set_setting("weekend_applied", "0")

            if db.get_bool_setting("night_enabled", False) and not (db.get_bool_setting("weekend_enabled", False) and is_weekend):
                hour = now_dt.hour
                s_h, e_h = int(db.get_setting("night_start", "23")), int(db.get_setting("night_end", "8"))
                in_night = (hour >= s_h or hour < e_h) if s_h > e_h else (s_h <= hour < e_h)
                n_applied = db.get_bool_setting("night_applied", False)
                if in_night and not n_applied:
                    db.set_setting("preset", "sleep")
                    db.set_setting("msg2_text", PRESET_TEXTS["sleep"][1])
                    db.set_setting("night_applied", "1")
                elif not in_night and n_applied:
                    db.set_setting("preset", "std")
                    db.set_setting("msg2_text", PRESET_TEXTS["std"][1])
                    db.set_setting("night_applied", "0")
        except Exception as e:
            logging.error(f"schedule_worker: {e}")
        await asyncio.sleep(60)


async def ram_guard_worker():
    global _last_ram_warn
    while True:
        await asyncio.sleep(300)
        if not db.get_bool_setting("mod_ram_guard", True):
            continue
        try:
            if os.path.isfile("/proc/self/status"):
                rss_mb = 0.0
                with open("/proc/self/status", "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("VmRSS:"):
                            rss_mb = int(line.split()[1]) / 1024.0
                            break
                if rss_mb >= config.RAM_WARN_MB:
                    security.clear_runtime_caches()
                    flood_tracker.clear()
                    media_flood_tracker.clear()
                    gc.collect()
                    now = time.time()
                    if now - _last_ram_warn > 3600:
                        _last_ram_warn = now
                        await send_log(
                            f"[RAM-GUARD] Память достигла <code>{rss_mb:.1f} МБ</code> (порог {config.RAM_WARN_MB} МБ). Кэши сброшены.",
                            category="system",
                        )
        except Exception as e:
            logging.warning(f"ram_guard_worker: {e}")


async def auto_maintenance_worker():
    while True:
        await asyncio.sleep(24 * 3600)
        try:
            ret_days = int(db.get_setting("retention_days", "30"))
            grp_days = int(db.get_setting("group_retention_days", "10"))
            if ret_days > 0 or grp_days > 0:
                removed = await asyncio.to_thread(db.prune_old_messages, ret_days, grp_days)
                if removed:
                    logging.info(f"Авто-ротация: удалено {removed} старых записей.")
            db_mb = db.get_db_size_mb()
            if db_mb >= config.DB_WARN_MB:
                await send_log(f"[DISK-GUARD] Размер БД достиг <code>{db_mb} МБ</code>. Рекомендуется очистка в панели.", category="system")
        except Exception as e:
            logging.warning(f"Ошибка авто-ротации: {e}")

        if db.get_bool_setting("mod_auto_backup", True):
            try:
                raw_zip = await asyncio.to_thread(db.create_db_backup_bytes)
                fname = f"xhronos_auto_{datetime.now().strftime('%Y%m%d')}.zip"
                chat_id, tid = resolve_log_destination("system")
                await bot.send_document(chat_id, BufferedInputFile(raw_zip, filename=fname), caption="Ежедневный авто-бэкап БД XHronos.", message_thread_id=tid)
            except Exception as e:
                logging.warning(f"Ошибка авто-бэкапа: {e}")


# ================= ТОПИКИ В СУПЕРГРУППЕ =================
@dp.message(Command("setup_topics"), F.chat.type.in_({"group", "supergroup"}), F.from_user.id == config.OWNER_ID)
async def cmd_setup_topics(msg: Message):
    if not msg.chat.is_forum:
        await msg.reply("[!] Включите 'Темы (Topics)' в настройках группы и выдайте боту права админа.")
        return
    created = []
    for cat, title in TOPIC_CATEGORIES.items():
        try:
            topic = await bot.create_forum_topic(chat_id=msg.chat.id, name=title)
            db.set_log_route(cat, msg.chat.id, topic.message_thread_id)
            created.append(f"- {title} (ID: <code>{topic.message_thread_id}</code>)")
        except Exception as e:
            created.append(f"- [ERR] {title}: {e}")
    await msg.reply("[OK] <b>Топики настроены:</b>\n" + "\n".join(created), parse_mode="HTML")


@dp.message(Command("bind"), F.chat.type.in_({"group", "supergroup"}), F.from_user.id == config.OWNER_ID)
async def cmd_bind_topic(msg: Message):
    parts = (msg.text or "").split()
    if len(parts) < 2 or parts[1] not in TOPIC_CATEGORIES:
        await msg.reply(f"Использование: <code>/bind категория</code> ({', '.join(TOPIC_CATEGORIES.keys())})", parse_mode="HTML")
        return
    db.set_log_route(parts[1], msg.chat.id, msg.message_thread_id or 0)
    await msg.reply(f"[OK] Категория <b>{TOPIC_CATEGORIES[parts[1]]}</b> привязана к этому топику.", parse_mode="HTML")


# ================= BUSINESS API =================
@dp.business_connection()
async def on_business_connection(connection: BusinessConnection):
    if connection.user.id != config.OWNER_ID:
        return
    if connection.is_enabled:
        r = connection.rights
        del_own = "OK" if (r and r.can_delete_sent_messages) else "NO"
        del_all = "OK" if (r and r.can_delete_all_messages) else "NO"
        read_ok = "OK" if (r and r.can_read_messages) else "NO"
        await send_log(
            f"<b>XHronos {config.VERSION} подключен!</b>\n"
            f"- Удаление своих: [{del_own}] | Удаление чужих: [{del_all}] | Чтение: [{read_ok}]",
            category="system",
        )
    else:
        await send_log(f"[!] Бот <b>XHronos {config.VERSION}</b> отключен.", category="system")


async def check_and_send_trigger(msg: Message):
    if not db.get_bool_setting("mod_triggers", True):
        return
    text_lower = (msg.text or "").lower()
    if not text_lower or (time.time() - trigger_cooldowns.get(msg.from_user.id, 0)) < 60:
        return
    peer_name = msg.from_user.full_name
    peer_uname = msg.from_user.username or ""
    for _, kw, reply_text, macro_trig in db.list_auto_triggers():
        if kw in text_lower:
            trigger_cooldowns[msg.from_user.id] = time.time()
            if macro_trig:
                mdata = db.get_macro(macro_trig)
                if mdata:
                    await send_macro_to_chat(msg.business_connection_id, msg.chat.id, mdata, peer_name, peer_uname)
                    break
            if reply_text:
                formatted = tools.format_template(reply_text, peer_name, peer_uname)
                await bot.send_message(chat_id=msg.chat.id, text=formatted, business_connection_id=msg.business_connection_id)
            break


async def maybe_send_first_greeting(msg: Message, is_new: bool):
    if is_new and db.get_bool_setting("mod_first_greeting", False):
        greet = db.get_setting("first_greeting_text")
        if greet:
            formatted = tools.format_template(greet, msg.from_user.full_name, msg.from_user.username or "")
            await bot.send_message(chat_id=msg.chat.id, text=formatted, business_connection_id=msg.business_connection_id)


async def handle_quarantine(msg: Message, msg1_id: int | None, msg2_time: float) -> bool:
    if not (db.get_bool_setting("mod_quarantine", False) and security.has_links_or_files(msg)):
        return False
    user_id, conn_id, chat_id = msg.from_user.id, msg.business_connection_id, msg.chat.id
    username = f"@{msg.from_user.username}" if msg.from_user.username else msg.from_user.full_name

    await safe_delete_business_msg(conn_id, [msg.message_id])
    await safe_read_business_msg(conn_id, chat_id, msg.message_id)
    qid = db.save_quarantine_item(conn_id, chat_id, user_id, username, msg)
    if msg1_id:
        await safe_delete_business_msg(conn_id, [msg1_id])

    msg2 = await bot.send_message(
        chat_id=chat_id,
        text=f"XHronos {config.VERSION}: Вложение/ссылка помещены в карантин до подтверждения пользователем.",
        business_connection_id=conn_id,
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="[+] Пропустить ко мне", callback_data=f"quar:allow:{qid}"),
        InlineKeyboardButton(text="[!] Блок + Мут", callback_data=f"quar:block:{qid}"),
    ]])
    preview = html.escape((msg.text or msg.caption or "[Файл/Медиа]")[:200])
    await send_log(f"[КАРАНТИН] От: {html.escape(username)} (<code>{user_id}</code>)\n<i>{preview}</i>", category="threats", reply_markup=kb)
    await asyncio.sleep(msg2_time)
    await safe_delete_business_msg(conn_id, [msg2.message_id])
    return True


async def run_xhronos_sequence(msg: Message, is_new: bool = False):
    user_id, conn_id, chat_id = msg.from_user.id, msg.business_connection_id, msg.chat.id
    username = f"@{msg.from_user.username}" if msg.from_user.username else msg.from_user.full_name

    min_msg1 = float(db.get_setting("min_msg1_time", str(config.DEFAULT_MIN_MSG1_TIME)))
    msg2_time = float(db.get_setting("msg2_display_time", str(config.DEFAULT_MSG2_DISPLAY_TIME)))
    cooldown = int(db.get_setting("cooldown_seconds", str(config.DEFAULT_COOLDOWN_SECONDS)))
    auto_del_threat = db.get_bool_setting("mod_auto_del_threat", True)

    if user_id in active_checks:
        db.inc_stat("checked")
        threats = await security.inspect_message_security(bot, msg)
        if threats:
            db.inc_stat("threats")
            db.adjust_reputation(user_id, -25)
            if auto_del_threat:
                await safe_delete_business_msg(conn_id, [msg.message_id])
                await safe_read_business_msg(conn_id, chat_id, msg.message_id)
            db.log_threat(user_id, username, "Malicious", "; ".join(threats))
            await send_log(
                f"[!] <b>Угроза от {html.escape(username)}</b>:\n" + "\n".join(f"- {html.escape(t)}" for t in threats),
                category="threats",
                reply_markup=build_incident_kb(user_id),
            )
        return

    active_checks.add(user_id)
    try:
        now = time.time()
        in_cooldown = (now - user_cooldowns.get(user_id, 0)) < cooldown
        if in_cooldown:
            db.inc_stat("checked")
            threats = await security.inspect_message_security(bot, msg)
            if threats:
                db.inc_stat("threats")
                db.adjust_reputation(user_id, -25)
                if auto_del_threat:
                    await safe_delete_business_msg(conn_id, [msg.message_id])
                    await safe_read_business_msg(conn_id, chat_id, msg.message_id)
                db.log_threat(user_id, username, "Malicious", "; ".join(threats))
                warn = await bot.send_message(chat_id=chat_id, text=f"XHronos {config.VERSION}: Вредоносный контент удален.", business_connection_id=conn_id)
                await asyncio.sleep(msg2_time)
                await safe_delete_business_msg(conn_id, [warn.message_id])
                await send_log(
                    f"[!] <b>Угроза от {html.escape(username)}</b>:\n" + "\n".join(f"- {html.escape(t)}" for t in threats),
                    category="threats",
                    reply_markup=build_incident_kb(user_id),
                )
                return
            if not await handle_quarantine(msg, None, msg2_time):
                db.adjust_reputation(user_id, 1)
                await check_and_send_trigger(msg)
            return

        user_cooldowns[user_id] = now
        start_time = time.time()
        db.inc_stat("checked")

        msg1 = await bot.send_message(chat_id=chat_id, text=db.get_setting("msg1_text"), business_connection_id=conn_id)
        threats = await security.inspect_message_security(bot, msg)

        elapsed = time.time() - start_time
        if elapsed < min_msg1:
            await asyncio.sleep(min_msg1 - elapsed)

        if threats:
            await safe_delete_business_msg(conn_id, [msg1.message_id])
            db.inc_stat("threats")
            db.adjust_reputation(user_id, -25)
            if auto_del_threat:
                await safe_delete_business_msg(conn_id, [msg.message_id])
                await safe_read_business_msg(conn_id, chat_id, msg.message_id)
            db.log_threat(user_id, username, "Malicious", "; ".join(threats))

            msg2 = await bot.send_message(chat_id=chat_id, text=f"XHronos {config.VERSION}: Обнаружен вредоносный контент. Заблокировано.", business_connection_id=conn_id)
            await asyncio.sleep(msg2_time)
            await safe_delete_business_msg(conn_id, [msg2.message_id])
            await send_log(
                f"[!] <b>XHronos заблокировал угрозу!</b>\nОт: {html.escape(username)} (<code>{user_id}</code>)\n" + "\n".join(f"- {html.escape(t)}" for t in threats),
                category="threats",
                reply_markup=build_incident_kb(user_id),
            )
            return

        if await handle_quarantine(msg, msg1.message_id, msg2_time):
            return

        db.adjust_reputation(user_id, 1)
        await safe_delete_business_msg(conn_id, [msg1.message_id])
        msg2 = await bot.send_message(chat_id=chat_id, text=db.get_setting("msg2_text"), business_connection_id=conn_id)
        await asyncio.sleep(msg2_time)
        await safe_delete_business_msg(conn_id, [msg2.message_id])
        await maybe_send_first_greeting(msg, is_new)
        await check_and_send_trigger(msg)
    finally:
        active_checks.discard(user_id)


async def handle_owner_dot_command(msg: Message):
    raw_full = (msg.text or "").strip()
    parts_split = raw_full.split(maxsplit=1)
    cmd = parts_split[0].lower()
    arg = parts_split[1] if len(parts_split) > 1 else ""
    parts = raw_full.split()
    conn_id = msg.business_connection_id
    target_id = msg.chat.id
    target_name = msg.chat.full_name or msg.chat.username or str(target_id)
    target_uname = msg.chat.username or ""

    await safe_delete_business_msg(conn_id, [msg.message_id])

    if cmd == ".off":
        db.set_setting("mode", "force_off")
        await send_log("[OFF] <b>XHronos</b> ВЫКЛЮЧЕН.", category="system")
    elif cmd == ".on":
        db.set_setting("mode", "force_on")
        await send_log("[ON] <b>XHronos</b> ВКЛЮЧЕН.", category="system")
    elif cmd == ".auto":
        db.set_setting("mode", "auto")
        db.set_setting("last_owner_activity", str(time.time()))
        await send_log("[AUTO] <b>XHronos</b> переведен в АВТО-режим.", category="system")
    elif cmd == ".trust":
        db.set_trusted(target_id, target_name, True)
        await send_log(f"[+] <b>{html.escape(target_name)}</b> добавлен в белый список.", category="contacts")
    elif cmd == ".untrust":
        db.set_trusted(target_id, target_name, False)
        await send_log(f"[-] <b>{html.escape(target_name)}</b> удален из белого списка.", category="contacts")
    elif cmd == ".mute":
        db.set_muted(target_id, True)
        await send_log(f"[MUTE] <b>{html.escape(target_name)}</b> замьючен.", category="contacts")
    elif cmd == ".unmute":
        db.set_muted(target_id, False)
        await send_log(f"[UNMUTE] Мут с <b>{html.escape(target_name)}</b> снят.", category="contacts")
    elif cmd == ".check":
        if msg.reply_to_message:
            threats = await security.inspect_message_security(bot, msg.reply_to_message)
            res = "\n".join(f"- {html.escape(t)}" for t in threats) if threats else "Угроз не найдено [OK]"
            await send_log(f"<b>Проверка .check ({html.escape(target_name)}):</b>\n{res}", category="threats", reply_markup=build_incident_kb(target_id))
    elif cmd == ".hash":
        r = msg.reply_to_message
        if r and r.document and (r.document.file_size or 0) <= config.MAX_FILE_SCAN_BYTES:
            buf = io.BytesIO()
            await bot.download(r.document, destination=buf)
            raw = buf.getvalue()
            buf.close()
            await send_log(
                f"<b>Хэши файла {html.escape(r.document.file_name or 'file')}:</b>\n"
                f"- MD5: <code>{hashlib.md5(raw).hexdigest()}</code>\n"
                f"- SHA256: <code>{hashlib.sha256(raw).hexdigest()}</code>",
                category="threats",
            )
        elif r and (r.text or r.caption):
            raw = (r.text or r.caption).encode("utf-8")
            await send_log(f"<b>SHA256 текста:</b> <code>{hashlib.sha256(raw).hexdigest()}</code>", category="threats")
    elif cmd in (".scan", ".whois") and len(parts) > 1:
        report = await security.full_osint_scan(parts[1])
        await send_log(report, category="threats")
    elif cmd == ".note":
        nt = raw_full[5:].strip()
        if nt:
            db.add_note(target_id, nt)
            await send_log(f"[NOTE] Заметка для <b>{html.escape(target_name)}</b> сохранена.", category="contacts")
    elif cmd == ".clear_notes":
        db.clear_notes(target_id)
        await send_log(f"Заметки для <b>{html.escape(target_name)}</b> очищены.", category="contacts")
    elif cmd == ".tag" and len(parts) > 1:
        tag = parts[1].lstrip("#")[:16].lower()
        db.add_user_tag(target_id, tag)
        await send_log(f"[TAG] Тег <code>#{html.escape(tag)}</code> добавлен к <b>{html.escape(target_name)}</b>.", category="contacts")
    elif cmd == ".untag" and len(parts) > 1:
        tag = parts[1].lstrip("#")[:16].lower()
        db.remove_user_tag(target_id, tag)
        await send_log(f"[TAG] Тег <code>#{html.escape(tag)}</code> снят с <b>{html.escape(target_name)}</b>.", category="contacts")
    elif cmd == ".task":
        tt = raw_full[5:].strip()
        if tt:
            db.add_task(target_id, target_name, tt)
            await send_log(f"[TASK] Задача добавлена ({html.escape(target_name)}): <i>{html.escape(tt)}</i>", category="system")
    elif cmd == ".remind" and len(parts) >= 3:
        sec = parse_duration(parts[1])
        if sec:
            rtext = raw_full.split(maxsplit=2)[2]
            db.add_reminder(target_id, target_name, rtext, time.time() + sec)
            await send_log(f"[REMIND] Напоминание для <b>{html.escape(target_name)}</b> через <code>{parts[1]}</code>.", category="system")
    elif cmd == ".later" and len(parts) >= 3:
        sec = parse_duration(parts[1])
        if sec:
            ltext = raw_full.split(maxsplit=2)[2]
            db.add_scheduled_message(conn_id, target_id, ltext, time.time() + sec)
            await send_log(f"[LATER] Сообщение для <b>{html.escape(target_name)}</b> отправится через <code>{parts[1]}</code>.", category="system")
    elif cmd == ".ttl" and len(parts) >= 3:
        sec = parse_duration(parts[1])
        if sec and sec <= 86400:
            secret_text = raw_full.split(maxsplit=2)[2]
            sent = await bot.send_message(chat_id=target_id, text=secret_text, business_connection_id=conn_id)

            async def auto_wipe(cid: str, mid: int, delay: int):
                await asyncio.sleep(delay)
                await safe_delete_business_msg(cid, [mid])

            asyncio.create_task(auto_wipe(conn_id, sent.message_id, sec))
    elif cmd == ".clean":
        count = min(int(parts[1]), 100) if (len(parts) > 1 and parts[1].isdigit()) else 10
        with db.get_db() as conn:
            rows = conn.execute("SELECT message_id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?", (target_id, count)).fetchall()
        await safe_delete_business_msg(conn_id, [r[0] for r in rows])
        await send_log(f"[CLEAN] Зачищено до <b>{len(rows)}</b> сообщений ({html.escape(target_name)}).", category="system")
    elif cmd == ".history":
        rows = db.get_chat_recent_messages(target_id, limit=300)
        if rows:
            doc = BufferedInputFile(generate_html_history(target_name, rows), filename=f"history_{target_id}.html")
            cd, tid = resolve_log_destination("system")
            await bot.send_document(cd, doc, caption=f"HTML-архив {len(rows)} сообщений ({html.escape(target_name)})", message_thread_id=tid, parse_mode="HTML")
    elif cmd == ".info":
        d = db.get_user_dossier(target_id)
        mc = max(d["msg_count"], 1)
        edit_pct = round((d["edit_count"] / mc) * 100, 1)
        del_pct = round((d["del_count"] / mc) * 100, 1)
        tags_s = " ".join(f"<code>#{html.escape(t)}</code>" for t in d["tags"]) or "<i>нет</i>"
        notes_s = "\n".join(f"  - {html.escape(nt)}" for nt, _ in d["notes"][:5]) or "  <i>нет</i>"
        hist_s = "\n".join(f"  - @{html.escape(u or 'нет')} ({html.escape(fn)})" for u, fn, _ in d["name_history"][:5]) or "  <i>нет</i>"
        await send_log(
            f"<b>Досье на {html.escape(target_name)}</b> (<code>{target_id}</code>)\n"
            f"- Репутация: <b>{d['rep_score']}/100</b> | Возраст: {estimate_account_age(target_id)}\n"
            f"- Сообщений: <b>{d['msg_count']}</b> | Правок: <b>{d['edit_count']}</b> ({edit_pct}%) | Удалений: <b>{d['del_count']}</b> ({del_pct}%) | Угроз: <b>{d['threats']}</b>\n"
            f"- Доверенный: {'Да' if d['trusted'] else 'Нет'} | Мут: {'Да' if d['muted'] else 'Нет'} | Теги: {tags_s}\n\n"
            f"<b>Заметки:</b>\n{notes_s}\n\n<b>История ников:</b>\n{hist_s}",
            category="contacts",
            reply_markup=build_incident_kb(target_id),
        )
    elif await tools.execute_tool_command(bot, msg, cmd, arg):
        return
    else:
        macro_data = db.get_macro(cmd[1:])
        if macro_data:
            await send_macro_to_chat(conn_id, target_id, macro_data, target_name, target_uname)


@dp.business_message()
async def on_business_message(msg: Message):
    if msg.sender_business_bot is not None or not msg.from_user or msg.from_user.is_bot:
        return

    if msg.from_user.id == config.OWNER_ID:
        db.set_setting("last_owner_activity", str(time.time()))
        if msg.text and msg.text.strip().startswith(".") and len(msg.text.strip()) > 1:
            await handle_owner_dot_command(msg)
            return
        db.save_message(msg)
        return

    user_id, conn_id = msg.from_user.id, msg.business_connection_id
    uname, full_name = msg.from_user.username or "", msg.from_user.full_name

    is_new, spoof_diff, silence_sec = db.check_and_update_user_meta(user_id, uname, full_name)
    if is_new:
        db.inc_stat("new_users")
        if db.get_bool_setting("mod_first_contact", True):
            prem = "[Premium]" if msg.from_user.is_premium else "[Обычный]"
            await send_log(
                f"[NEW] <b>Первый контакт:</b> {html.escape(full_name)} (@{html.escape(uname or 'нет')})\n"
                f"- ID: <code>{user_id}</code> ({estimate_account_age(user_id)}) | {prem}",
                category="contacts",
                reply_markup=build_incident_kb(user_id),
            )
    else:
        if spoof_diff:
            db.adjust_reputation(user_id, -10)
            await send_log(
                f"[SPOOF] <b>Анти-спуфинг (ID {user_id}):</b>\n{spoof_diff}",
                category="contacts",
                reply_markup=build_incident_kb(user_id),
            )
        if silence_sec > 12 * 3600:
            notes = db.get_notes(user_id)
            if notes:
                await send_log(f"[NOTE] <b>Напомню по {html.escape(full_name)}:</b> {html.escape(notes[0][0])}", category="contacts")

    db.save_message(msg)

    if db.is_muted(user_id):
        await safe_delete_business_msg(conn_id, [msg.message_id])
        await safe_read_business_msg(conn_id, msg.chat.id, msg.message_id)
        return

    is_vip = db.get_bool_setting("mod_vip_bypass", True) and db.has_user_tag(user_id, "vip")
    is_trusted_or_vip = db.is_trusted(user_id) or is_vip

    if db.get_bool_setting("lockdown_mode", False) and not is_trusted_or_vip:
        await safe_delete_business_msg(conn_id, [msg.message_id])
        await safe_read_business_msg(conn_id, msg.chat.id, msg.message_id)
        now = time.time()
        if now - lockdown_cooldowns.get(user_id, 0) > 300:
            lockdown_cooldowns[user_id] = now
            warn = await bot.send_message(chat_id=msg.chat.id, text=f"XHronos {config.VERSION}: Включен режим временной блокировки входящих.", business_connection_id=conn_id)
            await asyncio.sleep(4)
            await safe_delete_business_msg(conn_id, [warn.message_id])
        return

    if not is_trusted_or_vip:
        if db.get_bool_setting("mod_block_new_voice", False) and (msg.voice or msg.video_note):
            d = db.get_user_dossier(user_id)
            if d["msg_count"] <= 3:
                await safe_delete_business_msg(conn_id, [msg.message_id])
                await safe_read_business_msg(conn_id, msg.chat.id, msg.message_id)
                warn = await bot.send_message(chat_id=msg.chat.id, text="Голосовые и кружки от новых контактов отключены — напишите текстом.", business_connection_id=conn_id)
                await asyncio.sleep(4)
                await safe_delete_business_msg(conn_id, [warn.message_id])
                return

        if db.get_bool_setting("mod_media_guard", True) and (msg.sticker or msg.animation):
            now = time.time()
            media_flood_tracker[user_id] = [t for t in media_flood_tracker[user_id] if now - t < 5.0]
            media_flood_tracker[user_id].append(now)
            if len(media_flood_tracker[user_id]) > 2:
                await safe_delete_business_msg(conn_id, [msg.message_id])
                await safe_read_business_msg(conn_id, msg.chat.id, msg.message_id)
                return

    if db.get_bool_setting("mod_flood", True) and not is_vip:
        now = time.time()
        flood_tracker[user_id] = [t for t in flood_tracker[user_id] if now - t < 5.0]
        flood_tracker[user_id].append(now)
        if len(flood_tracker[user_id]) > config.FLOOD_LIMIT:
            await safe_delete_business_msg(conn_id, [msg.message_id])
            await safe_read_business_msg(conn_id, msg.chat.id, msg.message_id)
            if len(flood_tracker[user_id]) == config.FLOOD_LIMIT + 1:
                db.adjust_reputation(user_id, -10)
                await send_log(
                    f"[FLOOD] <b>Антифлуд:</b> @{html.escape(uname or full_name)} спамит.",
                    category="threats",
                    reply_markup=build_incident_kb(user_id),
                )
            return

    xhronos_on = is_xhronos_active()
    if xhronos_on and not is_trusted_or_vip:
        asyncio.create_task(run_xhronos_sequence(msg, is_new))
    else:
        async def silent_bg_scan():
            db.inc_stat("checked")
            threats = await security.inspect_message_security(bot, msg)
            if threats:
                db.inc_stat("threats")
                db.adjust_reputation(user_id, -25)
                await send_log(
                    f"[!] <b>Тихое предупреждение ({html.escape(uname or full_name)}):</b>\n" + "\n".join(f"- {html.escape(t)}" for t in threats),
                    category="threats",
                    reply_markup=build_incident_kb(user_id),
                )
            else:
                db.adjust_reputation(user_id, 1)
                if xhronos_on or db.get_bool_setting("mod_triggers_always", False):
                    await maybe_send_first_greeting(msg, is_new)
                    await check_and_send_trigger(msg)
        asyncio.create_task(silent_bg_scan())


@dp.edited_business_message()
async def on_edited_business_message(msg: Message):
    if msg.sender_business_bot is not None or not msg.from_user or msg.from_user.is_bot:
        return
    if msg.from_user.id == config.OWNER_ID:
        db.set_setting("last_owner_activity", str(time.time()))
        return
    if not db.get_bool_setting("mod_edit_log", True):
        return

    with db.get_db() as conn:
        row = conn.execute("SELECT text FROM messages WHERE chat_id = ? AND message_id = ? ORDER BY id DESC LIMIT 1", (msg.chat.id, msg.message_id)).fetchone()
    old_text = row[0] if row else "[не найдено]"
    new_text = msg.text or msg.caption or "[медиа]"
    if old_text != new_text:
        db.increment_user_stat(msg.from_user.id, "edit_count", 1)
        db.adjust_reputation(msg.from_user.id, -3)
        versions = db.record_edit_chain(msg.chat.id, msg.message_id, old_text, new_text)
        uname = f"@{msg.from_user.username}" if msg.from_user.username else msg.from_user.full_name
        chain_str = "\n".join(f"<b>v{i+1}:</b> {html.escape(v)}" for i, v in enumerate(versions[-5:]))
        await send_log(f"[EDIT] <b>История правок ({html.escape(uname)}):</b>\n{chain_str}", category="edits")


@dp.deleted_business_messages()
async def on_deleted_business_messages(event: BusinessMessagesDeleted):
    if not db.get_bool_setting("mod_anti_del", True):
        return
    chat_id = event.chat.id
    chat_name = event.chat.full_name or event.chat.username or str(chat_id)
    target, thread_id = resolve_log_destination("deleted")

    with db.get_db() as conn:
        rows = []
        for mid in event.message_ids:
            row = conn.execute(
                "SELECT sender_id, sender_name, text, msg_type, file_id, COALESCE(reply_preview, '') FROM messages WHERE chat_id = ? AND message_id = ? ORDER BY id DESC LIMIT 1",
                (chat_id, mid),
            ).fetchone()
            if row and row[0] != config.OWNER_ID:
                rows.append(row)

    if not rows:
        return

    db.inc_stat("deleted", len(rows))
    sender_id = rows[0][0]
    db.increment_user_stat(sender_id, "del_count", len(rows))
    db.adjust_reputation(sender_id, -5 * min(len(rows), 4))

    if len(rows) >= 5:
        await send_log(f"[!] <b>Массовая чистка ({html.escape(chat_name)}):</b> удалено {len(rows)} сообщений!", category="deleted")

    inc_kb = build_incident_kb(sender_id)
    for s_id, sender_name, text, msg_type, file_id, reply_prev in rows:
        db.log_deleted_preview(s_id, sender_name, chat_name, text or f"[{msg_type}]")
        reply_line = f"<i>В ответ на: '{html.escape(reply_prev)}'</i>\n" if reply_prev else ""
        header = f"[DEL] <b>Удалено от {html.escape(sender_name)}</b> ({html.escape(chat_name)}):\n{reply_line}"
        try:
            if msg_type in ("text", "location") or not file_id:
                await bot.send_message(target, header + html.escape(text or "[пусто]"), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            elif msg_type == "photo":
                await bot.send_photo(target, file_id, caption=header + html.escape(text), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            elif msg_type == "video":
                await bot.send_video(target, file_id, caption=header + html.escape(text), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            elif msg_type == "voice":
                await bot.send_voice(target, file_id, caption=header, message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            elif msg_type == "audio":
                await bot.send_audio(target, file_id, caption=header + html.escape(text), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            elif msg_type == "animation":
                await bot.send_animation(target, file_id, caption=header + html.escape(text), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            elif msg_type == "sticker":
                await bot.send_message(target, header + html.escape(text or "[Стикер ниже]"), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
                await bot.send_sticker(target, file_id, message_thread_id=thread_id)
            elif msg_type == "video_note":
                await bot.send_message(target, header + "[Кружок ниже]", message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
                await bot.send_video_note(target, file_id, message_thread_id=thread_id)
            elif msg_type == "document":
                await bot.send_document(target, file_id, caption=header + html.escape(text), message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
            else:
                await bot.send_message(target, header + f"[{msg_type}] {html.escape(text)}", message_thread_id=thread_id, reply_markup=inc_kb, parse_mode="HTML")
        except Exception as e:
            logging.warning(f"Не удалось переслать удаленное сообщение: {e}")


dp.include_router(panel_router)
dp.include_router(groups_router)
dp.include_router(debug_router)


async def main():
    db.init_db()
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info(f"XHronos {config.VERSION} запущен | OWNER_ID={config.OWNER_ID} | DB={config.DB_PATH}")
    asyncio.create_task(security.feed_updater_loop())
    asyncio.create_task(reminder_worker())
    asyncio.create_task(scheduled_worker())
    asyncio.create_task(schedule_worker())
    asyncio.create_task(auto_maintenance_worker())
    asyncio.create_task(ram_guard_worker())
    asyncio.create_task(group_night_worker(bot))
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())