import io
import json
import os
import sqlite3
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Optional

from aiogram.types import Message
import config


@contextmanager
def get_db():
    conn = sqlite3.connect(config.DB_PATH)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                business_connection_id TEXT,
                chat_id INTEGER,
                message_id INTEGER,
                sender_id INTEGER,
                sender_name TEXT,
                text TEXT,
                msg_type TEXT,
                file_id TEXT,
                reply_preview TEXT DEFAULT '',
                created_at REAL
            )
        """)
        msg_cols = {row[1] for row in c.execute("PRAGMA table_info(messages)").fetchall()}
        if "reply_preview" not in msg_cols:
            c.execute("ALTER TABLE messages ADD COLUMN reply_preview TEXT DEFAULT ''")
        c.execute("CREATE INDEX IF NOT EXISTS idx_msg_lookup ON messages(chat_id, message_id)")

        c.execute("""
            CREATE TABLE IF NOT EXISTS message_edits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                message_id INTEGER,
                version_text TEXT,
                edited_at REAL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_edit_lookup ON message_edits(chat_id, message_id)")

        c.execute("CREATE TABLE IF NOT EXISTS trusted_users (user_id INTEGER PRIMARY KEY, username TEXT, added_at REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS muted_users (user_id INTEGER PRIMARY KEY, added_at REAL)")
        c.execute("""
            CREATE TABLE IF NOT EXISTS threat_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                threat_type TEXT,
                details TEXT,
                created_at REAL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS known_users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                first_seen REAL,
                last_seen REAL,
                rep_score INTEGER DEFAULT 50,
                msg_count INTEGER DEFAULT 0,
                edit_count INTEGER DEFAULT 0,
                del_count INTEGER DEFAULT 0
            )
        """)
        ku_cols = {row[1] for row in c.execute("PRAGMA table_info(known_users)").fetchall()}
        for col, cdef in (
            ("rep_score", "INTEGER DEFAULT 50"),
            ("msg_count", "INTEGER DEFAULT 0"),
            ("edit_count", "INTEGER DEFAULT 0"),
            ("del_count", "INTEGER DEFAULT 0"),
        ):
            if col not in ku_cols:
                c.execute(f"ALTER TABLE known_users ADD COLUMN {col} {cdef}")

        c.execute("""
            CREATE TABLE IF NOT EXISTS user_name_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                full_name TEXT,
                changed_at REAL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS user_tags (
                user_id INTEGER,
                tag TEXT,
                PRIMARY KEY (user_id, tag)
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS macros (
                trigger TEXT PRIMARY KEY,
                content TEXT,
                media_type TEXT DEFAULT 'text',
                file_id TEXT
            )
        """)
        m_cols = {row[1] for row in c.execute("PRAGMA table_info(macros)").fetchall()}
        if "media_type" not in m_cols:
            c.execute("ALTER TABLE macros ADD COLUMN media_type TEXT DEFAULT 'text'")
        if "file_id" not in m_cols:
            c.execute("ALTER TABLE macros ADD COLUMN file_id TEXT")

        c.execute("""
            CREATE TABLE IF NOT EXISTS auto_triggers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT UNIQUE,
                reply_text TEXT,
                macro_trigger TEXT DEFAULT ''
            )
        """)
        at_cols = {row[1] for row in c.execute("PRAGMA table_info(auto_triggers)").fetchall()}
        if "macro_trigger" not in at_cols:
            c.execute("ALTER TABLE auto_triggers ADD COLUMN macro_trigger TEXT DEFAULT ''")

        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS user_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, note_text TEXT, created_at REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, target_name TEXT, remind_text TEXT, remind_at REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS scheduled_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conn_id TEXT, chat_id INTEGER, text_content TEXT, send_at REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, peer_name TEXT, task_text TEXT, is_done INTEGER DEFAULT 0, created_at REAL)")
        c.execute("CREATE TABLE IF NOT EXISTS stop_words (id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT UNIQUE)")
        c.execute("CREATE TABLE IF NOT EXISTS blacklist_domains (id INTEGER PRIMARY KEY AUTOINCREMENT, domain TEXT UNIQUE)")
        c.execute("CREATE TABLE IF NOT EXISTS dox_markers (id INTEGER PRIMARY KEY AUTOINCREMENT, marker TEXT UNIQUE)")
        c.execute("CREATE TABLE IF NOT EXISTS daily_stats (date_str TEXT, metric TEXT, cnt INTEGER DEFAULT 0, PRIMARY KEY (date_str, metric))")
        c.execute("CREATE TABLE IF NOT EXISTS log_routes (category TEXT PRIMARY KEY, chat_id INTEGER, thread_id INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY, label TEXT, added_at REAL)")
        c.execute("""
            CREATE TABLE IF NOT EXISTS quarantine_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conn_id TEXT,
                chat_id INTEGER,
                user_id INTEGER,
                username TEXT,
                msg_type TEXT,
                file_id TEXT,
                text_content TEXT,
                created_at REAL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS deleted_feed (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id INTEGER,
                sender_name TEXT,
                chat_name TEXT,
                preview_text TEXT,
                deleted_at REAL
            )
        """)

        c.execute("""
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id INTEGER PRIMARY KEY,
                title TEXT DEFAULT '',
                sec_enabled INTEGER DEFAULT 1,
                antiflood INTEGER DEFAULT 1,
                antiraid INTEGER DEFAULT 1,
                no_channels INTEGER DEFAULT 1,
                no_fwd INTEGER DEFAULT 0,
                del_service INTEGER DEFAULT 1,
                anticaps INTEGER DEFAULT 1,
                antidup INTEGER DEFAULT 1,
                log_edits INTEGER DEFAULT 0,
                log_deletes INTEGER DEFAULT 0,
                welcome_enabled INTEGER DEFAULT 0,
                welcome_captcha INTEGER DEFAULT 0,
                raid_mode INTEGER DEFAULT 0,
                night_enabled INTEGER DEFAULT 0,
                night_start INTEGER DEFAULT 0,
                night_end INTEGER DEFAULT 8,
                night_applied INTEGER DEFAULT 0,
                warn_limit INTEGER DEFAULT 3,
                rules_text TEXT DEFAULT '',
                welcome_text TEXT DEFAULT ''
            )
        """)
        c.execute("CREATE TABLE IF NOT EXISTS group_warns (chat_id INTEGER, user_id INTEGER, count INTEGER DEFAULT 0, PRIMARY KEY (chat_id, user_id))")
        c.execute("CREATE TABLE IF NOT EXISTS group_shadow (chat_id INTEGER, user_id INTEGER, PRIMARY KEY (chat_id, user_id))")
        c.execute("CREATE TABLE IF NOT EXISTS group_karma (chat_id INTEGER, user_id INTEGER, full_name TEXT, score INTEGER DEFAULT 0, PRIMARY KEY (chat_id, user_id))")
        c.execute("""
            CREATE TABLE IF NOT EXISTS group_triggers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER,
                keyword TEXT,
                reply_text TEXT,
                ttl_sec INTEGER DEFAULT 45,
                UNIQUE(chat_id, keyword)
            )
        """)

        defaults = {
            "mode": "auto",
            "last_owner_activity": str(time.time()),
            "offline_timeout": str(config.DEFAULT_OFFLINE_TIMEOUT),
            "min_msg1_time": str(config.DEFAULT_MIN_MSG1_TIME),
            "msg2_display_time": str(config.DEFAULT_MSG2_DISPLAY_TIME),
            "cooldown_seconds": str(config.DEFAULT_COOLDOWN_SECONDS),
            "retention_days": "30",
            "group_retention_days": "10",
            "lockdown_mode": "0",
            "mod_anti_del": "1",
            "mod_edit_log": "1",
            "mod_first_contact": "1",
            "mod_first_greeting": "0",
            "mod_flood": "1",
            "mod_auto_del_threat": "1",
            "mod_enc_zip": "1",
            "mod_quarantine": "0",
            "mod_triggers": "1",
            "mod_triggers_always": "0",
            "mod_auto_backup": "1",
            "mod_media_guard": "1",
            "mod_block_new_voice": "0",
            "mod_crypto_guard": "1",
            "mod_vip_bypass": "1",
            "mod_auto_read_spam": "1",
            "mod_daily_digest": "1",
            "mod_ram_guard": "1",
            "last_digest_date": "",
            "night_enabled": "0",
            "night_start": "23",
            "night_end": "8",
            "night_applied": "0",
            "weekend_enabled": "0",
            "weekend_applied": "0",
            "preset": "std",
            "first_greeting_text": "Здравствуйте, {name}! Ваш диалог принят системой XHronos команды Xi-18 (Zeta group).",
            "msg1_text": (
                "Ваше сообщение принято ботом команды Xi-18, Zeta group - XHronos v4.2. "
                "Для безопасности мы осмотрим ваше сообщение на предмет вредоносного контента."
            ),
            "msg2_text": "Проверка проведена, спасибо за ожидание. Пользователь ответит в ближайшее время.",
        }
        for k, v in defaults.items():
            c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        c.execute(
            "INSERT OR IGNORE INTO macros (trigger, content, media_type) VALUES ('xi', ?, 'text')",
            ("Команда Xi-18, Zeta group на связи. {name}, опишите ваш вопрос одним сообщением.",),
        )


