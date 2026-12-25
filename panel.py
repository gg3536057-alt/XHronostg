import html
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
}


class PanelStates(StatesGroup):
    waiting_stopword = State()
    waiting_domain = State()
    waiting_macro_trigger = State()
    waiting_macro_content = State()
    waiting_trigger_kw = State()
    waiting_trigger_reply = State()
    waiting_admin_id = State()
    waiting_msg1_text = State()
    waiting_msg2_text = State()
    waiting_night_hours = State()
    waiting_search_query = State()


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


def cancel_kb(back_cb: str = "nav:main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=back_cb)]])


def build_main_text() -> str:
    mode = db.get_setting("mode", "auto")
    timeout = int(db.get_setting("offline_timeout", str(config.DEFAULT_OFFLINE_TIMEOUT)))
    inactive = int(time.time() - float(db.get_setting("last_owner_activity", "0")))
    active = is_xhronos_active()
    stats = db.get_today_stats()
    preset_name = PRESET_TEXTS.get(db.get_setting("preset", "std"), ("Свой", ""))[0]
    lockdown = db.get_bool_setting("lockdown_mode", False)
    quar = db.get_bool_setting("mod_quarantine", False)

    flags = []
    if lockdown:
        flags.append("🔒 LOCKDOWN")
    if quar:
        flags.append("☣️ КАРАНТИН")
    flags_str = " | ".join(flags) if flags else "Штатный режим"

    mode_str = {"auto": f"Авто ({timeout // 60} мин)", "force_on": "Принуд. ВКЛ", "force_off": "Принуд. ВЫКЛ"}.get(mode, mode)
    timer_info = f"вкл. через <code>{max(0, timeout - inactive)}с</code>" if (mode == "auto" and not active) else ("охрана активна" if active else "пауза")

    return (
        f"🛡 <b>XHronos {config.VERSION} — Центр управления (Xi-18 / Zeta group)</b>\n\n"
        f"• Режим: <b>{mode_str}</b> ({timer_info})\n"
        f"• Статус: <b>{'🟢 АКТИВЕН' if active else '🟡 ОЖИДАНИЕ'}</b> | {flags_str} | {preset_name}\n"
        f"• Базы: <code>{len(security.openphish_urls)}</code> OpenPhish | <code>{len(security.abusech_domains)}</code> Abuse.ch\n\n"
        f"📊 <b>Сегодня:</b> пров. <b>{stats['checked']}</b> | угроз <b>{stats['threats']}</b> | "
        f"удал. <b>{stats['deleted']}</b> | новых <b>{stats['new_users']}</b>"
    )


def build_main_kb() -> InlineKeyboardMarkup:
    mode = db.get_setting("mode", "auto")
    lock = db.get_bool_setting("lockdown_mode", False)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=("✅ " if mode == "auto" else "") + "Авто", callback_data="mode:auto"),
            InlineKeyboardButton(text=("✅ " if mode == "force_on" else "") + "Вкл", callback_data="mode:force_on"),
            InlineKeyboardButton(text=("✅ " if mode == "force_off" else "") + "Выкл", callback_data="mode:force_off"),
        ],
        [
            InlineKeyboardButton(text="🔴 🔒 БЛОКИРОВКА ВКЛ" if lock else "🔒 Режим блокировки (ВЫКЛ)", callback_data="act:lockdown"),
        ],
        [
            InlineKeyboardButton(text="⚙️ Таймеры и защита", callback_data="nav:settings"),
            InlineKeyboardButton(text="🎭 Пресеты и ночь", callback_data="nav:texts"),
        ],
        [
            InlineKeyboardButton(text="📋 Списки и фильтры", callback_data="nav:lists"),
            InlineKeyboardButton(text="⚡ Макросы / Триггеры", callback_data="nav:automation"),
        ],
        [
            InlineKeyboardButton(text="✅ Задачи", callback_data="list:tasks:0"),
            InlineKeyboardButton(text="📊 Аналитика 7д", callback_data="nav:analytics"),
            InlineKeyboardButton(text="🔍 Поиск", callback_data="act:search"),
        ],
        [
            InlineKeyboardButton(text="🚨 Лог угроз", callback_data="list:threats:0"),
            InlineKeyboardButton(text="🏢 Команда и Бэкап", callback_data="nav:team"),
        ],
    ])


