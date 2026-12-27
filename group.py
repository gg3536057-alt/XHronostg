import asyncio
import html
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

import config
import database as db
import security
import tools

groups_router = Router()
groups_router.message.filter(F.chat.type.in_({"group", "supergroup"}))
groups_router.edited_message.filter(F.chat.type.in_({"group", "supergroup"}))

_ADMIN_CACHE: dict[tuple[int, int], tuple[float, bool]] = {}
_GROUP_FLOOD: dict[tuple[int, int], list[float]] = defaultdict(list)
_GROUP_JOINS: dict[int, list[float]] = defaultdict(list)
_GROUP_DUPS: dict[tuple[int, int], list[tuple[float, str]]] = defaultdict(list)
_GROUP_KARMA_CD: dict[tuple[int, int], float] = {}
_PENDING_CAPTCHA: dict[tuple[int, int], int] = {}


async def send_group_log(bot: Bot, text: str, category: str = "threats", reply_markup: InlineKeyboardMarkup | None = None):
    route = db.get_log_route(category)
    chat_id, thread_id = (route[0], (route[1] if route[1] != 0 else None)) if route else (
        config.LOG_CHANNEL_ID if config.LOG_CHANNEL_ID != 0 else config.OWNER_ID,
        None,
    )
    try:
        await bot.send_message(chat_id, text, message_thread_id=thread_id, reply_markup=reply_markup, parse_mode="HTML")
    except Exception:
        if chat_id != config.OWNER_ID:
            try:
                await bot.send_message(config.OWNER_ID, text, reply_markup=reply_markup, parse_mode="HTML")
            except Exception:
                pass


async def is_group_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    if user_id == config.OWNER_ID or db.is_admin(user_id):
        return True
    now = time.time()
    cached = _ADMIN_CACHE.get((chat_id, user_id))
    if cached and (now - cached[0]) < 60:
        return cached[1]
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        ok = member.status in ("creator", "administrator")
    except Exception:
        ok = False
    if len(_ADMIN_CACHE) > 500:
        _ADMIN_CACHE.clear()
    _ADMIN_CACHE[(chat_id, user_id)] = (now, ok)
    return ok


def _parse_dur(token: str) -> int | None:
    m = re.fullmatch(r"(\d+)([smhd])", token.lower().strip())
    if not m:
        return None
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def _extract_target(msg: Message) -> tuple[int | None, str]:
    if msg.reply_to_message and msg.reply_to_message.from_user:
        u = msg.reply_to_message.from_user
        return u.id, u.full_name
    parts = (msg.text or "").split()
    for p in parts[1:]:
        if p.isdigit():
            return int(p), p
    return None, ""


async def _temp_reply(msg: Message, text: str, delay: int = 15):
    try:
        sent = await msg.reply(text, parse_mode="HTML")
        await asyncio.sleep(delay)
        await sent.delete()
    except Exception:
        pass


async def _restrict_user(bot: Bot, chat_id: int, user_id: int, can_send: bool, seconds: int = 0):
    perms = ChatPermissions(
        can_send_messages=can_send,
        can_send_audios=can_send,
        can_send_documents=can_send,
        can_send_photos=can_send,
        can_send_videos=can_send,
        can_send_video_notes=can_send,
        can_send_voice_notes=can_send,
        can_send_polls=can_send,
        can_send_other_messages=can_send,
        can_add_web_page_previews=can_send,
    )
    until = datetime.now() + timedelta(seconds=seconds) if (not can_send and seconds > 0) else None
    await bot.restrict_chat_member(chat_id=chat_id, user_id=user_id, permissions=perms, until_date=until)


def _group_action_kb(chat_id: int, user_id: int, msg_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Удалить", callback_data=f"grp_rep:del:{chat_id}:{user_id}:{msg_id}"),
        InlineKeyboardButton(text="Мут 1ч", callback_data=f"grp_rep:mute:{chat_id}:{user_id}:{msg_id}"),
        InlineKeyboardButton(text="Бан", callback_data=f"grp_rep:ban:{chat_id}:{user_id}:{msg_id}"),
        InlineKeyboardButton(text="Сброс", callback_data=f"grp_rep:ok:{chat_id}:{user_id}:{msg_id}"),
    ]])