def create_db_backup_bytes() -> bytes:
    tmp_path = config.DB_PATH + ".backup.tmp"
    src = sqlite3.connect(config.DB_PATH)
    dst = sqlite3.connect(tmp_path)
    src.backup(dst)
    dst.close()
    src.close()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(tmp_path, arcname=os.path.basename(config.DB_PATH))
    if os.path.exists(tmp_path):
        os.remove(tmp_path)
    return buf.getvalue()


def prune_old_messages(days: int = 30, group_days: int = 10) -> int:
    deleted = 0
    now = time.time()
    with get_db() as conn:
        if days > 0:
            cur = conn.execute("DELETE FROM messages WHERE chat_id >= 0 AND created_at < ?", (now - days * 86400,))
            deleted += cur.rowcount
            conn.execute("DELETE FROM message_edits WHERE chat_id >= 0 AND edited_at < ?", (now - days * 86400,))
        if group_days > 0:
            cur2 = conn.execute("DELETE FROM messages WHERE chat_id < 0 AND created_at < ?", (now - group_days * 86400,))
            deleted += cur2.rowcount
            conn.execute("DELETE FROM message_edits WHERE chat_id < 0 AND edited_at < ?", (now - group_days * 86400,))
        conn.execute("DELETE FROM deleted_feed WHERE deleted_at < ?", (now - 7 * 86400,))
    conn2 = sqlite3.connect(config.DB_PATH)
    conn2.execute("VACUUM")
    conn2.close()
    return deleted