def build_team_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚨 Лог угроз", callback_data="list:threats:0"), InlineKeyboardButton(text="🚫 Стоп-слова", callback_data="list:stop:0")],
        [InlineKeyboardButton(text="🌐 ЧС доменов", callback_data="list:dom:0"), InlineKeyboardButton(text="🔄 Обновить базы", callback_data="act:refresh")],
    ])


def build_settings_text() -> str:
    t_off = int(db.get_setting("offline_timeout", "180"))
    t_msg2 = db.get_setting("msg2_display_time", "4.0")
    t_cool = db.get_setting("cooldown_seconds", "90")
    return (
        "⚙️ <b>Настройки таймеров и модулей безопасности</b>\n\n"
        f"• Авто-включение: <b>{t_off // 60} мин.</b> | 2-е сообщ.: <b>{t_msg2} сек.</b> | Кулдаун: <b>{t_cool} сек.</b>"
    )


def build_settings_kb() -> InlineKeyboardMarkup:
    t_off = int(db.get_setting("offline_timeout", "180"))
    t_msg2 = float(db.get_setting("msg2_display_time", "4.0"))
    t_cool = int(db.get_setting("cooldown_seconds", "90"))
    b = lambda c, l: ("✅ " if c else "") + l
    m = lambda k, l, d=True: ("🟢 " if db.get_bool_setting(k, d) else "🔴 ") + l
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=b(t_off == 60, "1м"), callback_data="set:off:60"), InlineKeyboardButton(text=b(t_off == 180, "3м"), callback_data="set:off:180"), InlineKeyboardButton(text=b(t_off == 300, "5м"), callback_data="set:off:300"), InlineKeyboardButton(text=b(t_off == 600, "10м"), callback_data="set:off:600")],
        [InlineKeyboardButton(text=b(t_msg2 == 2.0, "2с"), callback_data="set:msg2:2.0"), InlineKeyboardButton(text=b(t_msg2 == 4.0, "4с"), callback_data="set:msg2:4.0"), InlineKeyboardButton(text=b(t_msg2 == 6.0, "6с"), callback_data="set:msg2:6.0")],
        [InlineKeyboardButton(text=b(t_cool == 0, "Кулдаун 0с"), callback_data="set:cool:0"), InlineKeyboardButton(text=b(t_cool == 90, "90с"), callback_data="set:cool:90"), InlineKeyboardButton(text=b(t_cool == 300, "5м"), callback_data="set:cool:300")],
        [InlineKeyboardButton(text=m("mod_anti_del", "Анти-удаление"), callback_data="mod:mod_anti_del"), InlineKeyboardButton(text=m("mod_edit_log", "Лог правок"), callback_data="mod:mod_edit_log")],
        [InlineKeyboardButton(text=m("mod_first_contact", "Новые контакты"), callback_data="mod:mod_first_contact"), InlineKeyboardButton(text=m("mod_flood", "Антифлуд"), callback_data="mod:mod_flood")],
        [InlineKeyboardButton(text=m("mod_auto_del_threat", "Удалять угрозы"), callback_data="mod:mod_auto_del_threat"), InlineKeyboardButton(text=m("mod_enc_zip", "Блок парольных ZIP"), callback_data="mod:mod_enc_zip")],
        [InlineKeyboardButton(text=m("mod_quarantine", "☣️ Карантин", False), callback_data="mod:mod_quarantine"), InlineKeyboardButton(text=m("mod_triggers", "🤖 Автотриггеры"), callback_data="mod:mod_triggers")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ])