# ================= РЕГИСТРАЦИЯ И НОВЫЕ УЧАСТНИКИ =================
@groups_router.my_chat_member()
async def on_bot_group_status(event: ChatMemberUpdated):
    if event.chat.type in ("group", "supergroup"):
        db.ensure_group(event.chat.id, event.chat.title or str(event.chat.id))


@groups_router.chat_member()
async def on_group_member_join(event: ChatMemberUpdated, bot: Bot):
    if event.chat.type not in ("group", "supergroup"):
        return
    old_s, new_s = event.old_chat_member.status, event.new_chat_member.status
    if old_s not in ("left", "kicked") or new_s not in ("member", "restricted"):
        return
    user = event.new_chat_member.user
    if user.is_bot:
        return

    chat_id = event.chat.id
    db.ensure_group(chat_id, event.chat.title or str(chat_id))
    gs = db.get_group_settings(chat_id)

    # Проверка имени профиля на спам-ссылки
    if gs["sec_enabled"] and re.search(r"(?:t\.me/|https?://|@)", user.full_name, re.IGNORECASE):
        try:
            await bot.ban_chat_member(chat_id, user.id)
            await bot.unban_chat_member(chat_id, user.id)
            await send_group_log(bot, f"[GROUP] Кикнут бот-профиль со ссылкой в имени: {html.escape(user.full_name)} (<code>{user.id}</code>) в <b>{html.escape(gs['title'])}</b>")
            return
        except Exception:
            pass

    # Анти-рейд
    if gs["antiraid"]:
        now = time.time()
        _GROUP_JOINS[chat_id] = [t for t in _GROUP_JOINS[chat_id] if now - t < 15]
        _GROUP_JOINS[chat_id].append(now)
        if len(_GROUP_JOINS[chat_id]) >= 5 and not gs["raid_mode"]:
            db.set_group_field(chat_id, "raid_mode", 1)
            await send_group_log(bot, f"[RAID] В группе <b>{html.escape(gs['title'])}</b> зафиксирован рейд! Включен Raid-режим.")

    if gs["welcome_captcha"]:
        try:
            await _restrict_user(bot, chat_id, user.id, can_send=False)
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="[+] Я не бот (подтвердить)", callback_data=f"grp_cap:{user.id}")]])
            w_txt = gs["welcome_text"] or f"Добро пожаловать, {html.escape(user.full_name)}! Подтвердите, что вы не бот, в течение 2 минут."
            sent = await bot.send_message(chat_id, w_txt, reply_markup=kb, parse_mode="HTML")
            _PENDING_CAPTCHA[(chat_id, user.id)] = sent.message_id

            async def _expire_cap():
                await asyncio.sleep(120)
                if (chat_id, user.id) in _PENDING_CAPTCHA:
                    _PENDING_CAPTCHA.pop((chat_id, user.id), None)
                    try:
                        await sent.delete()
                        await bot.ban_chat_member(chat_id, user.id)
                        await bot.unban_chat_member(chat_id, user.id)
                    except Exception:
                        pass

            asyncio.create_task(_expire_cap())
        except Exception:
            pass
    elif gs["welcome_enabled"]:
        w_txt = gs["welcome_text"] or f"Добро пожаловать в <b>{html.escape(gs['title'])}</b>, {html.escape(user.full_name)}!"
        try:
            sent = await bot.send_message(chat_id, w_txt, parse_mode="HTML")
            await asyncio.sleep(45)
            await sent.delete()
        except Exception:
            pass


@groups_router.callback_query(F.data.startswith("grp_cap:"))
async def cb_group_captcha(cb: CallbackQuery, bot: Bot):
    target_uid = int(cb.data.split(":")[1])
    if cb.from_user.id != target_uid:
        return await cb.answer("Эта кнопка предназначена для нового участника.", show_alert=True)
    chat_id = cb.message.chat.id
    _PENDING_CAPTCHA.pop((chat_id, target_uid), None)
    try:
        await _restrict_user(bot, chat_id, target_uid, can_send=True)
        await cb.message.delete()
        await cb.answer("Доступ открыт!")
    except Exception as e:
        await cb.answer(f"Ошибка прав бота: {e}", show_alert=True)


