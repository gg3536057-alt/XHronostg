import asyncio
import html
import io
import os
import time
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
import database as db
import security

panel_router = Router()
panel_router.message.filter(
    F.chat.type == "private",
    lambda m: m.from_user and (m.from_user.id == config.OWNER_ID or db.is_admin(m.from_user.id)),
)
panel_router.callback_query.filter(
    lambda c: c.from_user and (c.from_user.id == config.OWNER_ID or db.is_admin(c.from_user.id)),
)

ITEMS_PER_PAGE = 6

PRESET_TEXTS = {
    "std": ("Стандарт", "Проверка проведена, спасибо за ожидание. Пользователь ответит в ближайшее время."),
    "sleep": ("Сплю (ночь)", "Проверка проведена. Сейчас ночное время (пользователь спит) — ответит утром."),
    "busy": ("Занят", "Проверка проведена. Пользователь занят на задаче, ответит как только освободится."),
    "road": ("В дороге", "Проверка проведена. Пользователь в пути, ответит при первой возможности."),
    "weekend": ("Выходные", "Проверка проведена. Выходные дни — пользователь ответит при первой возможности."),
}


class PanelStates(StatesGroup):
    waiting_stopword = State()
    waiting_domain = State()
    waiting_dox_marker = State()
    waiting_macro_trigger = State()
    waiting_macro_content = State()
    waiting_trigger_kw = State()
    waiting_trigger_reply = State()
    waiting_admin_id = State()
    waiting_msg1_text = State()
    waiting_msg2_text = State()
    waiting_greeting_text = State()
    waiting_night_hours = State()
    waiting_search_query = State()
    waiting_crm_note = State()
    waiting_crm_tag = State()
    waiting_crm_search = State()
    waiting_import_json = State()
    waiting_grp_rules = State()
    waiting_grp_welcome = State()
    waiting_grp_night = State()


def is_owner(user_id: int) -> bool:
    return user_id == config.OWNER_ID


def is_xhronos_active() -> bool:
    mode = db.get_setting("mode", "auto")
    if mode == "force_on":
        return True
    if mode == "force_off":
        return False
    timeout = int(db.get_setting("offline_timeout", str(config.DEFAULT_OFFLINE_TIMEOUT)))
    last_act = float(db.get_setting("last_owner_activity", "0"))
    return (time.time() - last_act) >= timeout


def get_ram_usage_mb() -> str:
    try:
        if os.path.isfile("/proc/self/status"):
            with open("/proc/self/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return f"{kb / 1024:.1f} МБ"
    except Exception:
        pass
    return "Локально (PC)"


def format_uptime() -> str:
    sec = int(time.time() - config.START_TIME)
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    return f"{d}д {h}ч {m}м" if d else f"{h}ч {m}м"


def generate_html_history(chat_name: str, rows: list[tuple[str, str, str, float, int]]) -> bytes:
    items = []
    owner_cnt = 0
    peer_cnt = 0
    for s_name, s_text, m_type, ts, s_id in reversed(rows):
        dt = datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M:%S")
        is_own = s_id == config.OWNER_ID
        if is_own:
            owner_cnt += 1
        else:
            peer_cnt += 1
        cls = "owner" if is_own else "peer"
        role = "owner" if is_own else "peer"
        is_media = "1" if m_type != "text" else "0"
        body_html = html.escape(s_text or f"[{m_type}]").replace(chr(10), "<br>")
        items.append(
            f'<div class="msg {cls}" data-role="{role}" data-media="{is_media}">'
            f'<div class="meta">{html.escape(s_name or "Unknown")} | {dt} ({html.escape(m_type)})</div>'
            f'<div class="body">{body_html}</div></div>'
        )
    doc = (
        f'<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>XHronos {html.escape(chat_name)}</title>'
        f'<style>body{{background:#0d1117;color:#e6edf3;font-family:Segoe UI,Arial,sans-serif;max-width:860px;margin:24px auto;padding:0 16px}}'
        f'h2{{border-bottom:1px solid #30363d;padding-bottom:10px;color:#58a6ff}}.bar{{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0;align-items:center}}'
        f'input{{flex:1;min-width:200px;padding:8px 12px;border-radius:8px;border:1px solid #30363d;background:#161b22;color:#e6edf3}}'
        f'button{{padding:8px 12px;border-radius:8px;border:1px solid #30363d;background:#21262d;color:#e6edf3;cursor:pointer}}'
        f'button.act{{background:#1f6feb;border-color:#388bfd}}.stats{{font-size:13px;color:#8b949e;margin-bottom:10px}}'
        f'.msg{{margin:10px 0;padding:10px 14px;border-radius:10px;background:#161b22;border:1px solid #30363d}}'
        f'.owner{{border-left:4px solid #2ea043}}.peer{{border-left:4px solid #58a6ff}}.meta{{font-size:12px;color:#8b949e;margin-bottom:4px}}.body{{font-size:14px;line-height:1.45}}</style>'
        f'</head><body><h2>XHronos {config.VERSION} - {html.escape(chat_name)}</h2>'
        f'<div class="stats">Всего: {len(rows)} | Владелец: {owner_cnt} | Собеседник: {peer_cnt} | Показано: <span id="vis">{len(rows)}</span></div>'
        f'<div class="bar"><input id="q" placeholder="Поиск по тексту или имени..." oninput="flt()">'
        f'<button class="act" onclick="setF(\'all\',this)">Все</button>'
        f'<button onclick="setF(\'owner\',this)">Владелец</button>'
        f'<button onclick="setF(\'peer\',this)">Собеседник</button>'
        f'<button onclick="setF(\'media\',this)">Медиа</button></div>'
        f'<div id="list">{"".join(items)}</div>'
        f'<script>let cur="all";function setF(f,b){{cur=f;document.querySelectorAll(".bar button").forEach(x=>x.classList.remove("act"));b.classList.add("act");flt();}}'
        f'function flt(){{let q=document.getElementById("q").value.toLowerCase(),n=0;document.querySelectorAll(".msg").forEach(m=>{{'
        f'let ok=(cur==="all")||(cur==="media"&&m.dataset.media==="1")||(m.dataset.role===cur);'
        f'if(ok&&q&&!m.innerText.toLowerCase().includes(q))ok=false;m.style.display=ok?"block":"none";if(ok)n++;}});'
        f'document.getElementById("vis").innerText=n;}}</script></body></html>'
    )
    return doc.encode("utf-8")


def cancel_kb(back_cb: str = "nav:main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="[X] Отмена", callback_data=back_cb)]])


# ================= ГЛАВНОЕ МЕНЮ =================
def build_main_text() -> str:
    mode = db.get_setting("mode", "auto")
    timeout = int(db.get_setting("offline_timeout", str(config.DEFAULT_OFFLINE_TIMEOUT)))
    inactive = int(time.time() - float(db.get_setting("last_owner_activity", "0")))
    active = is_xhronos_active()
    stats = db.get_today_stats()
    preset_name = PRESET_TEXTS.get(db.get_setting("preset", "std"), ("Свой", ""))[0]
    lockdown = db.get_bool_setting("lockdown_mode", False)
    quar = db.get_bool_setting("mod_quarantine", False)
    grp_cnt = len(db.list_groups())

    flags = []
    if lockdown:
        flags.append("[LOCKDOWN]")
    if quar:
        flags.append("[КАРАНТИН]")
    flags_str = " | ".join(flags) if flags else "Штатно"

    mode_str = {"auto": f"Авто ({timeout // 60}м)", "force_on": "Принуд. ВКЛ", "force_off": "Принуд. ВЫКЛ"}.get(mode, mode)
    timer_info = f"вкл. через <code>{max(0, timeout - inactive)}с</code>" if (mode == "auto" and not active) else ("охрана активна" if active else "пауза")

    return (
        f"<b>XHronos {config.VERSION} — Центр управления (Xi-18 / Zeta group)</b>\n\n"
        f"- Режим: <b>{mode_str}</b> ({timer_info})\n"
        f"- Статус: <b>{'[ON] АКТИВЕН' if active else '[WAIT] ОЖИДАНИЕ'}</b> | {flags_str} | {preset_name}\n"
        f"- Групп под защитой: <b>{grp_cnt}</b> | RAM: <code>{get_ram_usage_mb()}</code>\n"
        f"- Базы: <code>{len(security.openphish_urls)}</code> OpenPhish | <code>{len(security.abusech_domains)}</code> Abuse.ch\n\n"
        f"<b>Сегодня:</b> пров. <b>{stats['checked']}</b> | угроз <b>{stats['threats']}</b> | "
        f"удал. <b>{stats['deleted']}</b> | новых <b>{stats['new_users']}</b>"
    )


def build_main_kb() -> InlineKeyboardMarkup:
    mode = db.get_setting("mode", "auto")
    lock = db.get_bool_setting("lockdown_mode", False)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=("[*] " if mode == "auto" else "") + "Авто", callback_data="mode:auto"),
            InlineKeyboardButton(text=("[*] " if mode == "force_on" else "") + "Вкл", callback_data="mode:force_on"),
            InlineKeyboardButton(text=("[*] " if mode == "force_off" else "") + "Выкл", callback_data="mode:force_off"),
        ],
        [InlineKeyboardButton(text="[!] БЛОКИРОВКА ВКЛ" if lock else "Режим блокировки (ВЫКЛ)", callback_data="act:lockdown")],
        [InlineKeyboardButton(text="Таймеры и защита", callback_data="nav:settings"), InlineKeyboardButton(text="Пресеты и графики", callback_data="nav:texts")],
        [InlineKeyboardButton(text="Контакты CRM", callback_data="crm:list:all:0"), InlineKeyboardButton(text="Группы", callback_data="grp:list:0")],
        [InlineKeyboardButton(text="Списки и фильтры", callback_data="nav:lists"), InlineKeyboardButton(text="Макросы / Триггеры", callback_data="nav:automation")],
        [InlineKeyboardButton(text="Задачи (.task)", callback_data="list:tasks:0"), InlineKeyboardButton(text="Поиск по архиву", callback_data="act:search")],
        [InlineKeyboardButton(text="Аналитика / Bothost", callback_data="nav:analytics"), InlineKeyboardButton(text="Лог угроз", callback_data="list:threats:0")],
        [InlineKeyboardButton(text="Команда и Бэкап", callback_data="nav:team"), InlineKeyboardButton(text="Утилиты (.gif/.qr)", callback_data="nav:tools_help")],
    ])