def build_texts_text() -> str:
    n_on = db.get_bool_setting("night_enabled", False)
    n_s, n_e = db.get_setting("night_start", "23"), db.get_setting("night_end", "8")
    return (
        "🎭 <b>Пресеты, тексты и ночной график</b>\n\n"
        f"• Ночной график («🌙 Сплю»): <b>{'🟢 ВКЛ' if n_on else '🔴 ВЫКЛ'}</b> ({n_s}:00 – {n_e}:00)\n\n"
        f"<b>1-е сообщение:</b>\n<i>{html.escape(db.get_setting('msg1_text'))}</i>\n\n"
        f"<b>2-е сообщение:</b>\n<i>{html.escape(db.get_setting('msg2_text'))}</i>"
    )


def build_texts_kb() -> InlineKeyboardMarkup:
    cur = db.get_setting("preset", "std")
    n_on = db.get_bool_setting("night_enabled", False)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=("✅ " if cur == "std" else "") + "Стандарт", callback_data="preset:std"), InlineKeyboardButton(text=("✅ " if cur == "sleep" else "") + "🌙 Сплю", callback_data="preset:sleep")],
        [InlineKeyboardButton(text=("✅ " if cur == "busy" else "") + "💼 Занят", callback_data="preset:busy"), InlineKeyboardButton(text=("✅ " if cur == "road" else "") + "🚗 В дороге", callback_data="preset:road")],
        [InlineKeyboardButton(text=("🟢 " if n_on else "🔴 ") + "Авто-ночь", callback_data="night:toggle"), InlineKeyboardButton(text="🕘 Задать часы ночи", callback_data="edit:night")],
        [InlineKeyboardButton(text="✏️ Изм. 1-е сообщ.", callback_data="edit:msg1"), InlineKeyboardButton(text="✏️ Изм. 2-е сообщ.", callback_data="edit:msg2")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ])


def build_team_text() -> str:
    routes = db.list_log_routes()
    admins = db.list_admins()
    bkp = db.get_bool_setting("mod_auto_backup", True)
    return (
        "🏢 <b>Команда Xi-18 / Zeta group, Топики и Бэкапы</b>\n\n"
        f"• Топики логов: <b>{len(routes)} привязано</b>\n"
        f"• Участников команды: <b>{len(admins)}</b>\n"
        f"• Авто-бэкап каждые 24ч: <b>{'🟢 ВКЛ' if bkp else '🔴 ВЫКЛ'}</b>\n\n"
        "<i>Для топиков: включите «Темы» в приватной группе, дайте боту админа и отправьте туда</i> <code>/setup_topics</code>."
    )


def build_team_kb() -> InlineKeyboardMarkup:
    bkp = db.get_bool_setting("mod_auto_backup", True)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Участники команды", callback_data="list:admins:0"), InlineKeyboardButton(text="💾 Скачать бэкап", callback_data="act:backup")],
        [InlineKeyboardButton(text=("🟢 " if bkp else "🔴 ") + "Авто-бэкап 24ч", callback_data="team:toggle_bkp"), InlineKeyboardButton(text="🧹 Сбросить топики", callback_data="team:reset_topics")],
        [InlineKeyboardButton(text="🔄 Обновить базы OpenPhish/Abuse", callback_data="act:refresh")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ])