@groups_router.callback_query(F.data.startswith("grp_rep:"))
async def cb_group_report_action(cb: CallbackQuery, bot: Bot):
    if not await is_group_admin(bot, cb.message.chat.id, cb.from_user.id) and cb.from_user.id != config.OWNER_ID and not db.is_admin(cb.from_user.id):
        return await cb.answer("Только для админов", show_alert=True)
    _, act, cid_s, uid_s, mid_s = cb.data.split(":")
    cid, uid, mid = int(cid_s), int(uid_s), int(mid_s)
    status = "Отклонено"
    try:
        if act == "del":
            await bot.delete_message(cid, mid)
            status = "Сообщение удалено"
        elif act == "mute":
            await bot.delete_message(cid, mid)
            await _restrict_user(bot, cid, uid, can_send=False, seconds=3600)
            status = "Удалено + Мут 1ч"
        elif act == "ban":
            await bot.delete_message(cid, mid)
            await bot.ban_chat_member(cid, uid)
            status = "Удалено + Бан"
    except Exception as e:
        status = f"Ошибка: {e}"
    try:
        await cb.message.edit_text(cb.message.text + f"\n\n<b>Итог:</b> {html.escape(status)}", parse_mode="HTML")
    except Exception:
        pass
    await cb.answer(status)


# ================= АДМИН-КОМАНДЫ В ГРУППЕ =================
async def _apply_group_mod(bot: Bot, msg: Message, action: str, arg: str = ""):
    uid, name = _extract_target(msg)
    if not uid:
        await _temp_reply(msg, "Ответьте на сообщение участника или укажите ID.")
        return
    chat_id = msg.chat.id
    if await is_group_admin(bot, chat_id, uid):
        await _temp_reply(msg, "Нельзя применить к администратору.")
        return
    gs = db.get_group_settings(chat_id)
    try:
        if action == "warn":
            cnt = db.add_group_warn(chat_id, uid)
            lim = gs["warn_limit"]
            if cnt >= lim:
                await _restrict_user(bot, chat_id, uid, can_send=False, seconds=3600)
                db.reset_group_warn(chat_id, uid)
                await msg.answer(f"[WARN {cnt}/{lim}] <b>{html.escape(name)}</b> получил мут на 1 час.", parse_mode="HTML")
            else:
                await msg.answer(f"[WARN {cnt}/{lim}] Предупреждение для <b>{html.escape(name)}</b>.", parse_mode="HTML")
        elif action == "unwarn":
            db.reset_group_warn(chat_id, uid)
            await msg.answer(f"Предупреждения для <b>{html.escape(name)}</b> сброшены.", parse_mode="HTML")
        elif action == "mute":
            sec = _parse_dur(arg) or 3600
            await _restrict_user(bot, chat_id, uid, can_send=False, seconds=sec)
            await msg.answer(f"[MUTE] <b>{html.escape(name)}</b> замьючен ({arg or '1h'}).", parse_mode="HTML")
        elif action == "unmute":
            await _restrict_user(bot, chat_id, uid, can_send=True)
            await msg.answer(f"[UNMUTE] С <b>{html.escape(name)}</b> снят мут.", parse_mode="HTML")
        elif action == "ban":
            await bot.ban_chat_member(chat_id, uid)
            await msg.answer(f"[BAN] <b>{html.escape(name)}</b> забанен.", parse_mode="HTML")
        elif action == "unban":
            await bot.unban_chat_member(chat_id, uid)
            await msg.answer(f"[UNBAN] <b>{html.escape(name)}</b> разбанен.", parse_mode="HTML")
        elif action == "kick":
            await bot.ban_chat_member(chat_id, uid)
            await bot.unban_chat_member(chat_id, uid)
            await msg.answer(f"[KICK] <b>{html.escape(name)}</b> кикнут.", parse_mode="HTML")
        elif action == "shadow":
            db.set_group_shadow(chat_id, uid, True)
            await _temp_reply(msg, f"[SHADOW] <b>{html.escape(name)}</b> добавлен в тихое удаление.", 5)
        elif action == "unshadow":
            db.set_group_shadow(chat_id, uid, False)
            await _temp_reply(msg, f"<b>{html.escape(name)}</b> убран из тихого удаления.", 5)
    except Exception as e:
        await _temp_reply(msg, f"Ошибка выполнения (проверьте права бота): {e}")