def get_db_size_mb() -> float:
    return round(os.path.getsize(config.DB_PATH) / (1024 * 1024), 2) if os.path.exists(config.DB_PATH) else 0.0


def get_runtime_counts() -> tuple[int, int, int, int]:
    with get_db() as conn:
        r_cnt = conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0]
        s_cnt = conn.execute("SELECT COUNT(*) FROM scheduled_messages").fetchone()[0]
        t_cnt = conn.execute("SELECT COUNT(*) FROM tasks WHERE is_done = 0").fetchone()[0]
        k_cnt = conn.execute("SELECT COUNT(*) FROM known_users").fetchone()[0]
        return r_cnt, s_cnt, t_cnt, k_cnt


def get_setting(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default


def set_setting(key: str, value: str):
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))


def get_bool_setting(key: str, default: bool = True) -> bool:
    return get_setting(key, "1" if default else "0") == "1"


def toggle_bool_setting(key: str) -> bool:
    new_val = not get_bool_setting(key)
    set_setting(key, "1" if new_val else "0")
    return new_val


def inc_stat(metric: str, amount: int = 1):
    today = datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        conn.execute(
            """INSERT INTO daily_stats (date_str, metric, cnt) VALUES (?, ?, ?)
               ON CONFLICT(date_str, metric) DO UPDATE SET cnt = cnt + excluded.cnt""",
            (today, metric, amount),
        )


def get_today_stats() -> dict[str, int]:
    today = datetime.now().strftime("%Y-%m-%d")
    res = {"checked": 0, "threats": 0, "deleted": 0, "new_users": 0}
    with get_db() as conn:
        for m, c in conn.execute("SELECT metric, cnt FROM daily_stats WHERE date_str = ?", (today,)).fetchall():
            res[m] = c
    return res


def get_7day_stats() -> list[tuple[str, int, int, int]]:
    out = []
    with get_db() as conn:
        for i in range(6, -1, -1):
            d_obj = datetime.now() - timedelta(days=i)
            d_str = d_obj.strftime("%Y-%m-%d")
            d_lbl = d_obj.strftime("%d.%m")
            vals = {"checked": 0, "threats": 0, "deleted": 0}
            for m, c in conn.execute("SELECT metric, cnt FROM daily_stats WHERE date_str = ?", (d_str,)).fetchall():
                if m in vals:
                    vals[m] = c
            out.append((d_lbl, vals["checked"], vals["threats"], vals["deleted"]))
    return out


def is_trusted(user_id: int) -> bool:
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM trusted_users WHERE user_id = ?", (user_id,)).fetchone() is not None


def set_trusted(user_id: int, username: str, status: bool):
    with get_db() as conn:
        if status:
            conn.execute("INSERT OR REPLACE INTO trusted_users (user_id, username, added_at) VALUES (?, ?, ?)", (user_id, username, time.time()))
        else:
            conn.execute("DELETE FROM trusted_users WHERE user_id = ?", (user_id,))


def is_muted(user_id: int) -> bool:
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM muted_users WHERE user_id = ?", (user_id,)).fetchone() is not None


def set_muted(user_id: int, status: bool):
    with get_db() as conn:
        if status:
            conn.execute("INSERT OR REPLACE INTO muted_users (user_id, added_at) VALUES (?, ?)", (user_id, time.time()))
        else:
            conn.execute("DELETE FROM muted_users WHERE user_id = ?", (user_id,))


def is_admin(user_id: int) -> bool:
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)).fetchone() is not None


def add_admin(user_id: int, label: str):
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO admins (user_id, label, added_at) VALUES (?, ?, ?)", (user_id, label, time.time()))


def remove_admin(user_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))


def list_admins() -> list[tuple[int, str]]:
    with get_db() as conn:
        return conn.execute("SELECT user_id, label FROM admins ORDER BY added_at DESC").fetchall()


def set_log_route(category: str, chat_id: int, thread_id: int):
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO log_routes (category, chat_id, thread_id) VALUES (?, ?, ?)", (category, chat_id, thread_id))


def get_log_route(category: str) -> Optional[tuple[int, int]]:
    with get_db() as conn:
        return conn.execute("SELECT chat_id, thread_id FROM log_routes WHERE category = ?", (category,)).fetchone()


def clear_log_routes():
    with get_db() as conn:
        conn.execute("DELETE FROM log_routes")


def list_log_routes() -> list[tuple[str, int, int]]:
    with get_db() as conn:
        return conn.execute("SELECT category, chat_id, thread_id FROM log_routes").fetchall()