def build_team_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Лог угроз", callback_data="list:threats:0"), InlineKeyboardButton(text="Стоп-слова", callback_data="list:stop:0")],
        [InlineKeyboardButton(text="ЧС доменов", callback_data="list:dom:0"), InlineKeyboardButton(text="Обновить базы", callback_data="act:refresh")],
    ])


# ================= НАСТРОЙКИ И МОДУЛИ =================
def build_settings_text() -> str:
    t_off = int(db.get_setting("offline_timeout", "180"))
    t_msg2 = db.get_setting("msg2_display_time", "4.0")
    t_cool = db.get_setting("cooldown_seconds", "90")
    ret = db.get_setting("retention_days", "30")
    return (
        "<b>Настройки таймеров, ротации и модулей</b>\n\n"
        f"- Авто-вкл: <b>{t_off // 60}м</b> | 2-е сообщ.: <b>{t_msg2}с</b> | Кулдаун: <b>{t_cool}с</b>\n"
        f"- Авто-очистка ЛС старше: <b>{ret} дн.</b> (0 = выкл) | Группы: <b>{db.get_setting('group_retention_days', '10')} дн.</b>"
    )


def build_settings_kb() -> InlineKeyboardMarkup:
    t_off = int(db.get_setting("offline_timeout", "180"))
    t_msg2 = float(db.get_setting("msg2_display_time", "4.0"))
    t_cool = int(db.get_setting("cooldown_seconds", "90"))
    ret = int(db.get_setting("retention_days", "30"))
    b = lambda c, l: ("[*] " if c else "") + l
    m = lambda k, l, d=True: ("[ON] " if db.get_bool_setting(k, d) else "[OFF] ") + l
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b(t_off == 60, "1м"), callback_data="set:off:60"), InlineKeyboardButton(text=b(t_off == 180, "3м"), callback_data="set:off:180"), InlineKeyboardButton(text=b(t_off == 300, "5м"), callback_data="set:off:300"), InlineKeyboardButton(text=b(t_off == 600, "10м"), callback_data="set:off:600")],
        [InlineKeyboardButton(text=b(t_msg2 == 2.0, "2с"), callback_data="set:msg2:2.0"), InlineKeyboardButton(text=b(t_msg2 == 4.0, "4с"), callback_data="set:msg2:4.0"), InlineKeyboardButton(text=b(t_msg2 == 6.0, "6с"), callback_data="set:msg2:6.0")],
        [InlineKeyboardButton(text=b(t_cool == 0, "Кулд 0с"), callback_data="set:cool:0"), InlineKeyboardButton(text=b(t_cool == 90, "90с"), callback_data="set:cool:90"), InlineKeyboardButton(text=b(t_cool == 300, "5м"), callback_data="set:cool:300")],
        [InlineKeyboardButton(text=b(ret == 14, "Хран 14д"), callback_data="set:ret:14"), InlineKeyboardButton(text=b(ret == 30, "30д"), callback_data="set:ret:30"), InlineKeyboardButton(text=b(ret == 60, "60д"), callback_data="set:ret:60"), InlineKeyboardButton(text=b(ret == 0, "Вечно"), callback_data="set:ret:0")],
        [InlineKeyboardButton(text=m("mod_anti_del", "Анти-удаление"), callback_data="mod:mod_anti_del"), InlineKeyboardButton(text=m("mod_edit_log", "Лог правок"), callback_data="mod:mod_edit_log")],
        [InlineKeyboardButton(text=m("mod_first_contact", "Новые контакты"), callback_data="mod:mod_first_contact"), InlineKeyboardButton(text=m("mod_first_greeting", "Авто-визитка", False), callback_data="mod:mod_first_greeting")],
        [InlineKeyboardButton(text=m("mod_flood", "Антифлуд"), callback_data="mod:mod_flood"), InlineKeyboardButton(text=m("mod_media_guard", "Антиспам стикер/GIF"), callback_data="mod:mod_media_guard")],
        [InlineKeyboardButton(text=m("mod_block_new_voice", "Блок ГС новым", False), callback_data="mod:mod_block_new_voice"), InlineKeyboardButton(text=m("mod_crypto_guard", "Крипто-скам щит"), callback_data="mod:mod_crypto_guard")],
        [InlineKeyboardButton(text=m("mod_auto_del_threat", "Удалять угрозы"), callback_data="mod:mod_auto_del_threat"), InlineKeyboardButton(text=m("mod_enc_zip", "Блок парольных ZIP"), callback_data="mod:mod_enc_zip")],
        [InlineKeyboardButton(text=m("mod_quarantine", "Карантин", False), callback_data="mod:mod_quarantine"), InlineKeyboardButton(text=m("mod_vip_bypass", "VIP-обход (#vip)"), callback_data="mod:mod_vip_bypass")],
        [InlineKeyboardButton(text=m("mod_auto_read_spam", "Авто-чтение спама"), callback_data="mod:mod_auto_read_spam"), InlineKeyboardButton(text=m("mod_daily_digest", "Дневной дайджест"), callback_data="mod:mod_daily_digest")],
        [InlineKeyboardButton(text=m("mod_triggers", "Автотриггеры"), callback_data="mod:mod_triggers"), InlineKeyboardButton(text=m("mod_triggers_always", "Триггеры всегда", False), callback_data="mod:mod_triggers_always")],
        [InlineKeyboardButton(text=m("mod_ram_guard", "RAM-Guard (Bothost)"), callback_data="mod:mod_ram_guard"), InlineKeyboardButton(text="<< Назад", callback_data="nav:main")],
    ])


# ================= ПРЕСЕТЫ И РАСПИСАНИЯ =================
def build_texts_text() -> str:
    n_on = db.get_bool_setting("night_enabled", False)
    w_on = db.get_bool_setting("weekend_enabled", False)
    n_s, n_e = db.get_setting("night_start", "23"), db.get_setting("night_end", "8")
    return (
        "<b>Пресеты, тексты и расписания</b>\n\n"
        f"- Ночной график: <b>{'[ON] ВКЛ' if n_on else '[OFF] ВЫКЛ'}</b> ({n_s}:00-{n_e}:00)\n"
        f"- Выходные (Сб-Вс): <b>{'[ON] ВКЛ' if w_on else '[OFF] ВЫКЛ'}</b>\n"
        "- Шаблоны: <code>{name}</code>, <code>{username}</code>, <code>{time}</code>, <code>{date}</code>\n\n"
        f"<b>1-е сообщ.:</b> <i>{html.escape(db.get_setting('msg1_text'))}</i>\n"
        f"<b>2-е сообщ.:</b> <i>{html.escape(db.get_setting('msg2_text'))}</i>\n"
        f"<b>Авто-визитка:</b> <i>{html.escape(db.get_setting('first_greeting_text'))}</i>"
    )


def build_texts_kb() -> InlineKeyboardMarkup:
    cur = db.get_setting("preset", "std")
    n_on = db.get_bool_setting("night_enabled", False)
    w_on = db.get_bool_setting("weekend_enabled", False)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=("[*] " if cur == "std" else "") + "Стандарт", callback_data="preset:std"), InlineKeyboardButton(text=("[*] " if cur == "sleep" else "") + "Сплю", callback_data="preset:sleep"), InlineKeyboardButton(text=("[*] " if cur == "weekend" else "") + "Выходные", callback_data="preset:weekend")],
        [InlineKeyboardButton(text=("[*] " if cur == "busy" else "") + "Занят", callback_data="preset:busy"), InlineKeyboardButton(text=("[*] " if cur == "road" else "") + "В дороге", callback_data="preset:road")],
        [InlineKeyboardButton(text=("[ON] " if n_on else "[OFF] ") + "Авто-ночь", callback_data="night:toggle"), InlineKeyboardButton(text="Часы ночи", callback_data="edit:night"), InlineKeyboardButton(text=("[ON] " if w_on else "[OFF] ") + "Авто-выходные", callback_data="weekend:toggle")],
        [InlineKeyboardButton(text="Изм. 1-е сообщ.", callback_data="edit:msg1"), InlineKeyboardButton(text="Изм. 2-е сообщ.", callback_data="edit:msg2"), InlineKeyboardButton(text="Изм. визитку", callback_data="edit:greet")],
        [InlineKeyboardButton(text="Тест анимации XHronos здесь", callback_data="act:test_xhronos")],
        [InlineKeyboardButton(text="<< Назад", callback_data="nav:main")],
    ])