@groups_router.message(Command("warn", "unwarn", "mute", "unmute", "ban", "unban", "kick", "shadow", "unshadow"))
async def cmd_group_mod(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    parts = (msg.text or "").split()
    cmd = parts[0].lstrip("/").split("@")[0].lower()
    arg = parts[1] if len(parts) > 1 and not parts[1].isdigit() else (parts[2] if len(parts) > 2 else "")
    await _apply_group_mod(bot, msg, cmd, arg)


@groups_router.message(Command("purge"))
async def cmd_group_purge(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    parts = (msg.text or "").split()
    cnt = min(50, int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else 10
    deleted = 0
    for mid in range(msg.message_id, max(1, msg.message_id - cnt - 1), -1):
        try:
            await bot.delete_message(msg.chat.id, mid)
            deleted += 1
        except Exception:
            pass
    await _temp_reply(msg, f"Удалено сообщений: {deleted}", 5)


@groups_router.message(Command("slowmode"))
async def cmd_group_slowmode(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    parts = (msg.text or "").split()
    sec = _parse_dur(parts[1]) if len(parts) > 1 else 0
    sec = min(21600, sec or 0)
    try:
        await bot.set_chat_slow_mode_delay(msg.chat.id, sec)
        await msg.reply(f"Медленный режим: <b>{sec} сек.</b>" if sec else "Медленный режим отключен.", parse_mode="HTML")
    except Exception as e:
        await _temp_reply(msg, f"Ошибка: {e}")


@groups_router.message(Command("raid_on", "raid_off"))
async def cmd_group_raid(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    on = msg.text.lower().startswith("/raid_on")
    db.set_group_field(msg.chat.id, "raid_mode", 1 if on else 0)
    await msg.reply("[RAID ON] Режим паники включен (новые сообщения участников удаляются)." if on else "[RAID OFF] Режим паники снят.")


@groups_router.message(Command("setrules"))
async def cmd_set_rules(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    txt = (msg.text or "").split(maxsplit=1)
    if len(txt) < 2:
        await _temp_reply(msg, "Использование: /setrules текст_правил")
        return
    db.set_group_field(msg.chat.id, "rules_text", txt[1])
    await msg.reply("[OK] Правила группы сохранены.")


@groups_router.message(Command("rules"))
async def cmd_get_rules(msg: Message):
    gs = db.get_group_settings(msg.chat.id)
    rules = gs["rules_text"] or "Правила группы пока не заданы."
    await msg.reply(f"<b>Правила группы:</b>\n\n{html.escape(rules)}", parse_mode="HTML")


@groups_router.message(Command("addfaq"))
async def cmd_add_faq(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    body = (msg.text or "").split(maxsplit=1)
    if len(body) < 2 or "|" not in body[1]:
        await _temp_reply(msg, "Использование: /addfaq ключевое_слово | ответ")
        return
    kw, rep = [x.strip() for x in body[1].split("|", 1)]
    db.add_group_trigger(msg.chat.id, kw, rep)
    await msg.reply(f"[OK] FAQ-триггер '<code>{html.escape(kw)}</code>' добавлен.", parse_mode="HTML")


@groups_router.message(Command("delfaq"))
async def cmd_del_faq(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    parts = (msg.text or "").split(maxsplit=1)
    if len(parts) < 2:
        return
    kw = parts[1].strip().lower()
    for tid, tkw, _, _ in db.list_group_triggers(msg.chat.id):
        if tkw == kw:
            db.delete_group_trigger(tid)
            await msg.reply(f"[OK] FAQ '<code>{html.escape(kw)}</code>' удален.", parse_mode="HTML")
            return
    await _temp_reply(msg, "Триггер не найден.")


@groups_router.message(Command("faq"))
async def cmd_list_faq(msg: Message):
    rows = db.list_group_triggers(msg.chat.id)
    if not rows:
        await _temp_reply(msg, "Локальных FAQ-триггеров нет.")
        return
    lines = [f"- <code>{html.escape(kw)}</code> -> {html.escape(rep[:40])}" for _, kw, rep, _ in rows]
    await msg.reply("<b>FAQ-триггеры группы:</b>\n" + "\n".join(lines), parse_mode="HTML")


@groups_router.message(Command("report"))
async def cmd_group_report(msg: Message, bot: Bot):
    r = msg.reply_to_message
    if not r or not r.from_user:
        await _temp_reply(msg, "Ответьте командой /report на сообщение нарушителя.")
        return
    reporter = msg.from_user.full_name if msg.from_user else "Участник"
    offender = r.from_user
    preview = html.escape((r.text or r.caption or "[Медиа]")[:200])
    await send_group_log(
        bot,
        f"[REPORT] Жалоба в группе <b>{html.escape(msg.chat.title or '')}</b>\n"
        f"- От: {html.escape(reporter)}\n"
        f"- На: {html.escape(offender.full_name)} (<code>{offender.id}</code>)\n"
        f"- Текст: <i>{preview}</i>",
        category="threats",
        reply_markup=_group_action_kb(msg.chat.id, offender.id, r.message_id),
    )
    await _temp_reply(msg, "Жалоба отправлена администраторам.", 8)


@groups_router.message(Command("top"))
async def cmd_group_top(msg: Message):
    rows = db.get_group_top_karma(msg.chat.id, 10)
    if not rows:
        await _temp_reply(msg, "Рейтинг репутации группы пока пуст.")
        return
    lines = [f"{i+1}. <b>{html.escape(fn)}</b> — {sc} балл." for i, (fn, sc) in enumerate(rows)]
    await msg.reply("<b>Топ участников группы:</b>\n\n" + "\n".join(lines), parse_mode="HTML")


@groups_router.message(Command("gpanel"))
async def cmd_group_status(msg: Message, bot: Bot):
    if not msg.from_user or not await is_group_admin(bot, msg.chat.id, msg.from_user.id):
        return
    gs = db.get_group_settings(msg.chat.id)
    flag = lambda k: "ON" if gs[k] else "OFF"
    await msg.reply(
        f"<b>Статус защиты группы {html.escape(gs['title'])}:</b>\n"
        f"- Безопасность: [{flag('sec_enabled')}] | Антифлуд: [{flag('antiflood')}] | Антирейд: [{flag('antiraid')}]\n"
        f"- Рейд-паника: [{flag('raid_mode')}] | Ночь: [{flag('night_enabled')}] | Капча: [{flag('welcome_captcha')}]\n"
        f"- Лимит варнов: {gs['warn_limit']} | Лог правок: [{flag('log_edits')}]\n"
        "Детальная настройка доступна в ЛС бота в разделе 'Группы'.",
        parse_mode="HTML",
    )


# ================= ОСНОВНОЙ ОБРАБОТЧИК СООБЩЕНИЙ ГРУППЫ =================
@groups_router.message()
async def on_group_message(msg: Message, bot: Bot):
    chat_id = msg.chat.id
    db.ensure_group(chat_id, msg.chat.title or str(chat_id))
    gs = db.get_group_settings(chat_id)

    # Удаление сервисных сообщений
    if gs["del_service"] and (msg.new_chat_members or msg.left_chat_member or msg.pinned_message or msg.new_chat_title or msg.new_chat_photo):
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # Анти-канал (сообщения от имени сторонних каналов)
    if gs["no_channels"] and msg.sender_chat and msg.sender_chat.id != chat_id and not msg.is_automatic_forward:
        try:
            await msg.delete()
        except Exception:
            pass
        return

    if not msg.from_user or msg.from_user.is_bot:
        return

    uid = msg.from_user.id
    is_adm = await is_group_admin(bot, chat_id, uid)

    if is_adm:
        raw_t = (msg.text or "").strip()
        if raw_t.startswith(".") and len(raw_t) > 1:
            parts = raw_t.split(maxsplit=1)
            cmd = parts[0].lower()
            arg = parts[1] if len(parts) > 1 else ""
            mod_map = {".w": "warn", ".m": "mute", ".b": "ban", ".d": "del"}
            if cmd in mod_map:
                try:
                    await msg.delete()
                except Exception:
                    pass
                if cmd == ".d" and msg.reply_to_message:
                    try:
                        await msg.reply_to_message.delete()
                    except Exception:
                        pass
                elif cmd != ".d":
                    await _apply_group_mod(bot, msg, mod_map[cmd], arg)
                return
            if await tools.execute_tool_command(bot, msg, cmd, arg):
                return
        if gs["log_edits"]:
            db.save_message(msg)
        return

    # Shadow-Delete
    if db.is_group_shadow(chat_id, uid):
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # Raid-режим
    if gs["raid_mode"]:
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # Запрет пересылок
    if gs["no_fwd"] and msg.forward_origin:
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # Антифлуд
    if gs["antiflood"]:
        now = time.time()
        _GROUP_FLOOD[(chat_id, uid)] = [t for t in _GROUP_FLOOD[(chat_id, uid)] if now - t < 5.0]
        _GROUP_FLOOD[(chat_id, uid)].append(now)
        if len(_GROUP_FLOOD[(chat_id, uid)]) > 5:
            try:
                await msg.delete()
                if len(_GROUP_FLOOD[(chat_id, uid)]) == 6:
                    await _restrict_user(bot, chat_id, uid, can_send=False, seconds=600)
                    await _temp_reply(msg, f"[FLOOD] <b>{html.escape(msg.from_user.full_name)}</b> получил мут на 10 мин за флуд.", 8)
            except Exception:
                pass
            return

    text = msg.text or msg.caption or ""

    # Массовые упоминания (>5)
    if text:
        mentions = sum(1 for e in (msg.entities or msg.caption_entities or []) if e.type in ("mention", "text_mention"))
        if mentions > 5:
            try:
                await msg.delete()
                await _temp_reply(msg, "Массовые упоминания запрещены.", 6)
            except Exception:
                pass
            return

    # Анти-капс
    if gs["anticaps"] and len(text) >= 25:
        letters = [c for c in text if c.isalpha()]
        if len(letters) >= 18 and (sum(1 for c in letters if c.isupper()) / len(letters)) >= 0.75:
            try:
                await msg.delete()
                await _temp_reply(msg, f"{html.escape(msg.from_user.full_name)}, отключите Caps Lock.", 6)
            except Exception:
                pass
            return

    # Анти-дубликаты
    if gs["antidup"] and len(text) >= 15:
        now = time.time()
        norm = text.strip().lower()[:120]
        _GROUP_DUPS[(chat_id, uid)] = [(t, s) for t, s in _GROUP_DUPS[(chat_id, uid)] if now - t < 60]
        _GROUP_DUPS[(chat_id, uid)].append((now, norm))
        if sum(1 for _, s in _GROUP_DUPS[(chat_id, uid)] if s == norm) >= 3:
            try:
                await msg.delete()
            except Exception:
                pass
            return

    # Проверка безопасности (анти-фишинг, стоп-слова, файлы, анти-докс)
    if gs["sec_enabled"]:
        threats = await security.inspect_message_security(bot, msg)
        if threats:
            try:
                await msg.delete()
            except Exception:
                pass
            cnt = db.add_group_warn(chat_id, uid)
            lim = gs["warn_limit"]
            if cnt >= lim:
                try:
                    await _restrict_user(bot, chat_id, uid, can_send=False, seconds=3600)
                    db.reset_group_warn(chat_id, uid)
                except Exception:
                    pass
            await send_group_log(
                bot,
                f"[GROUP THREAT] Группа: <b>{html.escape(gs['title'])}</b>\n"
                f"- От: {html.escape(msg.from_user.full_name)} (<code>{uid}</code>) | Варн {cnt}/{lim}\n" + "\n".join(f"- {html.escape(t)}" for t in threats),
                category="threats",
                reply_markup=_group_action_kb(chat_id, uid, msg.message_id),
            )
            return

    if gs["log_edits"]:
        db.save_message(msg)

    # Карма группы
    if msg.reply_to_message and msg.reply_to_message.from_user and not msg.reply_to_message.from_user.is_bot:
        peer = msg.reply_to_message.from_user
        if peer.id != uid and text.strip().lower() in ("+", "++", "спасибо", "спс", "благодарю"):
            now = time.time()
            if now - _GROUP_KARMA_CD.get((chat_id, uid), 0) >= 60:
                _GROUP_KARMA_CD[(chat_id, uid)] = now
                sc = db.add_group_karma(chat_id, peer.id, peer.full_name, 1)
                await _temp_reply(msg, f"+1 репутация для <b>{html.escape(peer.full_name)}</b> (всего: {sc})", 10)

    # Локальный FAQ
    if text:
        low = text.lower()
        for _, kw, rep, ttl in db.list_group_triggers(chat_id):
            if kw in low:
                await _temp_reply(msg, rep, ttl)
                break


@groups_router.edited_message()
async def on_group_edited(msg: Message, bot: Bot):
    if not msg.from_user or msg.from_user.is_bot:
        return
    gs = db.get_group_settings(msg.chat.id)
    if gs["sec_enabled"]:
        threats = await security.inspect_message_security(bot, msg)
        if threats:
            try:
                await msg.delete()
            except Exception:
                pass
            await send_group_log(
                bot,
                f"[GROUP EDIT THREAT] {html.escape(gs['title'])} | {html.escape(msg.from_user.full_name)}:\n" + "\n".join(f"- {html.escape(t)}" for t in threats),
                category="threats",
            )
            return
    if not gs["log_edits"]:
        return
    with db.get_db() as conn:
        row = conn.execute("SELECT text FROM messages WHERE chat_id = ? AND message_id = ? ORDER BY id DESC LIMIT 1", (msg.chat.id, msg.message_id)).fetchone()
    old_t = row[0] if row else "[не найдено]"
    new_t = msg.text or msg.caption or "[медиа]"
    if old_t != new_t:
        db.record_edit_chain(msg.chat.id, msg.message_id, old_t, new_t)
        await send_group_log(
            bot,
            f"[GROUP EDIT] <b>{html.escape(gs['title'])}</b> | {html.escape(msg.from_user.full_name)}:\n"
            f"<b>Было:</b> {html.escape(old_t[:200])}\n<b>Стало:</b> {html.escape(new_t[:200])}",
            category="edits",
        )


async def group_night_worker(bot: Bot):
    while True:
        try:
            hour = datetime.now().hour
            for cid, title, _, _ in db.list_groups():
                gs = db.get_group_settings(cid)
                if not gs["night_enabled"]:
                    continue
                s_h, e_h = gs["night_start"], gs["night_end"]
                in_night = (hour >= s_h or hour < e_h) if s_h > e_h else (s_h <= hour < e_h)
                if in_night and not gs["night_applied"]:
                    try:
                        await bot.set_chat_permissions(
                            cid,
                            ChatPermissions(can_send_messages=True, can_send_media_messages=False, can_send_other_messages=False, can_add_web_page_previews=False),
                        )
                        db.set_group_field(cid, "night_applied", 1)
                        await bot.send_message(cid, f"[Ночной режим] Медиа и ссылки отключены до {e_h}:00.")
                    except Exception:
                        pass
                elif not in_night and gs["night_applied"]:
                    try:
                        await bot.set_chat_permissions(
                            cid,
                            ChatPermissions(can_send_messages=True, can_send_audios=True, can_send_documents=True, can_send_photos=True, can_send_videos=True, can_send_other_messages=True, can_add_web_page_previews=True),
                        )
                        db.set_group_field(cid, "night_applied", 0)
                        await bot.send_message(cid, "[Утро] Ограничения ночного режима сняты.")
                    except Exception:
                        pass
        except Exception as e:
            logging.warning(f"group_night_worker: {e}")
        await asyncio.sleep(60)