def save_message(msg: Message):
    msg_type, file_id = "text", None
    content = msg.text or msg.caption or ""
    if msg.photo:
        msg_type, file_id = "photo", msg.photo[-1].file_id
    elif msg.video:
        msg_type, file_id = "video", msg.video.file_id
    elif msg.voice:
        msg_type, file_id = "voice", msg.voice.file_id
    elif msg.video_note:
        msg_type, file_id = "video_note", msg.video_note.file_id
    elif msg.document:
        msg_type, file_id = "document", msg.document.file_id
        content = f"[Файл: {msg.document.file_name}] {content}".strip()
    elif msg.audio:
        msg_type, file_id = "audio", msg.audio.file_id
        content = f"[Аудио: {msg.audio.title or msg.audio.file_name or 'track'}] {content}".strip()
    elif msg.sticker:
        msg_type, file_id = "sticker", msg.sticker.file_id
        content = f"[Стикер {msg.sticker.set_name or ''}]".strip()
    elif msg.animation:
        msg_type, file_id = "animation", msg.animation.file_id
        content = f"[GIF] {content}".strip()
    elif msg.location:
        msg_type = "location"
        content = f"Геолокация: {msg.location.latitude:.5f}, {msg.location.longitude:.5f}"

    reply_preview = ""
    if msg.reply_to_message:
        r = msg.reply_to_message
        r_txt = r.text or r.caption or ("[Документ]" if r.document else "[Медиа]")
        reply_preview = r_txt[:100]

    sender_name = msg.from_user.full_name if msg.from_user else "Unknown"
    sender_id = msg.from_user.id if msg.from_user else 0
    with get_db() as conn:
        conn.execute(
            """INSERT INTO messages
               (business_connection_id, chat_id, message_id, sender_id, sender_name, text, msg_type, file_id, reply_preview, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (msg.business_connection_id, msg.chat.id, msg.message_id, sender_id, sender_name, content, msg_type, file_id, reply_preview, time.time()),
        )


def get_chat_recent_messages(chat_id: int, limit: int = 10) -> list[tuple[str, str, str, float, int]]:
    with get_db() as conn:
        return conn.execute(
            "SELECT sender_name, text, msg_type, created_at, sender_id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        ).fetchall()


def record_edit_chain(chat_id: int, message_id: int, old_text: str, new_text: str) -> list[str]:
    now = time.time()
    with get_db() as conn:
        existing = conn.execute(
            "SELECT version_text FROM message_edits WHERE chat_id = ? AND message_id = ? ORDER BY id ASC",
            (chat_id, message_id),
        ).fetchall()
        if not existing:
            conn.execute("INSERT INTO message_edits (chat_id, message_id, version_text, edited_at) VALUES (?, ?, ?, ?)", (chat_id, message_id, old_text, now))
        conn.execute("INSERT INTO message_edits (chat_id, message_id, version_text, edited_at) VALUES (?, ?, ?, ?)", (chat_id, message_id, new_text, now))
        conn.execute("UPDATE messages SET text = ? WHERE chat_id = ? AND message_id = ?", (new_text, chat_id, message_id))
        return [r[0] for r in conn.execute("SELECT version_text FROM message_edits WHERE chat_id = ? AND message_id = ? ORDER BY id ASC", (chat_id, message_id)).fetchall()]


def log_threat(user_id: int, username: str, threat_type: str, details: str):
    with get_db() as conn:
        conn.execute("INSERT INTO threat_logs (user_id, username, threat_type, details, created_at) VALUES (?, ?, ?, ?, ?)", (user_id, username, threat_type, details, time.time()))


def log_deleted_preview(sender_id: int, sender_name: str, chat_name: str, preview_text: str):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO deleted_feed (sender_id, sender_name, chat_name, preview_text, deleted_at) VALUES (?, ?, ?, ?, ?)",
            (sender_id, sender_name, chat_name, preview_text[:200], time.time()),
        )


def get_deleted_last_24h() -> list[tuple[str, str, str, float]]:
    cutoff = time.time() - 86400
    with get_db() as conn:
        return conn.execute(
            "SELECT sender_name, chat_name, preview_text, deleted_at FROM deleted_feed WHERE deleted_at >= ? ORDER BY id DESC",
            (cutoff,),
        ).fetchall()


def adjust_reputation(user_id: int, delta: int):
    with get_db() as conn:
        row = conn.execute("SELECT COALESCE(rep_score, 50) FROM known_users WHERE user_id = ?", (user_id,)).fetchone()
        if row:
            new_score = max(0, min(100, row[0] + delta))
            conn.execute("UPDATE known_users SET rep_score = ? WHERE user_id = ?", (new_score, user_id))


def increment_user_stat(user_id: int, col: str, amount: int = 1):
    if col not in ("msg_count", "edit_count", "del_count"):
        return
    with get_db() as conn:
        conn.execute(f"UPDATE known_users SET {col} = COALESCE({col}, 0) + ? WHERE user_id = ?", (amount, user_id))


def get_top_deleters(limit: int = 5) -> list[tuple[int, str, str, int]]:
    with get_db() as conn:
        return conn.execute(
            "SELECT user_id, username, full_name, COALESCE(del_count, 0) as dc FROM known_users WHERE dc > 0 ORDER BY dc DESC LIMIT ?",
            (limit,),
        ).fetchall()


def check_and_update_user_meta(user_id: int, username: str, full_name: str) -> tuple[bool, Optional[str], float]:
    now = time.time()
    with get_db() as conn:
        row = conn.execute("SELECT username, full_name, last_seen FROM known_users WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO known_users (user_id, username, full_name, first_seen, last_seen, rep_score, msg_count, edit_count, del_count) VALUES (?, ?, ?, ?, ?, 50, 1, 0, 0)",
                (user_id, username, full_name, now, now),
            )
            conn.execute("INSERT INTO user_name_history (user_id, username, full_name, changed_at) VALUES (?, ?, ?, ?)", (user_id, username, full_name, now))
            return True, None, 0.0

        old_username, old_fullname, last_seen = row
        silence_sec = now - (last_seen or now)
        changes = []
        if old_username != username:
            changes.append(f"- Username: <code>@{old_username or 'нет'}</code> -> <code>@{username or 'нет'}</code>")
        if old_fullname != full_name:
            changes.append(f"- Имя: <b>{old_fullname}</b> -> <b>{full_name}</b>")

        conn.execute(
            "UPDATE known_users SET username = ?, full_name = ?, last_seen = ?, msg_count = COALESCE(msg_count, 0) + 1 WHERE user_id = ?",
            (username, full_name, now, user_id),
        )
        if changes:
            conn.execute("INSERT INTO user_name_history (user_id, username, full_name, changed_at) VALUES (?, ?, ?, ?)", (user_id, username, full_name, now))
            return False, "\n".join(changes), silence_sec
        return False, None, silence_sec


def get_user_dossier(user_id: int) -> dict[str, Any]:
    with get_db() as conn:
        ku = conn.execute(
            "SELECT username, full_name, first_seen, last_seen, COALESCE(rep_score,50), COALESCE(msg_count,0), COALESCE(edit_count,0), COALESCE(del_count,0) FROM known_users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        m_db_cnt = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?", (user_id,)).fetchone()[0]
        t_cnt = conn.execute("SELECT COUNT(*) FROM threat_logs WHERE user_id = ?", (user_id,)).fetchone()[0]
        tags = [r[0] for r in conn.execute("SELECT tag FROM user_tags WHERE user_id = ? ORDER BY tag ASC", (user_id,)).fetchall()]
        notes = conn.execute("SELECT note_text, created_at FROM user_notes WHERE user_id = ? ORDER BY id DESC LIMIT 10", (user_id,)).fetchall()
        hist = conn.execute("SELECT username, full_name, changed_at FROM user_name_history WHERE user_id = ? ORDER BY id DESC LIMIT 8", (user_id,)).fetchall()
        trusted = conn.execute("SELECT 1 FROM trusted_users WHERE user_id = ?", (user_id,)).fetchone() is not None
        muted = conn.execute("SELECT 1 FROM muted_users WHERE user_id = ?", (user_id,)).fetchone() is not None

    return {
        "user_id": user_id,
        "username": ku[0] if ku else "",
        "full_name": ku[1] if ku else str(user_id),
        "first_seen": ku[2] if ku else 0,
        "last_seen": ku[3] if ku else 0,
        "rep_score": ku[4] if ku else 50,
        "msg_count": max(ku[5] if ku else 0, m_db_cnt),
        "edit_count": ku[6] if ku else 0,
        "del_count": ku[7] if ku else 0,
        "threats": t_cnt,
        "tags": tags,
        "notes": notes,
        "name_history": hist,
        "trusted": trusted,
        "muted": muted,
    }


def list_contacts(tag_filter: Optional[str] = None) -> list[tuple[int, str, str, int, float]]:
    with get_db() as conn:
        if tag_filter:
            return conn.execute(
                """SELECT k.user_id, k.username, k.full_name, COALESCE(k.rep_score,50), k.last_seen
                   FROM known_users k JOIN user_tags t ON k.user_id = t.user_id
                   WHERE t.tag = ? ORDER BY k.last_seen DESC""",
                (tag_filter.lower(),),
            ).fetchall()
        return conn.execute(
            "SELECT user_id, username, full_name, COALESCE(rep_score,50), last_seen FROM known_users ORDER BY last_seen DESC"
        ).fetchall()


def search_contacts(query: str) -> list[tuple[int, str, str, int, float]]:
    q = f"%{query.strip().lstrip('@')}%"
    with get_db() as conn:
        return conn.execute(
            """SELECT DISTINCT k.user_id, k.username, k.full_name, COALESCE(k.rep_score,50), k.last_seen
               FROM known_users k
               LEFT JOIN user_notes n ON k.user_id = n.user_id
               WHERE k.full_name LIKE ? OR k.username LIKE ? OR CAST(k.user_id AS TEXT) LIKE ? OR n.note_text LIKE ?
               ORDER BY k.last_seen DESC LIMIT 30""",
            (q, q, q, q),
        ).fetchall()


def has_user_tag(user_id: int, tag: str) -> bool:
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM user_tags WHERE user_id = ? AND tag = ?", (user_id, tag.lower().strip().lstrip("#"))).fetchone() is not None


def add_user_tag(user_id: int, tag: str):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO user_tags (user_id, tag) VALUES (?, ?)", (user_id, tag.lower().strip().lstrip("#")))


def remove_user_tag(user_id: int, tag: str):
    with get_db() as conn:
        conn.execute("DELETE FROM user_tags WHERE user_id = ? AND tag = ?", (user_id, tag.lower().strip().lstrip("#")))


def list_all_tags() -> list[tuple[str, int]]:
    with get_db() as conn:
        return conn.execute("SELECT tag, COUNT(*) FROM user_tags GROUP BY tag ORDER BY COUNT(*) DESC").fetchall()


def add_note(user_id: int, text: str):
    with get_db() as conn:
        conn.execute("INSERT INTO user_notes (user_id, note_text, created_at) VALUES (?, ?, ?)", (user_id, text, time.time()))


def get_notes(user_id: int) -> list[tuple[str, float]]:
    with get_db() as conn:
        return conn.execute("SELECT note_text, created_at FROM user_notes WHERE user_id = ? ORDER BY id DESC LIMIT 10", (user_id,)).fetchall()


def get_user_notes_with_id(user_id: int) -> list[tuple[int, str, float]]:
    with get_db() as conn:
        return conn.execute("SELECT id, note_text, created_at FROM user_notes WHERE user_id = ? ORDER BY id DESC LIMIT 15", (user_id,)).fetchall()


def delete_note_by_id(note_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM user_notes WHERE id = ?", (note_id,))


def clear_notes(user_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM user_notes WHERE user_id = ?", (user_id,))


def add_reminder(chat_id: int, target_name: str, text: str, remind_at: float):
    with get_db() as conn:
        conn.execute("INSERT INTO reminders (chat_id, target_name, remind_text, remind_at) VALUES (?, ?, ?, ?)", (chat_id, target_name, text, remind_at))


def pop_due_reminders() -> list[tuple[int, int, str, str]]:
    now = time.time()
    with get_db() as conn:
        rows = conn.execute("SELECT id, chat_id, target_name, remind_text FROM reminders WHERE remind_at <= ?", (now,)).fetchall()
        if rows:
            conn.executemany("DELETE FROM reminders WHERE id = ?", [(r[0],) for r in rows])
        return rows


def add_scheduled_message(conn_id: str, chat_id: int, text_content: str, send_at: float):
    with get_db() as conn:
        conn.execute("INSERT INTO scheduled_messages (conn_id, chat_id, text_content, send_at) VALUES (?, ?, ?, ?)", (conn_id, chat_id, text_content, send_at))


def pop_due_scheduled() -> list[tuple[int, str, int, str]]:
    now = time.time()
    with get_db() as conn:
        rows = conn.execute("SELECT id, conn_id, chat_id, text_content FROM scheduled_messages WHERE send_at <= ?", (now,)).fetchall()
        if rows:
            conn.executemany("DELETE FROM scheduled_messages WHERE id = ?", [(r[0],) for r in rows])
        return rows


def add_task(chat_id: int, peer_name: str, task_text: str):
    with get_db() as conn:
        conn.execute("INSERT INTO tasks (chat_id, peer_name, task_text, is_done, created_at) VALUES (?, ?, ?, 0, ?)", (chat_id, peer_name, task_text, time.time()))


def list_tasks() -> list[tuple[int, int, str, str, int]]:
    with get_db() as conn:
        return conn.execute("SELECT id, chat_id, peer_name, task_text, is_done FROM tasks ORDER BY is_done ASC, id DESC").fetchall()


def get_open_tasks(limit: int = 5) -> list[tuple[int, str, str]]:
    with get_db() as conn:
        return conn.execute("SELECT id, peer_name, task_text FROM tasks WHERE is_done = 0 ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def toggle_task(task_id: int):
    with get_db() as conn:
        conn.execute("UPDATE tasks SET is_done = 1 - is_done WHERE id = ?", (task_id,))


def delete_task(task_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))


def clear_done_tasks():
    with get_db() as conn:
        conn.execute("DELETE FROM tasks WHERE is_done = 1")


def get_stop_words() -> list[tuple[int, str]]:
    with get_db() as conn:
        return conn.execute("SELECT id, word FROM stop_words ORDER BY id DESC").fetchall()


def add_stop_word(word: str):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO stop_words (word) VALUES (?)", (word.lower().strip(),))


def delete_stop_word(row_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM stop_words WHERE id = ?", (row_id,))


def get_blacklist_domains() -> list[tuple[int, str]]:
    with get_db() as conn:
        return conn.execute("SELECT id, domain FROM blacklist_domains ORDER BY id DESC").fetchall()


def add_blacklist_domain(domain: str):
    clean = domain.lower().strip().replace("https://", "").replace("http://", "").split("/")[0]
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO blacklist_domains (domain) VALUES (?)", (clean,))


def delete_blacklist_domain(row_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM blacklist_domains WHERE id = ?", (row_id,))


def get_dox_markers() -> list[tuple[int, str]]:
    with get_db() as conn:
        return conn.execute("SELECT id, marker FROM dox_markers ORDER BY id DESC").fetchall()


def add_dox_marker(marker: str):
    clean = marker.strip().lower()
    if clean:
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO dox_markers (marker) VALUES (?)", (clean,))


def delete_dox_marker(row_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM dox_markers WHERE id = ?", (row_id,))


def get_macro(trigger: str) -> Optional[tuple[str, str, Optional[str]]]:
    with get_db() as conn:
        return conn.execute("SELECT content, COALESCE(media_type, 'text'), file_id FROM macros WHERE trigger = ?", (trigger.lower(),)).fetchone()


def set_macro(trigger: str, content: str, media_type: str = "text", file_id: Optional[str] = None):
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO macros (trigger, content, media_type, file_id) VALUES (?, ?, ?, ?)", (trigger.lower(), content, media_type, file_id))


def delete_macro_by_rowid(rowid: int):
    with get_db() as conn:
        conn.execute("DELETE FROM macros WHERE rowid = ?", (rowid,))


def list_macros_with_id() -> list[tuple[int, str, str, str]]:
    with get_db() as conn:
        return conn.execute("SELECT rowid, trigger, content, COALESCE(media_type, 'text') FROM macros ORDER BY trigger ASC").fetchall()


def add_auto_trigger(keyword: str, reply_text: str, macro_trigger: str = ""):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO auto_triggers (keyword, reply_text, macro_trigger) VALUES (?, ?, ?)",
            (keyword.lower().strip(), reply_text, macro_trigger.lower().strip().lstrip(".")),
        )


def delete_auto_trigger(row_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM auto_triggers WHERE id = ?", (row_id,))


def list_auto_triggers() -> list[tuple[int, str, str, str]]:
    with get_db() as conn:
        return conn.execute("SELECT id, keyword, reply_text, COALESCE(macro_trigger, '') FROM auto_triggers ORDER BY id DESC").fetchall()


def save_quarantine_item(conn_id: str, chat_id: int, user_id: int, username: str, msg: Message) -> int:
    mtype, fid = "text", None
    content = msg.text or msg.caption or ""
    if msg.document:
        mtype, fid = "document", msg.document.file_id
    elif msg.photo:
        mtype, fid = "photo", msg.photo[-1].file_id
    elif msg.video:
        mtype, fid = "video", msg.video.file_id
    with get_db() as conn:
        cur = conn.execute(
            """INSERT INTO quarantine_items (conn_id, chat_id, user_id, username, msg_type, file_id, text_content, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (conn_id, chat_id, user_id, username, mtype, fid, content, time.time()),
        )
        return cur.lastrowid


def pop_quarantine_item(qid: int) -> Optional[tuple[str, int, int, str, str, Optional[str], str]]:
    with get_db() as conn:
        row = conn.execute("SELECT conn_id, chat_id, user_id, username, msg_type, file_id, text_content FROM quarantine_items WHERE id = ?", (qid,)).fetchone()
        if row:
            conn.execute("DELETE FROM quarantine_items WHERE id = ?", (qid,))
        return row


# ================= ГРУППЫ =================
GROUP_TOGGLE_COLS = {
    "sec_enabled", "antiflood", "antiraid", "no_channels", "no_fwd", "del_service",
    "anticaps", "antidup", "log_edits", "log_deletes", "welcome_enabled",
    "welcome_captcha", "raid_mode", "night_enabled", "night_applied",
}


def ensure_group(chat_id: int, title: str):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO group_settings (chat_id, title) VALUES (?, ?)", (chat_id, title))
        if title:
            conn.execute("UPDATE group_settings SET title = ? WHERE chat_id = ?", (title, chat_id))


def get_group_settings(chat_id: int) -> dict[str, Any]:
    with get_db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM group_settings WHERE chat_id = ?", (chat_id,)).fetchone()
        if not row:
            conn.execute("INSERT OR IGNORE INTO group_settings (chat_id, title) VALUES (?, ?)", (chat_id, str(chat_id)))
            row = conn.execute("SELECT * FROM group_settings WHERE chat_id = ?", (chat_id,)).fetchone()
        return dict(row)


def list_groups() -> list[tuple[int, str, int, int]]:
    with get_db() as conn:
        return conn.execute("SELECT chat_id, title, sec_enabled, raid_mode FROM group_settings ORDER BY title ASC").fetchall()


def toggle_group_setting(chat_id: int, col: str) -> bool:
    if col not in GROUP_TOGGLE_COLS:
        return False
    ensure_group(chat_id, "")
    with get_db() as conn:
        row = conn.execute(f"SELECT {col} FROM group_settings WHERE chat_id = ?", (chat_id,)).fetchone()
        new_val = 0 if (row and row[0]) else 1
        conn.execute(f"UPDATE group_settings SET {col} = ? WHERE chat_id = ?", (new_val, chat_id))
        return bool(new_val)


def set_group_field(chat_id: int, col: str, val: Any):
    allowed = GROUP_TOGGLE_COLS | {"night_start", "night_end", "warn_limit", "rules_text", "welcome_text"}
    if col not in allowed:
        return
    ensure_group(chat_id, "")
    with get_db() as conn:
        conn.execute(f"UPDATE group_settings SET {col} = ? WHERE chat_id = ?", (val, chat_id))


def delete_group(chat_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM group_settings WHERE chat_id = ?", (chat_id,))


def add_group_warn(chat_id: int, user_id: int) -> int:
    with get_db() as conn:
        conn.execute(
            """INSERT INTO group_warns (chat_id, user_id, count) VALUES (?, ?, 1)
               ON CONFLICT(chat_id, user_id) DO UPDATE SET count = count + 1""",
            (chat_id, user_id),
        )
        return conn.execute("SELECT count FROM group_warns WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)).fetchone()[0]


def reset_group_warn(chat_id: int, user_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM group_warns WHERE chat_id = ? AND user_id = ?", (chat_id, user_id))


def reset_all_group_warns(chat_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM group_warns WHERE chat_id = ?", (chat_id,))


def is_group_shadow(chat_id: int, user_id: int) -> bool:
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM group_shadow WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)).fetchone() is not None


def set_group_shadow(chat_id: int, user_id: int, status: bool):
    with get_db() as conn:
        if status:
            conn.execute("INSERT OR IGNORE INTO group_shadow (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        else:
            conn.execute("DELETE FROM group_shadow WHERE chat_id = ? AND user_id = ?", (chat_id, user_id))


def add_group_karma(chat_id: int, user_id: int, full_name: str, delta: int = 1) -> int:
    with get_db() as conn:
        conn.execute(
            """INSERT INTO group_karma (chat_id, user_id, full_name, score) VALUES (?, ?, ?, ?)
               ON CONFLICT(chat_id, user_id) DO UPDATE SET score = score + excluded.score, full_name = excluded.full_name""",
            (chat_id, user_id, full_name, delta),
        )
        return conn.execute("SELECT score FROM group_karma WHERE chat_id = ? AND user_id = ?", (chat_id, user_id)).fetchone()[0]


def get_group_top_karma(chat_id: int, limit: int = 10) -> list[tuple[str, int]]:
    with get_db() as conn:
        return conn.execute("SELECT full_name, score FROM group_karma WHERE chat_id = ? ORDER BY score DESC LIMIT ?", (chat_id, limit)).fetchall()


def add_group_trigger(chat_id: int, keyword: str, reply_text: str, ttl_sec: int = 45):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO group_triggers (chat_id, keyword, reply_text, ttl_sec) VALUES (?, ?, ?, ?)",
            (chat_id, keyword.lower().strip(), reply_text, ttl_sec),
        )


def delete_group_trigger(row_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM group_triggers WHERE id = ?", (row_id,))


def list_group_triggers(chat_id: int) -> list[tuple[int, str, str, int]]:
    with get_db() as conn:
        return conn.execute("SELECT id, keyword, reply_text, ttl_sec FROM group_triggers WHERE chat_id = ? ORDER BY id DESC", (chat_id,)).fetchall()


def export_rules_json() -> bytes:
    with get_db() as conn:
        data = {
            "version": config.VERSION,
            "stop_words": [r[0] for r in conn.execute("SELECT word FROM stop_words").fetchall()],
            "blacklist_domains": [r[0] for r in conn.execute("SELECT domain FROM blacklist_domains").fetchall()],
            "dox_markers": [r[0] for r in conn.execute("SELECT marker FROM dox_markers").fetchall()],
            "auto_triggers": [
                {"keyword": r[0], "reply_text": r[1], "macro_trigger": r[2]}
                for r in conn.execute("SELECT keyword, reply_text, COALESCE(macro_trigger,'') FROM auto_triggers").fetchall()
            ],
            "macros": [
                {"trigger": r[0], "content": r[1]}
                for r in conn.execute("SELECT trigger, content FROM macros WHERE COALESCE(media_type,'text') = 'text'").fetchall()
            ],
            "settings": {
                k: v for k, v in conn.execute("SELECT key, value FROM settings").fetchall()
                if k not in ("last_owner_activity", "night_applied", "weekend_applied", "last_digest_date")
            },
        }
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def import_rules_json(raw_bytes: bytes) -> str:
    data = json.loads(raw_bytes.decode("utf-8"))
    cnt = 0
    for w in data.get("stop_words", []):
        add_stop_word(w)
        cnt += 1
    for d in data.get("blacklist_domains", []):
        add_blacklist_domain(d)
        cnt += 1
    for m in data.get("dox_markers", []):
        add_dox_marker(m)
        cnt += 1
    for tr in data.get("auto_triggers", []):
        add_auto_trigger(tr["keyword"], tr.get("reply_text", ""), tr.get("macro_trigger", ""))
        cnt += 1
    for mc in data.get("macros", []):
        set_macro(mc["trigger"], mc["content"], "text", None)
        cnt += 1
    for k, v in data.get("settings", {}).items():
        set_setting(k, str(v))
    return f"Импортировано правил/настроек: {cnt} + параметры"