# ================= КОМАНДА, ТОПИКИ, БЭКАП, JSON =================
def build_team_text() -> str:
    routes = db.list_log_routes()
    admins = db.list_admins()
    bkp = db.get_bool_setting("mod_auto_backup", True)
    return (
        "<b>Команда Xi-18 / Zeta group, Топики и Бэкапы</b>\n\n"
        f"- Топики логов: <b>{len(routes)} привязано</b>\n"
        f"- Участников команды: <b>{len(admins)}</b>\n"
        f"- Авто-бэкап БД 24ч: <b>{'[ON] ВКЛ' if bkp else '[OFF] ВЫКЛ'}</b>\n\n"
        "<i>Для топиков: включите 'Темы' в приватной группе, дайте боту админа и отправьте туда</i> <code>/setup_topics</code>."
    )


def build_team_kb() -> InlineKeyboardMarkup:
    bkp = db.get_bool_setting("mod_auto_backup", True)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Участники команды", callback_data="list:admins:0"), InlineKeyboardButton(text="Скачать БД (.zip)", callback_data="act:backup")],
        [InlineKeyboardButton(text="Экспорт правил JSON", callback_data="act:export_json"), InlineKeyboardButton(text="Импорт правил JSON", callback_data="act:import_json")],
        [InlineKeyboardButton(text=("[ON] " if bkp else "[OFF] ") + "Авто-бэкап 24ч", callback_data="team:toggle_bkp"), InlineKeyboardButton(text="Сбросить топики", callback_data="team:reset_topics")],
        [InlineKeyboardButton(text="Обновить базы OpenPhish/Abuse", callback_data="act:refresh")],
        [InlineKeyboardButton(text="<< Назад", callback_data="nav:main")],
    ])


# ================= УПРАВЛЕНИЕ ГРУППАМИ =================
def build_group_view(cid: int) -> tuple[str, InlineKeyboardMarkup]:
    gs = db.get_group_settings(cid)
    t = lambda col, lbl: ("[ON] " if gs[col] else "[OFF] ") + lbl
    text = (
        f"<b>Управление группой: {html.escape(gs['title'])}</b>\n"
        f"- ID: <code>{cid}</code> | Лимит варнов: <b>{gs['warn_limit']}</b>\n"
        f"- Ночной режим: <b>{gs['night_start']}:00-{gs['night_end']}:00</b> | Raid: <b>{'ВКЛ' if gs['raid_mode'] else 'ВЫКЛ'}</b>\n"
        f"- Команды в группе: <code>/warn /mute /ban /purge /slowmode /rules /addfaq /report /top</code>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t("sec_enabled", "Безопасность"), callback_data=f"grp:tog:sec_enabled:{cid}"), InlineKeyboardButton(text=t("antiflood", "Антифлуд"), callback_data=f"grp:tog:antiflood:{cid}")],
        [InlineKeyboardButton(text=t("antiraid", "Антирейд"), callback_data=f"grp:tog:antiraid:{cid}"), InlineKeyboardButton(text=t("raid_mode", "Raid-паника"), callback_data=f"grp:tog:raid_mode:{cid}")],
        [InlineKeyboardButton(text=t("no_channels", "Блок каналов"), callback_data=f"grp:tog:no_channels:{cid}"), InlineKeyboardButton(text=t("no_fwd", "Блок репостов"), callback_data=f"grp:tog:no_fwd:{cid}")],
        [InlineKeyboardButton(text=t("del_service", "Удал. системн."), callback_data=f"grp:tog:del_service:{cid}"), InlineKeyboardButton(text=t("anticaps", "Анти-капс"), callback_data=f"grp:tog:anticaps:{cid}")],
        [InlineKeyboardButton(text=t("antidup", "Анти-дубли"), callback_data=f"grp:tog:antidup:{cid}"), InlineKeyboardButton(text=t("log_edits", "Лог правок"), callback_data=f"grp:tog:log_edits:{cid}")],
        [InlineKeyboardButton(text=t("welcome_enabled", "Приветствие"), callback_data=f"grp:tog:welcome_enabled:{cid}"), InlineKeyboardButton(text=t("welcome_captcha", "Капча входа"), callback_data=f"grp:tog:welcome_captcha:{cid}")],
        [InlineKeyboardButton(text=t("night_enabled", "Тихий час"), callback_data=f"grp:tog:night_enabled:{cid}"), InlineKeyboardButton(text="Часы ночи", callback_data=f"grp:night:{cid}")],
        [InlineKeyboardButton(text="Правила", callback_data=f"grp:rules:{cid}"), InlineKeyboardButton(text="Текст привет.", callback_data=f"grp:welc:{cid}")],
        [InlineKeyboardButton(text="Сброс варнов", callback_data=f"grp:resetw:{cid}"), InlineKeyboardButton(text="Убрать из БД", callback_data=f"grp:del:{cid}")],
        [InlineKeyboardButton(text="<< К группам", callback_data="grp:list:0")],
    ])
    return text, kb