@panel_router.message(Command("start", "panel"))
async def cmd_start(msg: Message, state: FSMContext):
    await state.clear()
    if is_owner(msg.from_user.id):
        await msg.answer(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")
    else:
        await msg.answer(
            f"🛡 <b>Командная панель XHronos {config.VERSION} (Xi-18 / Zeta group)</b>\n"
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
    wait_msg = await msg.answer("🔎 Провожу OSINT-сканирование (RDAP, редиректы, базы)...")
    report = await security.full_osint_scan(parts[1])
    await wait_msg.edit_text(report, parse_mode="HTML")


@panel_router.callback_query(F.data == "nav:main")
async def cb_nav_main(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if is_owner(cb.from_user.id):
        await cb.message.edit_text(build_main_text(), reply_markup=build_main_kb(), parse_mode="HTML")
    else:
        await cb.message.edit_text("🛡 <b>Командная панель XHronos</b>", reply_markup=build_team_panel_kb(), parse_mode="HTML")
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
    await cb.answer("🔒 Режим блокировки ВКЛЮЧЕН" if state else "🔓 Режим блокировки снят", show_alert=True)


@panel_router.callback_query(F.data == "nav:analytics")
async def cb_analytics(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    days = db.get_7day_stats()
    max_chk = max([c for _, c, _, _ in days] + [1])
    chart_lines = []
    for d_lbl, chk, thr, dlt in days:
        bars = "█" * max(1, int((chk / max_chk) * 8)) if chk > 0 else "·"
        chart_lines.append(f"<code>{d_lbl}</code> {bars} <b>{chk}</b> (🚨{thr} 🗑{dlt})")

    deleters = db.get_top_deleters(5)
    del_lines = [f"• <b>{html.escape(fn)}</b> (@{html.escape(un or 'нет')}): <b>{dc}</b> уд." for _, un, fn, dc in deleters] or ["<i>Пока нет данных</i>"]

    text = (
        f"📊 <b>Аналитика за 7 дней</b> (БД: <code>{db.get_db_size_mb()} МБ</code>)\n\n"
        + "\n".join(chart_lines)
        + "\n\n🗑 <b>Топ удалятелей сообщений:</b>\n"
        + "\n".join(del_lines)
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧹 Очистить архив старше 90 дн.", callback_data="act:prune90")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ])
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "act:prune90")
async def cb_prune(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    removed = db.prune_old_messages(90)
    await cb.answer(f"Удалено {removed} старых записей, БД сжата!", show_alert=True)
    await cb_analytics(cb)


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
        return await cb.answer("Только для владельца", show_alert=True)
    _, kind, val = cb.data.split(":")
    mapping = {"off": "offline_timeout", "msg2": "msg2_display_time", "cool": "cooldown_seconds"}
    if kind in mapping:
        db.set_setting(mapping[kind], val)
    await cb.message.edit_text(build_settings_text(), reply_markup=build_settings_kb(), parse_mode="HTML")
    await cb.answer("Сохранено")


@panel_router.callback_query(F.data.startswith("mod:"))
async def cb_toggle_mod(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    db.toggle_bool_setting(cb.data.split(":")[1])
    await cb.message.edit_text(build_settings_text(), reply_markup=build_settings_kb(), parse_mode="HTML")
    await cb.answer("Переключено")


@panel_router.callback_query(F.data == "nav:texts")
async def cb_nav_texts(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    await state.clear()
    await cb.message.edit_text(build_texts_text(), reply_markup=build_texts_kb(), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("preset:"))
async def cb_preset(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    pkey = cb.data.split(":")[1]
    if pkey in PRESET_TEXTS:
        db.set_setting("preset", pkey)
        db.set_setting("msg2_text", PRESET_TEXTS[pkey][1])
    await cb.message.edit_text(build_texts_text(), reply_markup=build_texts_kb(), parse_mode="HTML")
    await cb.answer("Пресет применен")


@panel_router.callback_query(F.data == "night:toggle")
async def cb_night_toggle(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    db.toggle_bool_setting("night_enabled")
    await cb.message.edit_text(build_texts_text(), reply_markup=build_texts_kb(), parse_mode="HTML")
    await cb.answer("График переключен")


@panel_router.callback_query(F.data == "nav:lists")
async def cb_nav_lists(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤝 Белый список (.trust)", callback_data="list:trust:0"), InlineKeyboardButton(text="🔇 Мут (.mute)", callback_data="list:mute:0")],
        [InlineKeyboardButton(text="🚫 Стоп-слова", callback_data="list:stop:0"), InlineKeyboardButton(text="🌐 ЧС доменов", callback_data="list:dom:0")],
        [InlineKeyboardButton(text="📖 Все команды в чатах", callback_data="nav:help")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ])
    await cb.message.edit_text("📋 <b>Управление списками и фильтрами:</b>", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "nav:automation")
async def cb_nav_auto(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚡ Макросы (.слово)", callback_data="list:macros:0"), InlineKeyboardButton(text="🤖 Автотриггеры", callback_data="list:triggers:0")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ])
    await cb.message.edit_text("⚡ <b>Макросы и Автотриггеры</b>", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data == "nav:team")
async def cb_nav_team(cb: CallbackQuery, state: FSMContext):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
    await state.clear()
    await cb.message.edit_text(build_team_text(), reply_markup=build_team_kb(), parse_mode="HTML")
    await cb.answer()


@panel_router.callback_query(F.data.startswith("team:"))
async def cb_team_act(cb: CallbackQuery):
    if not is_owner(cb.from_user.id):
        return await cb.answer("Только для владельца", show_alert=True)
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
        return await cb.answer("Только для владельца", show_alert=True)
    await cb.answer("Создаю архив БД...")
    raw_zip = db.create_db_backup_bytes()
    fname = f"xhronos_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.zip"
    await cb.message.answer_document(BufferedInputFile(raw_zip, filename=fname), caption="💾 Снэпшот БД XHronos.")


@panel_router.callback_query(F.data == "nav:help")
async def cb_nav_help(cb: CallbackQuery):
    text = (
        "📖 <b>Тихие команды в любом чате (сразу удаляются):</b>\n\n"
        "• <code>.off</code> / <code>.on</code> / <code>.auto</code> — режим охраны\n"
        "• <code>.trust</code> / <code>.untrust</code> — белый список\n"
        "• <code>.mute</code> / <code>.unmute</code> — мут собеседника\n"
        "• <code>.check</code> (Reply) — скан сообщения\n"
        "• <code>.scan домен</code> — полный OSINT-отчет (IP, RDAP, угрозы)\n"
        "• <code>.note текст</code> — заметка по человеку\n"
        "• <code>.task текст</code> — добавить задачу в трекер\n"
        "• <code>.remind 30m текст</code> — напоминалка вам в ЛС\n"
        "• <code>.later 1h текст</code> — отложенная отправка в этот чат\n"
        "• <code>.ttl 15s текст</code> — самоуничтожающееся сообщение\n"
        "• <code>.clean 10</code> — удалить последние 10 сообщений\n"
        "• <code>.history</code> — экспорт переписки в HTML\n"
        "• <code>.info</code> — досье, репутация, заметки, ники\n"
        "• <code>.макрос</code> — вставка шаблона или медиа"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:lists")]])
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
        await cb.message.edit_text(cb.message.text + "\n\n✅ <b>Одобрено (отправлено в ЛС).</b>", parse_mode="HTML")
        try:
            if mtype == "document" and fid:
                await cb.bot.send_document(config.OWNER_ID, fid, caption=f"✅ Карантин ({html.escape(username)}): {html.escape(content)}", parse_mode="HTML")
            elif mtype == "photo" and fid:
                await cb.bot.send_photo(config.OWNER_ID, fid, caption=f"✅ Карантин ({html.escape(username)}): {html.escape(content)}", parse_mode="HTML")
            else:
                await cb.bot.send_message(config.OWNER_ID, f"✅ <b>Карантин ({html.escape(username)}):</b>\n{html.escape(content)}", parse_mode="HTML")
        except Exception:
            pass
    elif action == "block":
        db.set_muted(user_id, True)
        db.adjust_reputation(user_id, -30)
        db.log_threat(user_id, username, "Quarantine Block", content[:100])
        await cb.message.edit_text(cb.message.text + "\n\n🚫 <b>Заблокировано и отправлено в мут.</b>", parse_mode="HTML")
    await cb.answer()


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
        title = "🤝 <b>Белый список:</b>"
        with db.get_db() as conn:
            all_rows = conn.execute("SELECT user_id, username FROM trusted_users ORDER BY added_at DESC").fetchall()
        total = len(all_rows)
        for uid, uname in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• <b>{html.escape(uname or 'Без имени')}</b> (<code>{uid}</code>)")
            buttons.append([InlineKeyboardButton(text=f"❌ Убрать {uname or uid}", callback_data=f"del:trust:{uid}:{page}")])
    elif ltype == "mute":
        title = "🔇 <b>Список мута:</b>"
        with db.get_db() as conn:
            all_rows = conn.execute("SELECT user_id FROM muted_users ORDER BY added_at DESC").fetchall()
        total = len(all_rows)
        for (uid,) in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• ID: <code>{uid}</code>")
            buttons.append([InlineKeyboardButton(text=f"🔊 Размутить {uid}", callback_data=f"del:mute:{uid}:{page}")])
    elif ltype == "stop":
        title = "🚫 <b>Стоп-слова:</b>"
        all_rows = db.get_stop_words()
        total = len(all_rows)
        for rid, word in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• <code>{html.escape(word)}</code>")
            buttons.append([InlineKeyboardButton(text=f"❌ {word[:22]}", callback_data=f"del:stop:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="➕ Добавить стоп-слово", callback_data="add:stop")])
    elif ltype == "dom":
        title = "🌐 <b>Черный список доменов:</b>"
        all_rows = db.get_blacklist_domains()
        total = len(all_rows)
        for rid, dom in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• <code>{html.escape(dom)}</code>")
            buttons.append([InlineKeyboardButton(text=f"❌ {dom[:22]}", callback_data=f"del:dom:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="➕ Добавить домен", callback_data="add:dom")])
    elif ltype == "macros":
        back_target = "nav:automation"
        title = "⚡ <b>Макросы (.слово):</b>"
        all_rows = db.list_macros_with_id()
        total = len(all_rows)
        for rid, trig, cont, mtype in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• [{mtype}] <code>.{html.escape(trig)}</code> — {html.escape(cont[:30])}")
            buttons.append([InlineKeyboardButton(text=f"❌ .{trig[:18]}", callback_data=f"del:macro:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="➕ Создать макрос", callback_data="add:macro")])
    elif ltype == "triggers":
        back_target = "nav:automation"
        title = "🤖 <b>Автотриггеры:</b>"
        all_rows = db.list_auto_triggers()
        total = len(all_rows)
        for rid, kw, rep in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• «<code>{html.escape(kw)}</code>» → {html.escape(rep[:35])}")
            buttons.append([InlineKeyboardButton(text=f"❌ «{kw[:16]}»", callback_data=f"del:triggers:{rid}:{page}")])
        buttons.append([InlineKeyboardButton(text="➕ Добавить триггер", callback_data="add:trigger")])
    elif ltype == "admins":
        back_target = "nav:team"
        title = "👥 <b>Команда Xi-18 / Zeta group:</b>"
        all_rows = db.list_admins()
        total = len(all_rows)
        for uid, lbl in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            rows.append(f"• <b>{html.escape(lbl)}</b> (<code>{uid}</code>)")
            buttons.append([InlineKeyboardButton(text=f"❌ {lbl[:18]}", callback_data=f"del:admins:{uid}:{page}")])
        buttons.append([InlineKeyboardButton(text="➕ Добавить участника", callback_data="add:admin")])
    elif ltype == "tasks":
        back_target = "nav:main"
        title = "✅ <b>Трекер задач (.task в чатах):</b>"
        all_rows = db.list_tasks()
        total = len(all_rows)
        for tid, cid, pname, ttext, done in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            mark = "✅" if done else "⏳"
            rows.append(f"{mark} <b>{html.escape(pname)}</b>: {html.escape(ttext)}")
            buttons.append([
                InlineKeyboardButton(text=f"{'↩️ Вернуть' if done else '☑️ Готово'}: {ttext[:18]}", callback_data=f"task:tog:{tid}:{page}"),
                InlineKeyboardButton(text="🗑", callback_data=f"del:tasks:{tid}:{page}"),
            ])
        if any(r[4] == 1 for r in all_rows):
            buttons.append([InlineKeyboardButton(text="🧹 Удалить выполненные", callback_data="task:cleardone")])
    elif ltype == "threats":
        back_target = "nav:main"
        title = "🚨 <b>Журнал угроз:</b>"
        with db.get_db() as conn:
            all_rows = conn.execute("SELECT username, details, created_at FROM threat_logs ORDER BY id DESC").fetchall()
        total = len(all_rows)
        for uname, details, ts in all_rows[page * ITEMS_PER_PAGE : (page + 1) * ITEMS_PER_PAGE]:
            dt = datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")
            rows.append(f"• [{dt}] <b>{html.escape(uname)}</b>: {html.escape(details)}")
    else:
        total = 0

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Пред.", callback_data=f"list:{ltype}:{page - 1}"))
    if (page + 1) * ITEMS_PER_PAGE < total:
        nav_row.append(InlineKeyboardButton(text="След. ▶️", callback_data=f"list:{ltype}:{page + 1}"))
    if nav_row:
        buttons.append(nav_row)

    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_target)])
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
    elif ltype == "macro":
        db.delete_macro_by_rowid(uid)
    elif ltype == "triggers":
        db.delete_auto_trigger(uid)
    elif ltype == "admins":
        db.remove_admin(uid)
    elif ltype == "tasks":
        db.delete_task(uid)
    cb.data = f"list:{ltype}:0"
    await cb_list_view(cb, state)


@panel_router.callback_query(F.data == "add:stop")
async def cb_add_stop(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_stopword)
    await cb.message.edit_text("Введите стоп-слово или фразу:", reply_markup=cancel_kb("list:stop:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_stopword)
async def fsm_stopword(msg: Message, state: FSMContext):
    if msg.text:
        db.add_stop_word(msg.text.strip())
        await msg.answer(f"✅ Стоп-слово «<code>{html.escape(msg.text.strip())}</code>» добавлено.", parse_mode="HTML")
    await state.clear()


@panel_router.callback_query(F.data == "add:dom")
async def cb_add_dom(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_domain)
    await cb.message.edit_text("Введите домен (например <code>evil.com</code>):", reply_markup=cancel_kb("list:dom:0"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_domain)
async def fsm_domain(msg: Message, state: FSMContext):
    if msg.text:
        db.add_blacklist_domain(msg.text.strip())
        await msg.answer(f"✅ Домен <code>{html.escape(msg.text.strip())}</code> добавлен.", parse_mode="HTML")
    await state.clear()


@panel_router.callback_query(F.data == "add:admin")
async def cb_add_admin(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_admin_id)
    await cb.message.edit_text("Введите <code>ID Имя</code> напарника:", reply_markup=cancel_kb("list:admins:0"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_admin_id)
async def fsm_admin(msg: Message, state: FSMContext):
    parts = (msg.text or "").strip().split(maxsplit=1)
    if parts and parts[0].isdigit():
        uid = int(parts[0])
        lbl = parts[1] if len(parts) > 1 else f"Admin_{uid}"
        db.add_admin(uid, lbl)
        await msg.answer(f"✅ Участник <b>{html.escape(lbl)}</b> добавлен.", reply_markup=build_team_kb(), parse_mode="HTML")
    await state.clear()


@panel_router.callback_query(F.data == "add:trigger")
async def cb_add_trigger(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_trigger_kw)
    await cb.message.edit_text("Шаг 1/2. Введите ключевое слово:", reply_markup=cancel_kb("list:triggers:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_trigger_kw)
async def fsm_trigger_kw(msg: Message, state: FSMContext):
    if msg.text:
        await state.update_data(kw=msg.text.strip().lower())
        await state.set_state(PanelStates.waiting_trigger_reply)
        await msg.answer("Шаг 2/2. Введите текст автоответа:", reply_markup=cancel_kb("list:triggers:0"))


@panel_router.message(PanelStates.waiting_trigger_reply)
async def fsm_trigger_reply(msg: Message, state: FSMContext):
    data = await state.get_data()
    if msg.text:
        db.add_auto_trigger(data["kw"], msg.text)
        await msg.answer("✅ Автотриггер сохранен!", reply_markup=build_main_kb())
    await state.clear()


@panel_router.callback_query(F.data == "edit:night")
async def cb_edit_night(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_night_hours)
    await cb.message.edit_text("Введите часы начала и конца ночи через пробел (например: <code>23 8</code>):", reply_markup=cancel_kb("nav:texts"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_night_hours)
async def fsm_night_hours(msg: Message, state: FSMContext):
    parts = (msg.text or "").split()
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        s, e = int(parts[0]) % 24, int(parts[1]) % 24
        db.set_setting("night_start", str(s))
        db.set_setting("night_end", str(e))
        db.set_setting("night_enabled", "1")
        await msg.answer(f"✅ Ночной график: <b>{s}:00 – {e}:00</b> включен.", reply_markup=build_texts_kb(), parse_mode="HTML")
    await state.clear()


@panel_router.callback_query(F.data == "edit:msg1")
async def cb_edit_msg1(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_msg1_text)
    await cb.message.edit_text("Отправьте новый текст для <b>1-го сообщения</b>:", reply_markup=cancel_kb("nav:texts"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_msg1_text)
async def fsm_msg1(msg: Message, state: FSMContext):
    if msg.text:
        db.set_setting("msg1_text", msg.text)
        await msg.answer("✅ Обновлено.", reply_markup=build_texts_kb())
    await state.clear()


@panel_router.callback_query(F.data == "edit:msg2")
async def cb_edit_msg2(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_msg2_text)
    await cb.message.edit_text("Отправьте новый текст для <b>2-го сообщения</b>:", reply_markup=cancel_kb("nav:texts"), parse_mode="HTML")
    await cb.answer()


@panel_router.message(PanelStates.waiting_msg2_text)
async def fsm_msg2(msg: Message, state: FSMContext):
    if msg.text:
        db.set_setting("preset", "custom")
        db.set_setting("msg2_text", msg.text)
        await msg.answer("✅ Обновлено.", reply_markup=build_texts_kb())
    await state.clear()


@panel_router.callback_query(F.data == "add:macro")
async def cb_add_macro(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_macro_trigger)
    await cb.message.edit_text("Шаг 1/2. Введите короткое слово-триггер (без точки):", reply_markup=cancel_kb("list:macros:0"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_macro_trigger)
async def fsm_macro_trig(msg: Message, state: FSMContext):
    trig = (msg.text or "").strip().lstrip(".").split()[0].lower()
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
    await msg.answer(f"✅ Макрос <code>.{html.escape(trig)}</code> сохранен!", reply_markup=build_main_kb(), parse_mode="HTML")


@panel_router.callback_query(F.data == "act:search")
async def cb_search(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.waiting_search_query)
    await cb.message.edit_text("🔍 Введите слово или имя для поиска по архиву:", reply_markup=cancel_kb("nav:main"))
    await cb.answer()


@panel_router.message(PanelStates.waiting_search_query)
async def fsm_search(msg: Message, state: FSMContext):
    query = (msg.text or "").strip()
    await state.clear()
    if not query:
        return
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT sender_name, text, created_at FROM messages WHERE text LIKE ? OR sender_name LIKE ? ORDER BY id DESC LIMIT 15",
            (f"%{query}%", f"%{query}%"),
        ).fetchall()
    if not rows:
        await msg.answer("Ничего не найдено.", reply_markup=build_main_kb())
        return
    lines = [f"🔍 <b>Найдено ({len(rows)}):</b>\n"] + [
        f"• [{datetime.fromtimestamp(ts).strftime('%d.%m %H:%M')}] <b>{html.escape(sn)}</b>: {html.escape((st or '')[:90])}"
        for sn, st, ts in rows
    ]
    await msg.answer("\n".join(lines), reply_markup=build_main_kb(), parse_mode="HTML")