@panel_router.callback_query(F.data.startswith("grp:"))
async def cb_group_panel(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    parts = cb.data.split(":")
    act = parts[1]

    if act == "list":
        await state.clear()
        page = int(parts[2])
        all_g = db.list_groups()
        chunk = all_g[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]
        buttons = []
        for cid, title, sec, raid in chunk:
            st = "[RAID]" if raid else ("[ON]" if sec else "[OFF]")
            buttons.append([InlineKeyboardButton(text=f"{st} {title[:26]}", callback_data=f"grp:view:{cid}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="<< Пред.", callback_data=f"grp:list:{page - 1}"))
        if (page + 1) * ITEMS_PER_PAGE < len(all_g):
            nav.append(InlineKeyboardButton(text="След. >>", callback_data=f"grp:list:{page + 1}"))
        if nav:
            buttons.append(nav)
        buttons.append([InlineKeyboardButton(text="<< Назад", callback_data="nav:main")])
        txt = f"<b>Подключенные группы ({len(all_g)}):</b>\n<i>Добавьте бота в группу с правами админа, и она появится здесь.</i>"
        await cb.message.edit_text(txt, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="HTML")
        await cb.answer()
    elif act == "view":
        txt, kb = build_group_view(int(parts[2]))
        await cb.message.edit_text(txt, reply_markup=kb, parse_mode="HTML")
        await cb.answer()
    elif act == "tog":
        col, cid = parts[2], int(parts[3])
        db.toggle_group_setting(cid, col)
        txt, kb = build_group_view(cid)
        await cb.message.edit_text(txt, reply_markup=kb, parse_mode="HTML")
        await cb.answer("Переключено")
    elif act == "resetw":
        cid = int(parts[2])
        db.reset_all_group_warns(cid)
        await cb.answer("Все варны в группе сброшены", show_alert=True)
    elif act == "del":
        db.delete_group(int(parts[2]))
        cb.data = "grp:list:0"
        await cb_group_panel(cb, state)
    elif act == "rules":
        cid = int(parts[2])
        await state.set_state(PanelStates.waiting_grp_rules)
        await state.update_data(grp_cid=cid)
        await cb.message.edit_text("Отправьте текст правил группы:", reply_markup=cancel_kb(f"grp:view:{cid}"))
        await cb.answer()
    elif act == "welc":
        cid = int(parts[2])
        await state.set_state(PanelStates.waiting_grp_welcome)
        await state.update_data(grp_cid=cid)
        await cb.message.edit_text("Отправьте текст приветствия для новых участников:", reply_markup=cancel_kb(f"grp:view:{cid}"))
        await cb.answer()
    elif act == "night":
        cid = int(parts[2])
        await state.set_state(PanelStates.waiting_grp_night)
        await state.update_data(grp_cid=cid)
        await cb.message.edit_text("Введите часы начала и конца тихого режима (например <code>0 8</code>):", reply_markup=cancel_kb(f"grp:view:{cid}"), parse_mode="HTML")
        await cb.answer()


@panel_router.message(PanelStates.waiting_grp_rules)
async def fsm_grp_rules(msg: Message, state: FSMContext):
    cid = (await state.get_data())["grp_cid"]
    if not msg.text:
        await msg.answer("Отправьте текст правил или нажмите Отмена.", reply_markup=cancel_kb(f"grp:view:{cid}"))
        return
    db.set_group_field(cid, "rules_text", msg.text.strip())
    await state.clear()
    await msg.answer("[OK] Правила сохранены.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="К группе", callback_data=f"grp:view:{cid}")]]))


@panel_router.message(PanelStates.waiting_grp_welcome)
async def fsm_grp_welcome(msg: Message, state: FSMContext):
    cid = (await state.get_data())["grp_cid"]
    if not msg.text:
        await msg.answer("Отправьте текст приветствия или нажмите Отмена.", reply_markup=cancel_kb(f"grp:view:{cid}"))
        return
    db.set_group_field(cid, "welcome_text", msg.text.strip())
    await state.clear()
    await msg.answer("[OK] Приветствие сохранено.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="К группе", callback_data=f"grp:view:{cid}")]]))


@panel_router.message(PanelStates.waiting_grp_night)
async def fsm_grp_night(msg: Message, state: FSMContext):
    cid = (await state.get_data())["grp_cid"]
    parts = (msg.text or "").split()
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        await msg.answer("Введите два числа через пробел, например: <code>0 8</code>.", reply_markup=cancel_kb(f"grp:view:{cid}"), parse_mode="HTML")
        return
    s, e = int(parts[0]) % 24, int(parts[1]) % 24
    db.set_group_field(cid, "night_start", s)
    db.set_group_field(cid, "night_end", e)
    db.set_group_field(cid, "night_enabled", 1)
    await state.clear()
    await msg.answer(f"[OK] Тихий час группы: <b>{s}:00-{e}:00</b> включен.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="К группе", callback_data=f"grp:view:{cid}")]]), parse_mode="HTML")


# ================= БЫСТРЫЕ ДЕЙСТВИЯ ПОД ЛОГАМИ =================
@panel_router.callback_query(F.data.startswith("inc:"))
async def cb_incident_action(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    _, action, uid_s = cb.data.split(":")
    uid = int(uid_s)
    d = db.get_user_dossier(uid)
    if action == "trust":
        new_st = not d["trusted"]
        db.set_trusted(uid, d["full_name"], new_st)
        msg_txt = f"{d['full_name']} добавлен в белый список" if new_st else f"{d['full_name']} убран из белого списка"
    elif action == "mute":
        new_st = not d["muted"]
        db.set_muted(uid, new_st)
        msg_txt = f"{d['full_name']} замьючен" if new_st else f"Мут с {d['full_name']} снят"
    else:
        return await cb.answer()

    trusted = db.is_trusted(uid)
    muted = db.is_muted(uid)
    new_kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="[-] Убрать довер." if trusted else "[+] Доверить", callback_data=f"inc:trust:{uid}"),
            InlineKeyboardButton(text="[+] Размутить" if muted else "[!] Мут", callback_data=f"inc:mute:{uid}"),
        ],
        [
            InlineKeyboardButton(text="Досье CRM", callback_data=f"crm:view:{uid}"),
            InlineKeyboardButton(text="HTML-архив", callback_data=f"crm:act:html:{uid}"),
        ],
    ])
    try:
        await cb.message.edit_reply_markup(reply_markup=new_kb)
    except Exception:
        pass
    await cb.answer(msg_txt)


# ================= ХЭНДЛЕРЫ КОМАНД И НАВИГАЦИИ =================
@panel_router.message(Command("start", "panel"))
async def cmd_start(msg: Message, state: FSMContext):
    await state.clear()
    if is_owner(msg.from_user.id):
        await msg.answer(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")
    else:
        await msg.answer(
            f"<b>Командная панель XHronos {config.VERSION} (Xi-18 / Zeta group)</b>\n"
            "Доступно: <code>/scan ссылка</code>, ЧС доменов, стоп-слова и журнал угроз.",
            reply_markup=build_team_panel_kb(),
            parse_mode="HTML",
        )


@panel_router.message(Command("scan", "check"))
async def cmd_dm_scan(msg: Message):
    parts = (msg.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await msg.answer("Использование: <code>/scan https://example.com</code>", parse_mode="HTML")
        return
    wait_msg = await msg.answer("OSINT-сканирование (GeoIP, SSL, Preview, RDAP, базы)...")
    report = await security.full_osint_scan(parts[1])
    await wait_msg.edit_text(report, parse_mode="HTML")


@panel_router.callback_query(F.data == "nav:main")
async def cb_nav_main(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if is_owner(cb.from_user.id):
        await cb.message.edit_text(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")
    else:
        await cb.message.edit_text("<b>Командная панель XHronos</b>", reply_markup=build_team_panel_kb(), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "act:refresh")
async def cb_refresh(cb: CallbackQuery):
    await cb.answer("Обновляю базы угроз...")
    await security.update_threat_feeds()
    if is_owner(cb.from_user.id):
        await cb.message.edit_text(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")


@panel_router.callback_query(F.data == "act:lockdown")
async def cb_lockdown(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    state = db.toggle_bool_setting("lockdown_mode")
    await cb.message.edit_text(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")
    await cb.answer("Режим блокировки ВКЛЮЧЕН" if state else "Режим блокировки снят", show_alert=True)


@panel_router.callback_query(F.data == "act:test_xhronos")
async def cb_test_xhronos(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    await cb.answer("Запускаю предпросмотр...")
    m1 = await cb.message.answer(db.get_setting("msg1_text"))
    await asyncio.sleep(float(db.get_setting("min_msg1_time", "2.5")))
    try:
        await m1.delete()
    except Exception:
        pass
    m2 = await cb.message.answer(db.get_setting("msg2_text"))
    await asyncio.sleep(float(db.get_setting("msg2_display_time", "4.0")))
    try:
        await m2.delete()
    except Exception:
        pass


@panel_router.callback_query(F.data == "nav:analytics")
async def cb_analytics(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    days = db.get_7day_stats()
    max_chk = max([c for _, c, _, _ in days] + [1])
    chart_lines = []
    for d_lbl, chk, thr, dlt in days:
        bars = "#" * max(1, int((chk / max_chk) * 8)) if chk > 0 else "."
        chart_lines.append(f"<code>{d_lbl}</code> <code>{bars:<8}</code> <b>{chk}</b> (угр:{thr} уд:{dlt})")

    deleters = db.get_top_deleters(5)
    del_lines = [f"- <b>{html.escape(fn)}</b> (@{html.escape(un or 'нет')}): <b>{dc}</b> уд." for _, un, fn, dc in deleters] or ["<i>Пока нет данных</i>"]
    r_cnt, s_cnt, t_cnt, k_cnt = db.get_runtime_counts()

    text = (
        f"<b>Аналитика за 7 дней и Монитор Bothost</b>\n\n"
        f"<b>Ресурсы:</b> Uptime <code>{format_uptime()}</code> | RAM <code>{get_ram_usage_mb()}</code> (порог {config.RAM_WARN_MB} МБ) | БД <code>{db.get_db_size_mb()} МБ</code>\n"
        f"- Контактов: <b>{k_cnt}</b> | Напомин.: <b>{r_cnt}</b> | Отлож.: <b>{s_cnt}</b> | Задач: <b>{t_cnt}</b>\n\n"
        + "\n".join(chart_lines)
        + "\n\n<b>Топ удалятелей:</b>\n"
        + "\n".join(del_lines)
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Удаления за 24ч", callback_data="act:del24"), InlineKeyboardButton(text="Очистка БД", callback_data="act:prune")],
        [InlineKeyboardButton(text="<< Назад", callback_data="nav:main")],
    ])
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "act:del24")
async def cb_del24(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    rows = db.get_deleted_last_24h()
    lines = [
        f"- [{datetime.fromtimestamp(ts).strftime('%H:%M')}] <b>{html.escape(sn)}</b>: {html.escape(pt[:80])}"
        for sn, cn, pt, ts in rows[:15]
    ]
    body = "\n".join(lines) if lines else "<i>За последние 24 часа удалений не зафиксировано.</i>"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="<< Назад", callback_data="nav:analytics")]])
    await cb.message.edit_text(f"<b>Удалённые сообщения за 24 часа ({len(rows)}):</b>\n\n{body}", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "act:prune")
async def cb_prune(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    days = int(db.get_setting("retention_days", "30"))
    grp_days = int(db.get_setting("group_retention_days", "10"))
    if days <= 0:
        days = 30
    await cb.answer("Выполняю очистку БД...")
    removed = await asyncio.to_thread(db.prune_old_messages, days, grp_days)
    await cb.message.answer(f"[OK] Удалено {removed} старых записей (ЛС >{days}д, группы >{grp_days}д)!")
    await cb_analytics(cb)


# ================= КАРТОТЕКА КОНТАКТОВ CRM =================
def _render_crm_list(contacts: list, total: int, tag_filter: str, page: int, actual_tag: str | None, title_override: str | None = None):
    chunk = contacts[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]
    buttons = [[InlineKeyboardButton(text="Поиск контакта CRM", callback_data="crm:search")]]

    if not title_override:
        tags = db.list_all_tags()
        if tags:
            tag_row = [InlineKeyboardButton(text=("* Все" if actual_tag is None else "Все"), callback_data="crm:list:all:0")]
            for tname, tcnt in tags[:3]:
                lbl = f"{'* ' if actual_tag == tname else '#'}{tname}({tcnt})"
                tag_row.append(InlineKeyboardButton(text=lbl[:20], callback_data=f"crm:list:{tname[:16]}:0"))
            buttons.append(tag_row)

    for uid, uname, fname, rep, _ in chunk:
        un_str = f"@{uname}" if uname else str(uid)
        buttons.append([InlineKeyboardButton(text=f"{fname[:18]} ({un_str[:14]}) [{rep}/100]", callback_data=f"crm:view:{uid}")])

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="<< Пред.", callback_data=f"crm:list:{tag_filter}:{page - 1}"))
    if (page + 1) * ITEMS_PER_PAGE < total:
        nav_row.append(InlineKeyboardButton(text="След. >>", callback_data=f"crm:list:{tag_filter}:{page + 1}"))
    if nav_row:
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton(text="<< Назад", callback_data="crm:list:all:0" if title_override else "nav:main")])
    hdr = title_override or (f"<b>Картотека контактов ({total})</b>" + (f" [тег: #{html.escape(actual_tag)}]" if actual_tag else ""))
    return hdr, InlineKeyboardMarkup(inline_keyboard=buttons)


@panel_router.callback_query(F.data.startswith("crm:list:"))
async def cb_crm_list(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    await state.clear()
    _, _, tag_filter, page_str = cb.data.split(":", 3)
    page = int(page_str)
    actual_tag = None if tag_filter == "all" else tag_filter
    contacts = db.list_contacts(actual_tag)
    hdr, kb = _render_crm_list(contacts, len(contacts), tag_filter, page, actual_tag)
    await cb.message.edit_text(hdr, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "crm:search")
async def cb_crm_search(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    await state.set_state(PanelStates.waiting_crm_search)
    await cb.message.edit_text("Введите имя, @username, ID или текст из заметки контакта:", reply_markup=cancel_kb("crm:list:all:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_crm_search)
async def fsm_crm_search(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовый запрос или нажмите Отмена.", reply_markup=cancel_kb("crm:list:all:0"))
        return
    q = msg.text.strip()
    await state.clear()
    contacts = db.search_contacts(q)
    if not contacts:
        await msg.answer(f"По запросу '{html.escape(q)}' контакты не найдены.", reply_markup=cancel_kb("crm:list:all:0"), parse_mode="HTML")
        return
    hdr, kb = _render_crm_list(contacts, len(contacts), "all", 0, None, title_override=f"<b>Найдено контактов ({len(contacts)}):</b>")
    await msg.answer(hdr, reply_markup=kb, parse_mode="HTML")


@panel_router.callback_query(F.data.startswith("crm:view:"))
async def cb_crm_view(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    uid = int(cb.data.split(":")[2])
    d = db.get_user_dossier(uid)
    mc = max(d["msg_count"], 1)
    edit_pct = round((d["edit_count"] / mc) * 100, 1)
    del_pct = round((d["del_count"] / mc) * 100, 1)
    tags_s = " ".join(f"<code>#{html.escape(t)}</code>" for t in d["tags"]) or "<i>нет</i>"
    notes_s = "\n".join(f"  - {html.escape(nt)}" for nt, _ in d["notes"][:4]) or "  <i>нет</i>"
    hist_s = "\n".join(f"  - @{html.escape(u or 'нет')} ({html.escape(fn)})" for u, fn, _ in d["name_history"][:4]) or "  <i>нет</i>"

    text = (
        f"<b>{html.escape(d['full_name'])}</b> (@{html.escape(d['username'] or 'нет')})\n"
        f"- ID: <code>{uid}</code> | Репутация: <b>{d['rep_score']}/100</b>\n"
        f"- Сообщений: <b>{d['msg_count']}</b> | Правок: <b>{d['edit_count']}</b> ({edit_pct}%) | Удалений: <b>{d['del_count']}</b> ({del_pct}%)\n"
        f"- Угроз: <b>{d['threats']}</b> | Доверенный: {'[ДА]' if d['trusted'] else '[НЕТ]'} | Мут: {'[ДА]' if d['muted'] else '[НЕТ]'}\n"
        f"- Теги: {tags_s}\n\n"
        f"<b>Заметки:</b>\n{notes_s}\n\n<b>История ников:</b>\n{hist_s}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="[-] Убрать довер." if d["trusted"] else "[+] Доверить", callback_data=f"crm:act:trust:{uid}"),
            InlineKeyboardButton(text="[+] Размутить" if d["muted"] else "[!] Мут", callback_data=f"crm:act:mute:{uid}"),
        ],
        [
            InlineKeyboardButton(text="+Заметка", callback_data=f"crm:act:note:{uid}"),
            InlineKeyboardButton(text="Упр. заметками", callback_data=f"crm:notes:{uid}"),
        ],
        [
            InlineKeyboardButton(text="+Тег", callback_data=f"crm:act:tag:{uid}"),
            InlineKeyboardButton(text="Упр. тегами", callback_data=f"crm:tags:{uid}"),
        ],
        [
            InlineKeyboardButton(text="Посл. сообщения", callback_data=f"crm:msgs:{uid}"),
            InlineKeyboardButton(text="HTML-архив", callback_data=f"crm:act:html:{uid}"),
        ],
        [InlineKeyboardButton(text="<< К контактам", callback_data="crm:list:all:0")],
    ])
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("crm:msgs:"))
async def cb_crm_msgs(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    uid = int(cb.data.split(":")[2])
    rows = db.get_chat_recent_messages(uid, limit=10)
    lines = []
    for s_name, s_text, m_type, ts, _ in reversed(rows):
        dt = datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")
        lines.append(f"[{dt}] <b>{html.escape(s_name)}</b>: {html.escape((s_text or f'[{m_type}]')[:100])}")
    body = "\n".join(lines) if lines else "<i>Сообщений в базе нет.</i>"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="<< К досье", callback_data=f"crm:view:{uid}")]])
    await cb.message.edit_text(f"<b>Последние 10 сообщений (ID {uid}):</b>\n\n{body}", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("crm:notes:"))
async def cb_crm_notes_mgr(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    uid = int(cb.data.split(":")[2])
    notes = db.get_user_notes_with_id(uid)
    buttons = [[InlineKeyboardButton(text=f"[X] {nt[:28]}", callback_data=f"crm:delnote:{nid}:{uid}")] for nid, nt, _ in notes]
    buttons.append([InlineKeyboardButton(text="<< К досье", callback_data=f"crm:view:{uid}")])
    txt = "<b>Управление заметками (нажмите для удаления):</b>" if notes else "<i>Заметок пока нет.</i>"
    await cb.message.edit_text(txt, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("crm:delnote:"))
async def cb_crm_del_note(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    _, _, nid_s, uid_s = cb.data.split(":")
    db.delete_note_by_id(int(nid_s))
    cb.data = f"crm:notes:{uid_s}"
    await cb_crm_notes_mgr(cb)


@panel_router.callback_query(F.data.startswith("crm:tags:"))
async def cb_crm_tags_mgr(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    uid = int(cb.data.split(":")[2])
    d = db.get_user_dossier(uid)
    buttons = [[InlineKeyboardButton(text=f"[X] #{t}", callback_data=f"crm:deltag:{t}:{uid}")] for t in d["tags"]]
    buttons.append([InlineKeyboardButton(text="<< К досье", callback_data=f"crm:view:{uid}")])
    txt = "<b>Управление тегами (нажмите для удаления):</b>" if d["tags"] else "<i>Тегов пока нет.</i>"
    await cb.message.edit_text(txt, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("crm:deltag:"))
async def cb_crm_del_tag(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    _, _, tag, uid_s = cb.data.split(":")
    db.remove_user_tag(int(uid_s), tag)
    cb.data = f"crm:tags:{uid_s}"
    await cb_crm_tags_mgr(cb)


@panel_router.callback_query(F.data.startswith("crm:act:"))
async def cb_crm_act(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    _, _, act, uid_s = cb.data.split(":")
    uid = int(uid_s)
    d = db.get_user_dossier(uid)

    if act == "trust":
        db.set_trusted(uid, d["full_name"], not d["trusted"])
        cb.data = f"crm:view:{uid}"
        await cb_crm_view(cb)
    elif act == "mute":
        db.set_muted(uid, not d["muted"])
        cb.data = f"crm:view:{uid}"
        await cb_crm_view(cb)
    elif act == "note":
        await state.set_state(PanelStates.waiting_crm_note)
        await state.update_data(crm_uid=uid)
        await cb.message.edit_text(f"Введите заметку для <b>{html.escape(d['full_name'])}</b>:", reply_markup=cancel_kb(f"crm:view:{uid}"), parse_mode="HTML")
        await cb.answer()
    elif act == "tag":
        await state.set_state(PanelStates.waiting_crm_tag)
        await state.update_data(crm_uid=uid)
        await cb.message.edit_text("Введите тег (1 слово до 16 симв., например <code>vip</code>):", reply_markup=cancel_kb(f"crm:view:{uid}"), parse_mode="HTML")
        await cb.answer()
    elif act == "html":
        rows = db.get_chat_recent_messages(uid, limit=300)
        if not rows:
            return await cb.answer("Сообщений в базе пока нет", show_alert=True)
        doc = BufferedInputFile(generate_html_history(d["full_name"], rows), filename=f"history_{uid}.html")
        await cb.message.answer_document(doc, caption=f"HTML-архив {len(rows)} сообщений ({html.escape(d['full_name'])})", parse_mode="HTML")
        await cb.answer()


@panel_router.message(PanelStates.waiting_crm_note)
async def fsm_crm_note(msg: Message, state: FSMContext):
    uid = (await state.get_data())["crm_uid"]
    if not msg.text:
        await msg.answer("Отправьте текстовую заметку или нажмите Отмена.", reply_markup=cancel_kb(f"crm:view:{uid}"))
        return
    await state.clear()
    db.add_note(uid, msg.text.strip())
    await msg.answer("[OK] Заметка добавлена.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть досье", callback_data=f"crm:view:{uid}")]]))


@panel_router.message(PanelStates.waiting_crm_tag)
async def fsm_crm_tag(msg: Message, state: FSMContext):
    uid = (await state.get_data())["crm_uid"]
    if not msg.text:
        await msg.answer("Отправьте текст тега или нажмите Отмена.", reply_markup=cancel_kb(f"crm:view:{uid}"))
        return
    await state.clear()
    tag = msg.text.strip().split()[0].lstrip("#")[:16].lower()
    db.add_user_tag(uid, tag)
    await msg.answer(f"[OK] Тег <code>#{html.escape(tag)}</code> добавлен.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Открыть досье", callback_data=f"crm:view:{uid}")]]), parse_mode="HTML")


# ================= СТАНДАРТНЫЕ НАСТРОЙКИ И ЭКСПОРТ =================
@panel_router.callback_query(F.data.startswith("mode:"))
async def cb_mode(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    new_mode = cb.data.split(":")[1]
    db.set_setting("mode", new_mode)
    if new_mode == "auto":
        db.set_setting("last_owner_activity", str(time.time()))
    await cb.message.edit_text(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")
    await cb.answer("Режим обновлен")


@panel_router.callback_query(F.data == "nav:settings")
async def cb_nav_settings(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    await cb.message.edit_text(build_settings_text(), reply_markup=build_settings_kb(), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("set:"))
async def cb_set_timer(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    _, kind, val = cb.data.split(":")
    mapping = {"off": "offline_timeout", "msg2": "msg2_display_time", "cool": "cooldown_seconds", "ret": "retention_days"}
    if kind in mapping:
        db.set_setting(mapping[kind], val)
    await cb.message.edit_text(build_settings_text(), reply_markup=build_settings_kb(), parse_mode="HTML")
    await cb.answer("Сохранено")


@panel_router.callback_query(F.data.startswith("mod:"))
async def cb_toggle_mod(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    db.toggle_bool_setting(cb.data.split(":")[1])
    await cb.message.edit_text(build_settings_text(), reply_markup=build_settings_kb(), parse_mode="HTML")
    await cb.answer("Переключено")


@panel_router.callback_query(F.data == "nav:texts")
async def cb_nav_texts(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    await state.clear()
    await cb.message.edit_text(build_texts_text(), reply_markup=build_texts_kb(), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("preset:"))
async def cb_preset(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    pkey = cb.data.split(":")[1]
    if pkey in PRESET_TEXTS:
        db.set_setting("preset", pkey)
        db.set_setting("msg2_text", PRESET_TEXTS[pkey][1])
    await cb.message.edit_text(build_texts_text(), reply_markup=build_texts_kb(), parse_mode="HTML")
    await cb.answer("Пресет применен")


@panel_router.callback_query(F.data.in_({"night:toggle", "weekend:toggle"}))
async def cb_sched_toggle(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    key = "night_enabled" if cb.data.startswith("night") else "weekend_enabled"
    db.toggle_bool_setting(key)
    await cb.message.edit_text(build_texts_text(), reply_markup=build_texts_kb(), parse_mode="HTML")
    await cb.answer("Расписание обновлено")


@panel_router.callback_query(F.data == "nav:lists")
async def cb_nav_lists(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Белый список (.trust)", callback_data="list:trust:0"), InlineKeyboardButton(text="Мут (.mute)", callback_data="list:mute:0")],
        [InlineKeyboardButton(text="Стоп-слова", callback_data="list:stop:0"), InlineKeyboardButton(text="ЧС доменов", callback_data="list:dom:0")],
        [InlineKeyboardButton(text="Анти-докс маркеры", callback_data="list:dox:0"), InlineKeyboardButton(text="Команды в чатах", callback_data="nav:help")],
        [InlineKeyboardButton(text="<< Назад", callback_data="nav:main")],
    ])
    await cb.message.edit_text("<b>Управление списками и фильтрами:</b>", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "nav:automation")
async def cb_nav_auto(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Макросы (.слово)", callback_data="list:macros:0"), InlineKeyboardButton(text="Автотриггеры", callback_data="list:triggers:0")],
        [InlineKeyboardButton(text="<< Назад", callback_data="nav:main")],
    ])
    await cb.message.edit_text("<b>Макросы и Автотриггеры</b>", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "nav:team")
async def cb_nav_team(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    await state.clear()
    await cb.message.edit_text(build_team_text(), reply_markup=build_team_kb(), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("team:"))
async def cb_team_act(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    act = cb.data.split(":")[1]
    if act == "toggle_bkp":
        db.toggle_bool_setting("mod_auto_backup")
    elif act == "reset_topics":
        db.clear_log_routes()
        await cb.answer("Топики сброшены", show_alert=True)
    await cb.message.edit_text(build_team_text(), reply_markup=build_team_kb(), parse_mode="HTML")


@panel_router.callback_query(F.data == "act:backup")
async def cb_backup(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    await cb.answer("Создаю архив БД...")
    raw_zip = await asyncio.to_thread(db.create_db_backup_bytes)
    fname = f"xhronos_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.zip"
    await cb.message.answer_document(BufferedInputFile(raw_zip, filename=fname), caption="Снэпшот БД XHronos.")


@panel_router.callback_query(F.data == "act:export_json")
async def cb_export_json(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return
    raw_json = db.export_rules_json()
    await cb.message.answer_document(BufferedInputFile(raw_json, filename="xhronos_rules.json"), caption="Экспорт настроек, макросов, триггеров и ЧС.")
    await cb.answer()


@panel_router.callback_query(F.data == "act:import_json")
async def cb_import_json(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return
    await state.set_state(PanelStates.waiting_import_json)
    await cb.message.edit_text("Отправьте файл <code>xhronos_rules.json</code> в этот чат для импорта:", reply_markup=cancel_kb("nav:team"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_import_json, F.document)
async def fsm_import_json(msg: Message, state: FSMContext):
    await state.clear()
    try:
        buf = io.BytesIO()
        await msg.bot.download(msg.document, destination=buf)
        res = db.import_rules_json(buf.getvalue())
        buf.close()
        await msg.answer(f"[OK] {res}", reply_markup=build_team_kb())
    except Exception as e:
        await msg.answer(f"[ERR] Ошибка импорта: {e}", reply_markup=build_team_kb())


@panel_router.message(PanelStates.waiting_import_json)
async def fsm_import_json_invalid(msg: Message):
    await msg.answer("Прикрепите именно JSON-файл документом или нажмите Отмена.", reply_markup=cancel_kb("nav:team"))


@panel_router.callback_query(F.data == "nav:help")
async def cb_nav_help(cb: CallbackQuery):
    text = (
        "<b>Тихие команды в любом чате (сразу удаляются):</b>\n\n"
        "- <code>.off</code> / <code>.on</code> / <code>.auto</code> — режим охраны\n"
        "- <code>.trust</code> / <code>.untrust</code> — белый список\n"
        "- <code>.mute</code> / <code>.unmute</code> — мут собеседника\n"
        "- <code>.check</code> / <code>.hash</code> (Reply) — скан или MD5/SHA256 хэш\n"
        "- <code>.scan домен</code> — GeoIP, SSL, Preview, RDAP, угрозы\n"
        "- <code>.note текст</code> / <code>.tag слово</code> / <code>.untag слово</code>\n"
        "- <code>.task текст</code> — задача в трекер\n"
        "- <code>.remind 30m текст</code> — напоминалка в ЛС\n"
        "- <code>.later 1h текст</code> — отложенная отправка в чат\n"
        "- <code>.ttl 15s текст</code> — самоуничтожение\n"
        "- <code>.clean 10</code> / <code>.history</code> / <code>.info</code> / <code>.макрос</code>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="<< Назад", callback_data="nav:lists")]])
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "nav:tools_help")
async def cb_tools_help(cb: CallbackQuery):
    text = (
        "<b>Встроенные утилиты (.команды в бизнес-чатах и группах):</b>\n\n"
        "<b>GIF и медиа (Pillow, реплаем на фото или текстом):</b>\n"
        "- <code>.gif текст</code> / <code>.gif matrix текст</code> / <code>.gif pulse текст</code>\n"
        "- <code>.gif shake|spin|pulse|glitch|slide</code> (Reply на фото)\n"
        "- <code>.q</code> (цитата) | <code>.dem Заголовок | Подпись</code> | <code>.meme текст</code>\n"
        "- <code>.sticker</code> (WebP) | <code>.round</code> (круг) | <code>.palette</code> | <code>.ascii</code>\n"
        "- <code>.fx blur|pixel|bw|invert|mirror</code> | <code>.wm текст</code> | <code>.noexif</code>\n\n"
        "<b>Утилиты и текст:</b>\n"
        "- <code>.qr текст</code> | <code>.vcard Имя | Тел | @user</code>\n"
        "- <code>.rate 100 usd rub</code> (BTC/TON/EUR/USD) | <code>.calc 2+2*5</code>\n"
        "- <code>.pass 16</code> | <code>.cleanurl ссылка</code> | <code>.time +3</code> | <code>.timer 5m чай</code>\n"
        "- <code>.layout</code> / <code>.b64</code> / <code>.unb64</code> / <code>.morse</code> / <code>.flip</code> / <code>.zalgo</code> / <code>.count</code>\n"
        "- <code>.roll 100</code> | <code>.coin</code> | <code>.choose А, Б, В</code>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="<< Назад", callback_data="nav:main")]])
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("quar:"))
async def cb_quarantine_action(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    _, action, qid_str = cb.data.split(":")
    item = db.pop_quarantine_item(int(qid_str))
    if not item:
        return await cb.answer("Уже обработано", show_alert=True)
    _, _, user_id, username, mtype, fid, content = item
    if action == "allow":
        await cb.message.edit_text(cb.message.text + "\n\n[OK] <b>Одобрено (отправлено в ЛС).</b>", parse_mode="HTML")
        try:
            if mtype == "document" and fid:
                await cb.bot.send_document(config.OWNER_ID, fid, caption=f"[OK] Карантин ({html.escape(username)}): {html.escape(content)}", parse_mode="HTML")
            elif mtype == "photo" and fid:
                await cb.bot.send_photo(config.OWNER_ID, fid, caption=f"[OK] Карантин ({html.escape(username)}): {html.escape(content)}", parse_mode="HTML")
            else:
                await cb.bot.send_message(config.OWNER_ID, f"[OK] <b>Карантин ({html.escape(username)}):</b>\n{html.escape(content)}", parse_mode="HTML")
        except Exception:
            pass
    elif action == "block":
        db.set_muted(user_id, True)
        db.adjust_reputation(user_id, -30)
        db.log_threat(user_id, username, "Quarantine Block", content[:100])
        await cb.message.edit_text(cb.message.text + "\n\n[!] <b>Заблокировано и отправлено в мут.</b>", parse_mode="HTML")
    await cb.answer()


# ================= ПАГИНАЦИЯ СПИСКОВ И ЗАДАЧ =================
@panel_router.callback_query(F.data.startswith("list:"))
async def cb_list_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, ltype, page_str = cb.data.split(":")
    page = int(page_str)

    if not is_owner(cb.from_user.id) and ltype not in ("stop", "dom", "threats"):
        return await cb.answer("Только для владельца", show_alert=True)

    rows, buttons = [], []
    title, back_target = "", ("nav:main" if not is_owner(cb.from_user.id) else "nav:lists")

    if ltype == "trust":
        title = "<b>Белый список:</b>"
        with db.get_db() as conn:
            all_rows = conn.execute("SELECT user_id, username FROM trusted_users ORDER BY added_at DESC").fetchall()
        total = len(all_rows)
        for uid, uname in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- <b>{html.escape(uname or 'Без имени')}</b> (<code>{uid}</code>)")
            buttons.append([InlineKeyboardButton(text=f"[X] Убрать {uname or uid}", callback_data=f"del:trust:{uid}:{page}")])
    elif ltype == "mute":
        title = "<b>Список мута:</b>"
        with db.get_db() as conn:
            all_rows = conn.execute("SELECT user_id FROM muted_users ORDER BY added_at DESC").fetchall()
        total = len(all_rows)
        for (uid,) in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- ID: <code>{uid}</code>")
            buttons.append([InlineKeyboardButton(text=f"Размутить {uid}", callback_data=f"del:mute:{uid}:{page}")])
    elif ltype == "stop":
        title = "<b>Стоп-слова:</b>"
        all_rows = db.get_stop_words()
        total = len(all_rows)
        for rid, word in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- <code>{html.escape(word)}</code>")
            buttons.append([InlineKeyboardButton(text=f"[X] {word[:22]}", callback_data=f"del:stop:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="[+] Добавить стоп-слово", callback_data="add:stop")])
    elif ltype == "dom":
        title = "<b>Черный список доменов:</b>"
        all_rows = db.get_blacklist_domains()
        total = len(all_rows)
        for rid, dom in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- <code>{html.escape(dom)}</code>")
            buttons.append([InlineKeyboardButton(text=f"[X] {dom[:22]}", callback_data=f"del:dom:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="[+] Добавить домен", callback_data="add:dom")])
    elif ltype == "dox":
        title = "<b>Анти-докс маркеры (личные данные):</b>"
        all_rows = db.get_dox_markers()
        total = len(all_rows)
        for rid, m in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- <code>{html.escape(m[:4])}***</code>")
            buttons.append([InlineKeyboardButton(text=f"[X] {m[:12]}...", callback_data=f"del:dox:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="[+] Добавить маркер", callback_data="add:dox")])
    elif ltype == "macros":
        back_target = "nav:automation"
        title = "<b>Макросы (.слово):</b>"
        all_rows = db.list_macros_with_id()
        total = len(all_rows)
        for rid, trig, cont, mtype in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- [{mtype}] <code>.{html.escape(trig)}</code> - {html.escape(cont[:30])}")
            buttons.append([InlineKeyboardButton(text=f"[X] .{trig[:18]}", callback_data=f"del:macros:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="[+] Создать макрос", callback_data="add:macro")])
    elif ltype == "triggers":
        back_target = "nav:automation"
        title = "<b>Автотриггеры (текст или привязка к .макросу):</b>"
        all_rows = db.list_auto_triggers()
        total = len(all_rows)
        for rid, kw, rep, mtrig in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            target_s = f".{html.escape(mtrig)}" if mtrig else html.escape(rep[:30])
            rows.append(f"- '{html.escape(kw)}' -> {target_s}")
            buttons.append([InlineKeyboardButton(text=f"[X] '{kw[:16]}'", callback_data=f"del:triggers:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="[+] Добавить триггер", callback_data="add:trigger")])
    elif ltype == "admins":
        back_target = "nav:team"
        title = "<b>Команда Xi-18 / Zeta group:</b>"
        all_rows = db.list_admins()
        total = len(all_rows)
        for uid, lbl in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- <b>{html.escape(lbl)}</b> (<code>{uid}</code>)")
            buttons.append([InlineKeyboardButton(text=f"[X] {lbl[:18]}", callback_data=f"del:admins:{uid}:{page}")])
        buttons.append([InlineKeyboardButton(text="[+] Добавить участника", callback_data="add:admin")])
    elif ltype == "tasks":
        back_target = "nav:main"
        title = "<b>Трекер задач (.task в чатах):</b>"
        all_rows = db.list_tasks()
        total = len(all_rows)
        for tid, cid, pname, ttext, done in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"{'[OK]' if done else '[..]'} <b>{html.escape(pname)}</b>: {html.escape(ttext)}")
            buttons.append([
                InlineKeyboardButton(text=f"{'[Отм]' if done else '[Вып]'}: {ttext[:20]}", callback_data=f"task:tog:{tid}:{page}"),
                InlineKeyboardButton(text="[X]", callback_data=f"del:tasks:{tid}:{page}"),
            ])
        if any(r[4] == 1 for r in all_rows):
            buttons.append([InlineKeyboardButton(text="Удалить выполненные", callback_data="task:cleardone")])
    elif ltype == "threats":
        back_target = "nav:main"
        title = "<b>Журнал угроз:</b>"
        with db.get_db() as conn:
            all_rows = conn.execute("SELECT username, details, created_at FROM threat_logs ORDER BY id DESC").fetchall()
        total = len(all_rows)
        for uname, details, ts in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"- [{datetime.fromtimestamp(ts).strftime('%d.%m %H:%M')}] <b>{html.escape(uname)}</b>: {html.escape(details)}")
    else:
        total = 0

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="<< Пред.", callback_data=f"list:{ltype}:{page - 1}"))
    if (page + 1) * ITEMS_PER_PAGE < total:
        nav_row.append(InlineKeyboardButton(text="След. >>", callback_data=f"list:{ltype}:{page + 1}"))
    if nav_row:
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton(text="<< Назад", callback_data=back_target)])
    body = "\n".join(rows) if rows else "<i>Список пока пуст.</i>"
    await cb.message.edit_text(f"{title}\n\n{body}", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("task:"))
async def cb_task_act(cb: CallbackQuery, state: FSMContext):
    parts = cb.data.split(":")
    if parts[1] == "tog":
        db.toggle_task(int(parts[2]))
        cb.data = f"list:tasks:{parts[3]}"
    elif parts[1] == "cleardone":
        db.clear_done_tasks()
        cb.data = "list:tasks:0"
    await cb_list_view(cb, state)


@panel_router.callback_query(F.data.startswith("del:"))
async def cb_delete_item(cb: CallbackQuery, state: FSMContext):
    _, ltype, item_id, _ = cb.data.split(":")
    uid = int(item_id)
    if ltype == "trust":
        db.set_trusted(uid, "", False)
    elif ltype == "mute":
        db.set_muted(uid, False)
    elif ltype == "stop":
        db.delete_stop_word(uid)
    elif ltype == "dom":
        db.delete_blacklist_domain(uid)
    elif ltype == "dox":
        db.delete_dox_marker(uid)
    elif ltype in ("macro", "macros"):
        db.delete_macro_by_rowid(uid)
        ltype = "macros"
    elif ltype == "triggers":
        db.delete_auto_trigger(uid)
    elif ltype == "admins":
        db.remove_admin(uid)
    elif ltype == "tasks":
        db.delete_task(uid)
    cb.data = f"list:{ltype}:0"
    await cb_list_view(cb, state)


# ================= FSM РЕДАКТОРЫ =================
@panel_router.callback_query(F.data == "add:stop")
async def cb_add_stop(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_stopword)
    await cb.message.edit_text("Введите стоп-слово:", reply_markup=cancel_kb("list:stop:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_stopword)
async def fsm_stopword(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовое стоп-слово или нажмите Отмена.", reply_markup=cancel_kb("list:stop:0"))
        return
    db.add_stop_word(msg.text.strip())
    await state.clear()
    await msg.answer(f"[OK] Стоп-слово '<code>{html.escape(msg.text.strip())}</code>' добавлено.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="К списку", callback_data="list:stop:0")]]), parse_mode="HTML")


@panel_router.callback_query(F.data == "add:dom")
async def cb_add_dom(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_domain)
    await cb.message.edit_text("Введите домен (например <code>evil.com</code>):", reply_markup=cancel_kb("list:dom:0"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_domain)
async def fsm_domain(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовый домен или нажмите Отмена.", reply_markup=cancel_kb("list:dom:0"))
        return
    db.add_blacklist_domain(msg.text.strip())
    await state.clear()
    await msg.answer(f"[OK] Домен <code>{html.escape(msg.text.strip())}</code> добавлен.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="К списку", callback_data="list:dom:0")]]), parse_mode="HTML")


@panel_router.callback_query(F.data == "add:dox")
async def cb_add_dox(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_dox_marker)
    await cb.message.edit_text("Введите секретную строку (номер телефона, карты, адрес), упоминания которой нужно перехватывать:", reply_markup=cancel_kb("list:dox:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_dox_marker)
async def fsm_dox(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовый маркер или нажмите Отмена.", reply_markup=cancel_kb("list:dox:0"))
        return
    db.add_dox_marker(msg.text.strip())
    await state.clear()
    await msg.answer("[OK] Анти-докс маркер добавлен.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="К списку", callback_data="list:dox:0")]]))


@panel_router.callback_query(F.data == "add:admin")
async def cb_add_admin(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_admin_id)
    await cb.message.edit_text("Введите <code>ID Имя</code> напарника:", reply_markup=cancel_kb("list:admins:0"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_admin_id)
async def fsm_admin(msg: Message, state: FSMContext):
    if not msg.text or not msg.text.strip().split()[0].isdigit():
        await msg.answer("Отправьте числовой ID (и имя), например: <code>123456789 Иван</code>.", reply_markup=cancel_kb("list:admins:0"), parse_mode="HTML")
        return
    parts = msg.text.strip().split(maxsplit=1)
    uid = int(parts[0])
    lbl = parts[1] if len(parts) > 1 else f"Admin_{uid}"
    db.add_admin(uid, lbl)
    await state.clear()
    await msg.answer(f"[OK] Участник <b>{html.escape(lbl)}</b> добавлен.", reply_markup=build_team_kb(), parse_mode="HTML")


@panel_router.callback_query(F.data == "add:trigger")
async def cb_add_trigger(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_trigger_kw)
    await cb.message.edit_text("Шаг 1/2. Введите ключевое слово:", reply_markup=cancel_kb("list:triggers:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_trigger_kw)
async def fsm_trigger_kw(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текст ключевого слова или нажмите Отмена.", reply_markup=cancel_kb("list:triggers:0"))
        return
    await state.update_data(kw=msg.text.strip().lower())
    await state.set_state(PanelStates.waiting_trigger_reply)
    await msg.answer(
        "Шаг 2/2. Отправьте <b>текст автоответа</b> ИЛИ введите имя существующего макроса с точкой (например <code>.xi</code>), чтобы отправлять медиа-макрос.",
        reply_markup=cancel_kb("list:triggers:0"),
        parse_mode="HTML",
    )


@panel_router.message(PanelStates.waiting_trigger_reply)
async def fsm_trigger_reply(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текст ответа или имя макроса с точкой.", reply_markup=cancel_kb("list:triggers:0"))
        return
    data = await state.get_data()
    val = msg.text.strip()
    if val.startswith(".") and len(val) > 1 and " " not in val:
        db.add_auto_trigger(data["kw"], "", val[1:])
        await msg.answer(f"[OK] Триггер '<code>{html.escape(data['kw'])}</code>' привязан к макросу <code>{html.escape(val)}</code>.", reply_markup=build_main_kb(), parse_mode="HTML")
    else:
        db.add_auto_trigger(data["kw"], val, "")
        await msg.answer("[OK] Текстовый автотриггер сохранен.", reply_markup=build_main_kb())
    await state.clear()


@panel_router.callback_query(F.data == "edit:night")
async def cb_edit_night(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_night_hours)
    await cb.message.edit_text("Введите часы начала и конца ночи (например: <code>23 8</code>):", reply_markup=cancel_kb("nav:texts"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_night_hours)
async def fsm_night_hours(msg: Message, state: FSMContext):
    parts = (msg.text or "").split()
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        await msg.answer("Введите два числа через пробел, например: <code>23 8</code>.", reply_markup=cancel_kb("nav:texts"), parse_mode="HTML")
        return
    s, e = int(parts[0]) % 24, int(parts[1]) % 24
    db.set_setting("night_start", str(s))
    db.set_setting("night_end", str(e))
    db.set_setting("night_enabled", "1")
    await state.clear()
    await msg.answer(f"[OK] Ночной график: <b>{s}:00 - {e}:00</b> включен.", reply_markup=build_texts_kb(), parse_mode="HTML")


@panel_router.callback_query(F.data.in_({"edit:msg1", "edit:msg2", "edit:greet"}))
async def cb_edit_texts(cb: CallbackQuery, state: FSMContext):
    target = cb.data.split(":")[1]
    if target == "msg1":
        await state.set_state(PanelStates.waiting_msg1_text)
        lbl = "1-го сообщения"
    elif target == "msg2":
        await state.set_state(PanelStates.waiting_msg2_text)
        lbl = "2-го сообщения"
    else:
        await state.set_state(PanelStates.waiting_greeting_text)
        lbl = "Авто-визитки"
    await cb.message.edit_text(f"Отправьте новый текст для <b>{lbl}</b>:", reply_markup=cancel_kb("nav:texts"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_msg1_text)
async def fsm_msg1(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовое сообщение или нажмите Отмена.", reply_markup=cancel_kb("nav:texts"))
        return
    db.set_setting("msg1_text", msg.text)
    await state.clear()
    await msg.answer("[OK] Обновлено.", reply_markup=build_texts_kb())


@panel_router.message(PanelStates.waiting_msg2_text)
async def fsm_msg2(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовое сообщение или нажмите Отмена.", reply_markup=cancel_kb("nav:texts"))
        return
    db.set_setting("preset", "custom")
    db.set_setting("msg2_text", msg.text)
    await state.clear()
    await msg.answer("[OK] Обновлено.", reply_markup=build_texts_kb())


@panel_router.message(PanelStates.waiting_greeting_text)
async def fsm_greet(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовое сообщение или нажмите Отмена.", reply_markup=cancel_kb("nav:texts"))
        return
    db.set_setting("first_greeting_text", msg.text)
    await state.clear()
    await msg.answer("[OK] Текст авто-визитки обновлен.", reply_markup=build_texts_kb())


@panel_router.callback_query(F.data == "add:macro")
async def cb_add_macro(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_macro_trigger)
    await cb.message.edit_text("Шаг 1/2. Введите слово-триггер (без точки):", reply_markup=cancel_kb("list:macros:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_macro_trigger)
async def fsm_macro_trig(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовое имя макроса или нажмите Отмена.", reply_markup=cancel_kb("list:macros:0"))
        return
    trig = msg.text.strip().lstrip(".").split()[0].lower()
    if trig:
        await state.update_data(trigger=trig)
        await state.set_state(PanelStates.waiting_macro_content)
        await msg.answer(f"Шаг 2/2. Отправьте текст/фото/файл/видео/ГС для <code>.{html.escape(trig)}</code>:", reply_markup=cancel_kb("list:macros:0"), parse_mode="HTML")


@panel_router.message(PanelStates.waiting_macro_content)
async def fsm_macro_content(msg: Message, state: FSMContext):
    trig = (await state.get_data())["trigger"]
    content = msg.text or msg.caption or ""
    mtype, fid = "text", None
    if msg.photo:
        mtype, fid = "photo", msg.photo[-1].file_id
    elif msg.document:
        mtype, fid = "document", msg.document.file_id
    elif msg.video:
        mtype, fid = "video", msg.video.file_id
    elif msg.voice:
        mtype, fid = "voice", msg.voice.file_id
    db.set_macro(trig, content, mtype, fid)
    await state.clear()
    await msg.answer(f"[OK] Макрос <code>.{html.escape(trig)}</code> сохранен.", reply_markup=build_main_kb(), parse_mode="HTML")


@panel_router.callback_query(F.data == "act:search")
async def cb_search(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_search_query)
    await cb.message.edit_text("Введите слово или имя для поиска по архиву:", reply_markup=cancel_kb("nav:main"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_search_query)
async def fsm_search(msg: Message, state: FSMContext):
    if not msg.text:
        await msg.answer("Отправьте текстовый запрос или нажмите Отмена.", reply_markup=cancel_kb("nav:main"))
        return
    query = msg.text.strip()
    await state.clear()
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT sender_name, text, created_at FROM messages WHERE text LIKE ? OR sender_name LIKE ? ORDER BY id DESC LIMIT 15",
            (f"%{query}%", f"%{query}%"),
        ).fetchall()
    if not rows:
        await msg.answer("Ничего не найдено.", reply_markup=build_main_kb())
        return
    lines = [f"<b>Найдено ({len(rows)}):</b>\n"] + [
        f"- [{datetime.fromtimestamp(ts).strftime('%d.%m %H:%M')}] <b>{html.escape(sn)}</b>: {html.escape((st or '')[:90])}"
        for sn, st, ts in rows
    ]
    await msg.answer("\n".join(lines), reply_markup=build_main_kb(), parse_mode="HTML")