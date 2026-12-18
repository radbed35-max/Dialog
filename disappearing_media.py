import asyncio
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import aiosqlite
from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message,
    BusinessConnection,
    BusinessMessagesDeleted,
    Chat,
    CallbackQuery,
    LabeledPrice,
    PreCheckoutQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    FSInputFile,
)

# ====================== НАСТРОЙКИ ======================


def _load_token() -> str:
    token = (os.getenv("BOT_TOKEN") or "").strip()

    if not token:
        token_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "token.txt")
        if os.path.exists(token_file):
            try:
                with open(token_file, "r", encoding="utf-8") as f:
                    token = f.read().strip()
            except Exception:
                token = ""

    if not token and sys.stdin and sys.stdin.isatty():
        try:
            token = input("Вставь BOT_TOKEN и нажми Enter: ").strip()
        except Exception:
            token = ""

    token = token.strip().strip('"').strip("'")
    token = "".join(token.split())

    if not token or token == "TOKENTUT":
        raise SystemExit(
            "Не задан токен бота.\n"
            "  1) переменная окружения BOT_TOKEN\n"
            "  2) файл token.txt рядом со скриптом\n"
            "  3) ввод в консоли при запуске"
        )
    return token


BOT_TOKEN = _load_token()

ADMIN_ID = 6620385107
SUPPORT_USERNAME = "DialogFantBot_Support"

PRICES = {
    "1":  {"months": 1,  "stars": 50,  "title": "1 месяц"},
    "3":  {"months": 3,  "stars": 135, "title": "3 месяца"},
    "6":  {"months": 6,  "stars": 250, "title": "6 месяцев"},
    "12": {"months": 12, "stars": 420, "title": "12 месяцев"},
}

TRIAL_DURATION = timedelta(days=1)
ARCHIVE_TTL = timedelta(hours=24)
SAVED_PHOTOS_DIR = "saved_photos_v2"
REFERRAL_BONUS = timedelta(days=3)

IMAGE_PATHS = {
    "connect":      ["podkl.png", "podkl.png.png"],
    "invite":       ["priglos.png", "priglos.png.png", "priglos,png.png"],
    "privacy":      ["zashita.png", "zashita.png.png"],
    "support":      ["svyz.png", "svyz.png.png"],
    "subscription": ["subs.png", "subs.png.png"],
    "bot_on":       ["bot.png", "bot.png.png"],
    "bot_off":      ["otkl.png", "otkl.png.png"],
}

EXTRA_PATHS = [
    r"C:\Users\leonc\OneDrive\Рабочий стол\DialogFantBot",
]
# =======================================================

DB_PATH = "fantbot_v2.db"
MSK = ZoneInfo("Europe/Moscow")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger(__name__)

router = Router()
_bot_username: Optional[str] = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def msk_now() -> datetime:
    return datetime.now(MSK)


def format_msk(dt: datetime | None = None) -> str:
    if dt is None:
        dt = msk_now()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(MSK).strftime("%d.%m.%Y %H:%M")


async def get_bot_username(bot: Bot) -> str:
    global _bot_username
    if _bot_username is None:
        me = await bot.get_me()
        _bot_username = me.username
    return _bot_username


async def send_photo_or_text(target, bot: Bot, key: str, caption: str, reply_markup=None, parse_mode: str = "HTML"):
    possible = []

    for name in IMAGE_PATHS.get(key, []):
        possible.append(name)
        possible.append(os.path.join(os.path.dirname(__file__), name))
        for base in EXTRA_PATHS:
            possible.append(os.path.join(base, name))

    for path in possible:
        if os.path.exists(path):
            try:
                if hasattr(target, "answer_photo"):
                    await target.answer_photo(
                        photo=FSInputFile(path),
                        caption=caption,
                        reply_markup=reply_markup,
                        parse_mode=parse_mode,
                    )
                else:
                    await bot.send_photo(
                        chat_id=target,
                        photo=FSInputFile(path),
                        caption=caption,
                        reply_markup=reply_markup,
                        parse_mode=parse_mode,
                    )
                logger.info(f"Фото [{key}] отправлено: {path}")
                return
            except Exception as e:
                logger.error(f"Ошибка фото [{key}] {path}: {e}")

    logger.warning(f"Фото [{key}] не найдено, отправляю только текст")
    if hasattr(target, "answer"):
        await target.answer(caption, reply_markup=reply_markup, parse_mode=parse_mode)
    else:
        await bot.send_message(target, caption, reply_markup=reply_markup, parse_mode=parse_mode)


# ====================== База данных (новая схема) ======================

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS connections (
                business_connection_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                user_chat_id INTEGER NOT NULL,
                is_enabled INTEGER DEFAULT 1,
                connected_at TEXT,
                rights_json TEXT
            );

            CREATE TABLE IF NOT EXISTS messages (
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                business_connection_id TEXT,
                owner_user_id INTEGER NOT NULL,
                is_outgoing INTEGER DEFAULT 0,
                sender_id INTEGER,
                sender_name TEXT,
                sender_username TEXT,
                content_type TEXT,
                text TEXT,
                caption TEXT,
                file_id TEXT,
                date INTEGER,
                is_deleted INTEGER DEFAULT 0,
                is_pruned INTEGER DEFAULT 0,
                is_notified_deleted INTEGER DEFAULT 0,
                edit_notified_at INTEGER DEFAULT 0,
                PRIMARY KEY (chat_id, message_id, owner_user_id)
            );

            CREATE TABLE IF NOT EXISTS message_versions (
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                owner_user_id INTEGER NOT NULL,
                version INTEGER NOT NULL,
                text TEXT,
                caption TEXT,
                content_type TEXT,
                file_id TEXT,
                edited_at INTEGER,
                PRIMARY KEY (chat_id, message_id, owner_user_id, version)
            );

            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id INTEGER PRIMARY KEY,
                expires_at TEXT NOT NULL,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS trial_used (
                user_id INTEGER PRIMARY KEY,
                used_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS referrals (
                user_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS saved_media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                sender_id INTEGER,
                sender_name TEXT,
                sender_username TEXT,
                media_kind TEXT,
                file_path TEXT,
                saved_at TEXT NOT NULL,
                UNIQUE(owner_user_id, chat_id, message_id)
            );

            CREATE TABLE IF NOT EXISTS banned_users (
                user_id INTEGER PRIMARY KEY,
                reason TEXT,
                banned_at TEXT NOT NULL,
                banned_by INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
            CREATE INDEX IF NOT EXISTS idx_messages_owner ON messages(owner_user_id, chat_id);
            CREATE INDEX IF NOT EXISTS idx_subs_expires ON subscriptions(expires_at);
            CREATE INDEX IF NOT EXISTS idx_saved_media_unique ON saved_media(owner_user_id, chat_id, message_id);
        """)
        await db.commit()
    logger.info(f"БД готова: {DB_PATH}")


async def save_user(user):
    if not user:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO users (user_id, username, full_name, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (user.id, user.username, user.full_name, utcnow().isoformat()),
        )
        await db.commit()


# ====================== Бан-лист ======================

async def is_banned(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM banned_users WHERE user_id = ?", (user_id,)) as cur:
            return await cur.fetchone() is not None


async def ban_user(user_id: int, reason: str, banned_by: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO banned_users (user_id, reason, banned_at, banned_by) VALUES (?, ?, ?, ?)",
            (user_id, reason, utcnow().isoformat(), banned_by),
        )
        await db.commit()


async def unban_user(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM banned_users WHERE user_id = ?", (user_id,)) as cur:
            exists = await cur.fetchone() is not None
        if exists:
            await db.execute("DELETE FROM banned_users WHERE user_id = ?", (user_id,))
            await db.commit()
        return exists


async def get_banned_list() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT user_id, reason, banned_at FROM banned_users ORDER BY banned_at DESC"
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]


async def get_username_by_id(user_id: int) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT username FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if row and row[0]:
                return row[0]
    return None


# ====================== Рефералы и подписки ======================

async def is_trial_used(user_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM trial_used WHERE user_id = ?", (user_id,)) as cur:
            return await cur.fetchone() is not None


async def mark_trial_used(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO trial_used (user_id, used_at) VALUES (?, ?)",
            (user_id, utcnow().isoformat()),
        )
        await db.commit()


async def save_referral(user_id: int, referrer_id: int) -> bool:
    if user_id == referrer_id:
        return False
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM referrals WHERE user_id = ?", (user_id,)) as cur:
            if await cur.fetchone():
                return False
        await db.execute(
            "INSERT INTO referrals (user_id, referrer_id, created_at) VALUES (?, ?, ?)",
            (user_id, referrer_id, utcnow().isoformat()),
        )
        await db.commit()
    return True


async def count_referrals(referrer_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id = ?", (referrer_id,)
        ) as cur:
            return (await cur.fetchone())[0]


async def has_active_subscription(user_id: int) -> bool:
    if user_id == ADMIN_ID:
        return True
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT expires_at FROM subscriptions WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return False
            return datetime.fromisoformat(row[0]) > utcnow()


async def add_subscription(user_id: int, delta: timedelta) -> datetime:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT expires_at FROM subscriptions WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()

        now = utcnow()
        if row:
            current = datetime.fromisoformat(row[0])
            start = current if current > now else now
        else:
            start = now

        new_expires = start + delta
        await db.execute(
            """
            INSERT OR REPLACE INTO subscriptions (user_id, expires_at, created_at)
            VALUES (?, ?, ?)
            """,
            (user_id, new_expires.isoformat(), now.isoformat()),
        )
        await db.commit()
    return new_expires


async def remove_subscription(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM subscriptions WHERE user_id = ?", (user_id,))
        await db.commit()


async def get_subscription_info(user_id: int) -> Optional[str]:
    if user_id == ADMIN_ID:
        return "∞ (Админ)"
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT expires_at FROM subscriptions WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return None
            expires = datetime.fromisoformat(row[0])
            if expires < utcnow():
                return None
            return expires.astimezone(MSK).strftime("%d.%m.%Y %H:%M")


def parse_duration(duration_str: str) -> Optional[timedelta]:
    duration_str = duration_str.lower().strip()
    match = re.match(r"^(\d+)(s|sec|min|m|h|d|w|y)$", duration_str)
    if not match:
        return None
    value = int(match.group(1))
    unit = match.group(2)
    if unit in ("s", "sec"):
        return timedelta(seconds=value)
    if unit == "min":
        return timedelta(minutes=value)
    if unit == "m":
        return timedelta(days=30 * value)
    if unit == "h":
        return timedelta(hours=value)
    if unit == "d":
        return timedelta(days=value)
    if unit == "w":
        return timedelta(weeks=value)
    if unit == "y":
        return timedelta(days=365 * value)
    return None


async def resolve_user(bot: Bot, identifier: str) -> Optional[int]:
    identifier = identifier.strip()
    if identifier.isdigit():
        return int(identifier)

    clean = identifier.lstrip("@").lower()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users WHERE lower(username) = ?", (clean,)) as cur:
            row = await cur.fetchone()
            if row:
                return row[0]

    try:
        chat = await bot.get_chat(f"@{clean}")
        return chat.id
    except Exception as e:
        logger.error(f"Не удалось найти @{clean}: {e}")
        return None


# ====================== Connections ======================

async def save_connection(bc: BusinessConnection):
    rights_json = None
    try:
        rights = getattr(bc, "rights", None)
        if rights is not None:
            rights_json = rights.model_dump_json() if hasattr(rights, "model_dump_json") else str(rights)
    except Exception as e:
        logger.warning(f"BC rights serialize error: {e}")

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO connections
            (business_connection_id, user_id, user_chat_id, is_enabled, connected_at, rights_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(business_connection_id) DO UPDATE SET
                user_id=excluded.user_id,
                user_chat_id=excluded.user_chat_id,
                is_enabled=excluded.is_enabled,
                connected_at=excluded.connected_at,
                rights_json=excluded.rights_json
            """,
            (
                bc.id,
                bc.user.id,
                bc.user_chat_id,
                1 if bc.is_enabled else 0,
                utcnow().isoformat(),
                rights_json,
            ),
        )
        await db.commit()


async def get_connection(business_connection_id: str) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM connections WHERE business_connection_id = ? AND is_enabled = 1",
            (business_connection_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_connection_by_user(user_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT * FROM connections
            WHERE user_id = ? AND is_enabled = 1
            ORDER BY connected_at DESC LIMIT 1
            """,
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


# ====================== Определение «своих» сообщений ======================

def _is_owner_message(message: Message, owner_user_id: int) -> bool:
    if getattr(message, "is_outgoing", False):
        return True
    if getattr(message, "sender_business_bot", None) is not None:
        return True
    sender = getattr(message, "from_user", None)
    if sender is not None and sender.id == owner_user_id:
        return True
    sender_chat = getattr(message, "sender_chat", None)
    if sender_chat is not None and sender_chat.id == owner_user_id:
        return True
    return False


def _is_owner_message_stored(msg_data: dict, owner_user_id: int) -> bool:
    if msg_data.get("is_outgoing") == 1:
        return True
    sender_id = msg_data.get("sender_id")
    if sender_id is None:
        return False
    try:
        return int(sender_id) == int(owner_user_id)
    except (TypeError, ValueError):
        return False


def _extract_content(msg: Message) -> tuple[str, Optional[str], str, str]:
    text = msg.text or ""
    caption = msg.caption or ""
    content_type = "text"
    file_id = None

    if msg.photo:
        content_type = "photo"
        file_id = msg.photo[-1].file_id
    elif msg.video:
        content_type = "video"
        file_id = msg.video.file_id
    elif msg.voice:
        content_type = "voice"
        file_id = msg.voice.file_id
    elif msg.video_note:
        content_type = "video_note"
        file_id = msg.video_note.file_id
    elif msg.document:
        content_type = "document"
        file_id = msg.document.file_id
    elif msg.sticker:
        content_type = "sticker"
        file_id = msg.sticker.file_id
    elif msg.animation:
        content_type = "animation"
        file_id = msg.animation.file_id
    elif msg.audio:
        content_type = "audio"
        file_id = msg.audio.file_id
    elif msg.location:
        content_type = "location"
        loc = msg.location
        text = text or f"[геолокация: {loc.latitude}, {loc.longitude}]"
    elif msg.venue:
        content_type = "venue"
        v = msg.venue
        text = text or f"[место: {v.title} — {v.address}]"
    elif msg.contact:
        content_type = "contact"
        c = msg.contact
        text = text or f"[контакт: {c.first_name} {c.last_name or ''} {c.phone_number or ''}]".strip()
    elif msg.poll:
        content_type = "poll"
        text = text or f"[опрос: {msg.poll.question}]"
    elif msg.dice:
        content_type = "dice"
        text = text or f"[dice: {msg.dice.emoji} = {msg.dice.value}]"
    elif msg.game:
        content_type = "game"
        text = text or f"[игра: {msg.game.title}]"
    elif msg.invoice:
        content_type = "invoice"
        text = text or f"[счёт: {msg.invoice.title}]"
    elif msg.story:
        content_type = "story"
        text = text or "[история]"

    return content_type, file_id, text, caption


async def save_message(msg: Message, owner_user_id: int) -> bool:
    if _is_owner_message(msg, owner_user_id):
        logger.debug(f"SAVE: пропуск исходящего msg={msg.message_id} chat={msg.chat.id}")
        return False

    content_type, file_id, text, caption = _extract_content(msg)

    sender = msg.from_user
    sender_name = sender.full_name if sender else "Unknown"
    sender_username = sender.username if sender and sender.username else ""
    sender_id = sender.id if sender else None
    msg_date = int(msg.date.timestamp()) if msg.date else 0

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM messages WHERE chat_id=? AND message_id=? AND owner_user_id=?",
            (msg.chat.id, msg.message_id, owner_user_id),
        ) as cur:
            exists = await cur.fetchone()

        await db.execute(
            """
            INSERT INTO messages
            (chat_id, message_id, business_connection_id, owner_user_id,
             is_outgoing, sender_id, sender_name, sender_username,
             content_type, text, caption, file_id, date, is_pruned)
            VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            ON CONFLICT(chat_id, message_id, owner_user_id) DO UPDATE SET
                business_connection_id=excluded.business_connection_id,
                sender_id=excluded.sender_id,
                sender_name=excluded.sender_name,
                sender_username=excluded.sender_username,
                content_type=excluded.content_type,
                text=excluded.text,
                caption=excluded.caption,
                file_id=excluded.file_id,
                date=excluded.date
            """,
            (
                msg.chat.id, msg.message_id, msg.business_connection_id, owner_user_id,
                sender_id, sender_name, sender_username,
                content_type, text, caption, file_id, msg_date,
            ),
        )

        if not exists:
            await db.execute(
                """
                INSERT OR IGNORE INTO message_versions
                (chat_id, message_id, owner_user_id, version, text, caption, content_type, file_id, edited_at)
                VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (msg.chat.id, msg.message_id, owner_user_id, text, caption, content_type, file_id, msg_date),
            )
        await db.commit()

    logger.info(
        f"SAVE: chat={msg.chat.id} mid={msg.message_id} type={content_type} "
        f"from={sender_id} owner={owner_user_id} file={'yes' if file_id else 'no'}"
    )
    return True


async def prune_old_messages():
    cutoff = int((utcnow() - ARCHIVE_TTL).timestamp())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM messages WHERE date < ? AND is_pruned = 0", (cutoff,)
        ) as cur:
            count = (await cur.fetchone())[0]
        if not count:
            return
        await db.execute(
            """
            UPDATE messages
            SET text='', caption='', file_id=NULL, is_pruned=1
            WHERE date < ? AND is_pruned = 0
            """,
            (cutoff,),
        )
        await db.execute("DELETE FROM message_versions WHERE edited_at < ?", (cutoff,))
        await db.commit()
        logger.info(f"ARCHIVE: очищено {count} сообщений старше 24 часов")


async def get_message(chat_id: int, message_id: int, owner_user_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM messages WHERE chat_id=? AND message_id=? AND owner_user_id=?",
            (chat_id, message_id, owner_user_id),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_last_version(chat_id: int, message_id: int, owner_user_id: int) -> Optional[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT * FROM message_versions
            WHERE chat_id = ? AND message_id = ? AND owner_user_id = ?
            ORDER BY version DESC LIMIT 1
            """,
            (chat_id, message_id, owner_user_id),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def save_new_version(chat_id: int, message_id: int, owner_user_id: int,
                           text: str, caption: str,
                           content_type: str = "text", file_id: Optional[str] = None):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            """
            SELECT COALESCE(MAX(version), -1) + 1 FROM message_versions
            WHERE chat_id = ? AND message_id = ? AND owner_user_id = ?
            """,
            (chat_id, message_id, owner_user_id),
        ) as cur:
            version = (await cur.fetchone())[0]
        await db.execute(
            """
            INSERT INTO message_versions
            (chat_id, message_id, owner_user_id, version, text, caption, content_type, file_id, edited_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (chat_id, message_id, owner_user_id, version, text, caption, content_type, file_id, int(utcnow().timestamp())),
        )
        await db.commit()
    return version


async def mark_deleted(chat_id: int, message_ids: list[int], owner_user_id: int) -> list[int]:
    notified_ids = []
    async with aiosqlite.connect(DB_PATH) as db:
        for mid in message_ids:
            async with db.execute(
                """
                SELECT is_notified_deleted FROM messages
                WHERE chat_id=? AND message_id=? AND owner_user_id=?
                """,
                (chat_id, mid, owner_user_id),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                logger.warning(
                    f"DELETE: mid={mid} chat={chat_id} owner={owner_user_id} "
                    f"нет в архиве (своё сообщение или до подключения бота)"
                )
                continue
            already = row[0] or 0
            await db.execute(
                "UPDATE messages SET is_deleted=1 WHERE chat_id=? AND message_id=? AND owner_user_id=?",
                (chat_id, mid, owner_user_id),
            )
            if not already:
                await db.execute(
                    "UPDATE messages SET is_notified_deleted=1 WHERE chat_id=? AND message_id=? AND owner_user_id=?",
                    (chat_id, mid, owner_user_id),
                )
                notified_ids.append(mid)
        await db.commit()
    return notified_ids


async def is_media_already_saved(owner_user_id: int, chat_id: int, message_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM saved_media WHERE owner_user_id=? AND chat_id=? AND message_id=?",
            (owner_user_id, chat_id, message_id),
        ) as cur:
            return await cur.fetchone() is not None


async def save_media_record(owner_user_id, chat_id, message_id, sender_id,
                            sender_name, sender_username, media_kind, file_path):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT OR IGNORE INTO saved_media
            (owner_user_id, chat_id, message_id, sender_id, sender_name,
             sender_username, media_kind, file_path, saved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (owner_user_id, chat_id, message_id, sender_id, sender_name,
             sender_username, media_kind, file_path, utcnow().isoformat()),
        )
        await db.commit()


# ====================== Форматирование ======================

def get_dialog_name(chat: Chat) -> str:
    if chat.full_name:
        return chat.full_name
    if chat.title:
        return chat.title
    if chat.username:
        return f"@{chat.username}"
    return f"Chat {chat.id}"


def format_author(sender_name: str, sender_username: str) -> str:
    if sender_username:
        return f"{sender_name} (@{sender_username})"
    return sender_name or "Unknown"


def format_deleted(msg_data: dict, dialog_name: str) -> str:
    author = format_author(msg_data.get("sender_name") or "Unknown", msg_data.get("sender_username") or "")
    text = (msg_data.get("text") or "").strip()
    caption = (msg_data.get("caption") or "").strip()
    ctype = msg_data.get("content_type") or "text"

    body_lines = []
    if text:
        body_lines.append(f"Текст\n«{text}»")
    if caption:
        body_lines.append(f"Подпись\n«{caption}»")
    if not body_lines:
        if msg_data.get("is_pruned"):
            body_lines.append("[срок хранения истёк]")
        elif msg_data.get("file_id"):
            body_lines.append(f"[медиа: {ctype}]")
        else:
            body_lines.append("[пусто]")

    body = "\n\n".join(body_lines)
    return (
        f"🗑 Сообщение удалено\n"
        f"Диалог · {dialog_name}\n"
        f"Автор · {author}\n"
        f"Тип · {ctype}\n\n"
        f"{body}\n\n"
        f"Время · {format_msk()}"
    )


def format_edited(old_text, new_text, old_caption, new_caption,
                  dialog_name, author, username,
                  old_file_id=None, new_file_id=None, content_type="text") -> str:
    author_display = format_author(author, username)
    old_text = old_text or ""
    new_text = new_text or ""
    old_caption = old_caption or ""
    new_caption = new_caption or ""

    parts = [
        "✏️ Сообщение изменено",
        f"Диалог · {dialog_name}",
        f"Автор · {author_display}",
        f"Тип · {content_type}",
        "",
        "Было",
        f"Текст: «{old_text if old_text else '[пусто]'}»",
        f"Подпись: «{old_caption if old_caption else '[пусто]'}»",
    ]
    if old_file_id != new_file_id:
        parts.append(f"Медиа: {'было' if old_file_id else '[нет]'} → {'стало' if new_file_id else '[нет]'}")
    parts += [
        "",
        "Стало",
        f"Текст: «{new_text if new_text else '[пусто]'}»",
        f"Подпись: «{new_caption if new_caption else '[пусто]'}»",
        "",
        f"Время · {format_msk()}",
    ]
    return "\n".join(parts)


def subscription_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=f"{data['title']} — {data['stars']} ⭐", callback_data=f"buy_{key}")]
        for key, data in PRICES.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💬 Связь с поддержкой"), KeyboardButton(text="👥 Пригласить друга")],
            [KeyboardButton(text="🔗 Подключение бота"), KeyboardButton(text="🔒 Защита данных")],
            [KeyboardButton(text="⭐ Моя подписка")],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


# ====================== Исчезающие медиа ======================

def _extract_media_from_reply(reply: Message) -> tuple[Optional[str], Optional[str]]:
    if reply.photo:
        return reply.photo[-1].file_id, "photo"
    if reply.video:
        return reply.video.file_id, "video"
    if reply.video_note:
        return reply.video_note.file_id, "video_note"
    if reply.voice:
        return reply.voice.file_id, "voice"
    if reply.animation:
        return reply.animation.file_id, "animation"
    if reply.document:
        return reply.document.file_id, "document"
    return None, None


async def try_save_disappearing_media(message: Message, bot: Bot, conn: dict):
    owner_user_id = conn["user_id"]
    owner_chat_id = conn["user_chat_id"]

    if not _is_owner_message(message, owner_user_id):
        return

    reply = message.reply_to_message
    if not reply or _is_owner_message(reply, owner_user_id):
        return

    file_id, media_kind = _extract_media_from_reply(reply)
    if not file_id:
        return

    if await is_media_already_saved(owner_user_id, reply.chat.id, reply.message_id):
        logger.debug(f"DISAPPEARING: уже сохранено chat={reply.chat.id} mid={reply.message_id}")
        return

    sender = reply.from_user
    sender_name = sender.full_name if sender else "Unknown"
    sender_username = sender.username if sender and sender.username else ""
    author_display = format_author(sender_name, sender_username)

    os.makedirs(SAVED_PHOTOS_DIR, exist_ok=True)
    ext = {"photo": "jpg", "video": "mp4", "video_note": "mp4",
           "voice": "ogg", "animation": "mp4", "document": "bin"}.get(media_kind, "bin")
    file_path = os.path.join(
        SAVED_PHOTOS_DIR,
        f"{owner_user_id}_{reply.chat.id}_{reply.message_id}_{int(utcnow().timestamp())}.{ext}",
    )

    logger.info(f"DISAPPEARING: try download kind={media_kind} -> {file_path}")

    ok = False
    try:
        tg_file = await bot.get_file(file_id)
        remote_size = getattr(tg_file, "file_size", None) or 0
        logger.info(f"DISAPPEARING: get_file ok size={remote_size}")
        await bot.download(file=tg_file, destination=file_path)
        if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
            ok = True
            logger.info(f"DISAPPEARING: downloaded size={os.path.getsize(file_path)}")
        else:
            logger.warning("DISAPPEARING: файл пустой")
            if os.path.exists(file_path):
                os.remove(file_path)
    except Exception as e:
        logger.warning(f"DISAPPEARING: download failed: {e}")
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                pass

    if not ok:
        try:
            await bot.send_message(
                owner_chat_id,
                f"👀 <b>Сохранение исчезающего медиа</b>\n\n"
                f"❌ Не удалось скачать файл.\n"
                f"Тип: {media_kind}\n"
                f"Отправитель: {author_display}\n"
                f"Время: {format_msk()}\n\n"
                f"Telegram не предоставил доступ к этому медиа.",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"DISAPPEARING notify fail: {e}")
        return

    try:
        await save_media_record(
            owner_user_id, reply.chat.id, reply.message_id,
            sender.id if sender else None, sender_name, sender_username,
            media_kind, file_path,
        )
        logger.info("DISAPPEARING: DB record saved")
    except Exception as e:
        logger.error(f"DISAPPEARING DB: {e}")

    try:
        await bot.send_message(
            owner_chat_id,
            f"👀 <b>Сохранено исчезающее медиа</b>\n\n"
            f"Диалог · {get_dialog_name(reply.chat)}\n"
            f"Автор · {author_display}\n"
            f"Тип · {media_kind}\n"
            f"Время · {format_msk()}",
            parse_mode="HTML",
        )
        await bot.send_document(owner_chat_id, FSInputFile(file_path))
        logger.info("DISAPPEARING: sent to owner")
    except Exception as e:
        logger.error(f"DISAPPEARING send: {e}")


# ====================== Бизнес-хендлеры ======================

@router.business_connection()
async def on_business_connection(event: BusinessConnection, bot: Bot):
    logger.info(
        f"BC EVENT: id={event.id} user={event.user.id} chat={event.user_chat_id} "
        f"enabled={event.is_enabled} rights={getattr(event, 'rights', None)}"
    )
    await save_connection(event)

    if await is_banned(event.user.id):
        logger.info(f"BC: user {event.user.id} banned, skip")
        return

    if not await has_active_subscription(event.user.id):
        try:
            await bot.send_message(
                event.user_chat_id,
                "❌ У тебя нет активной подписки.\n\n"
                "Чтобы пользоваться ботом — купи подписку командой /subscribe",
            )
        except Exception as e:
            logger.error(f"BC notify no sub: {e}")
        return

    if event.is_enabled:
        text = (
            "✅ <b>Бот подключен успешно</b>\n\n"
            "Теперь я буду присылать уведомления об удалённых и изменённых сообщениях, "
            "а также сохранять исчезающие фото."
        )
        await send_photo_or_text(event.user_chat_id, bot, "bot_on", text)
    else:
        text = "❌ <b>Extra Dialog отключён.</b>"
        await send_photo_or_text(event.user_chat_id, bot, "bot_off", text)


@router.business_message()
async def on_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    conn = await get_connection(message.business_connection_id)
    if not conn:
        logger.warning(f"BM: unknown/disabled connection {message.business_connection_id}")
        return
    if not await has_active_subscription(conn["user_id"]):
        logger.debug(f"BM: no active sub user={conn['user_id']}")
        return
    if await is_banned(conn["user_id"]):
        return

    owner_user_id = conn["user_id"]
    is_owner = _is_owner_message(message, owner_user_id)
    logger.info(
        f"BM: chat={message.chat.id} mid={message.message_id} "
        f"owner={owner_user_id} is_owner={is_owner} bc={message.business_connection_id}"
    )

    try:
        saved = await save_message(message, owner_user_id)
        if not saved:
            logger.debug(f"BM: not saved (owner message) mid={message.message_id}")
    except Exception as e:
        logger.exception(f"BM save error: {e}")

    if is_owner:
        try:
            await try_save_disappearing_media(message, bot, conn)
        except Exception as e:
            logger.exception(f"DISAPPEARING: {e}")


@router.edited_business_message()
async def on_edited_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    conn = await get_connection(message.business_connection_id)
    if not conn:
        logger.warning(f"EBM: unknown connection {message.business_connection_id}")
        return
    if not await has_active_subscription(conn["user_id"]):
        return
    if await is_banned(conn["user_id"]):
        return

    owner_user_id = conn["user_id"]

    if _is_owner_message(message, owner_user_id):
        logger.debug(f"EBM: owner edited own message mid={message.message_id}, skip")
        return

    logger.info(f"EBM: chat={message.chat.id} mid={message.message_id} owner={owner_user_id}")

    content_type, new_file_id, new_text, new_caption = _extract_content(message)
    old = await get_last_version(message.chat.id, message.message_id, owner_user_id)

    if not old:
        logger.warning(
            f"EBM: NO initial version for chat={message.chat.id} mid={message.message_id}. "
            f"Saving current as baseline."
        )
        await save_message(message, owner_user_id)
        dialog_name = get_dialog_name(message.chat)
        sender = message.from_user
        author = sender.full_name if sender else "Unknown"
        username = sender.username if sender and sender.username else ""
        try:
            await bot.send_message(
                conn["user_chat_id"],
                f"✏️ Сообщение изменено\n"
                f"Диалог · {dialog_name}\n"
                f"Автор · {format_author(author, username)}\n\n"
                f"⚠️ Первоначальная версия сообщения ID={message.message_id} "
                f"недоступна (бот был подключён позже).\n"
                f"Сохранено текущее содержимое.\n\n"
                f"Текст: «{(new_text or '[пусто]')}»\n"
                f"Подпись: «{(new_caption or '[пусто]')}»\n\n"
                f"Время · {format_msk()}",
            )
            logger.info(f"EBM: baseline-only notify mid={message.message_id}")
        except Exception as e:
            logger.error(f"EBM baseline notify fail: {e}")
        return

    old_text = old.get("text") or ""
    old_caption = old.get("caption") or ""
    old_file_id = old.get("file_id")

    text_changed = old_text.strip() != (new_text or "").strip()
    caption_changed = old_caption.strip() != (new_caption or "").strip()
    file_changed = (old_file_id or None) != (new_file_id or None)

    if not (text_changed or caption_changed or file_changed):
        logger.debug("EBM: no meaningful change, skip")
        return

    await save_new_version(
        message.chat.id, message.message_id, owner_user_id,
        new_text, new_caption,
        content_type=content_type, file_id=new_file_id,
    )

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE messages
            SET text=?, caption=?, content_type=?, file_id=?, edit_notified_at=?
            WHERE chat_id=? AND message_id=? AND owner_user_id=?
            """,
            (new_text, new_caption, content_type, new_file_id,
             int(utcnow().timestamp()), message.chat.id, message.message_id, owner_user_id),
        )
        await db.commit()

    dialog_name = get_dialog_name(message.chat)
    sender = message.from_user
    author = sender.full_name if sender else "Unknown"
    username = sender.username if sender and sender.username else ""

    text = format_edited(
        old_text, new_text,
        old_caption, new_caption,
        dialog_name, author, username,
        old_file_id=old_file_id, new_file_id=new_file_id,
        content_type=content_type,
    )
    try:
        await bot.send_message(conn["user_chat_id"], text)
        logger.info(f"EBM: notified chat={message.chat.id} mid={message.message_id}")
    except Exception as e:
        logger.error(f"EBM notify fail: {e}")


@router.deleted_business_messages()
async def on_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    conn = await get_connection(event.business_connection_id)
    if not conn:
        logger.warning(f"DBM: unknown connection {event.business_connection_id}")
        return
    if not await has_active_subscription(conn["user_id"]):
        return
    if await is_banned(conn["user_id"]):
        return

    owner_user_id = conn["user_id"]
    dialog_name = get_dialog_name(event.chat)
    logger.info(
        f"DBM: bc={event.business_connection_id} chat={event.chat.id} "
        f"count={len(event.message_ids)} ids={event.message_ids}"
    )

    notified_ids = await mark_deleted(event.chat.id, event.message_ids, owner_user_id)
    logger.info(f"DBM: new-to-notify ids={notified_ids}")

    for mid in event.message_ids:
        if mid not in notified_ids:
            logger.warning(
                f"DBM: mid={mid} chat={event.chat.id} owner={owner_user_id} "
                f"не в архиве или уже уведомляли"
            )

    for mid in notified_ids:
        msg_data = await get_message(event.chat.id, mid, owner_user_id)
        if not msg_data:
            logger.warning(
                f"DBM: message not in archive chat={event.chat.id} mid={mid} owner={owner_user_id}"
            )
            continue

        if _is_owner_message_stored(msg_data, owner_user_id):
            logger.debug(f"DBM: skip owner msg mid={mid}")
            continue

        sender_id = msg_data.get("sender_id")
        if sender_id is not None and int(sender_id) == int(owner_user_id):
            logger.debug(f"DBM: skip by sender_id==owner mid={mid}")
            continue

        text = format_deleted(msg_data, dialog_name)
        try:
            await bot.send_message(conn["user_chat_id"], text)
            logger.info(f"DBM: notified mid={mid}")
        except Exception as e:
            logger.error(f"DBM notify fail mid={mid}: {e}")
            continue

        file_id = msg_data.get("file_id")
        content_type = msg_data.get("content_type")
        media_caption = (msg_data.get("caption") or "") or None
        if file_id:
            try:
                if content_type == "photo":
                    await bot.send_photo(conn["user_chat_id"], file_id, caption=media_caption)
                elif content_type == "video":
                    await bot.send_video(conn["user_chat_id"], file_id, caption=media_caption)
                elif content_type == "voice":
                    await bot.send_voice(conn["user_chat_id"], file_id, caption=media_caption)
                elif content_type == "video_note":
                    await bot.send_video_note(conn["user_chat_id"], file_id)
                elif content_type == "document":
                    await bot.send_document(conn["user_chat_id"], file_id, caption=media_caption)
                elif content_type == "sticker":
                    await bot.send_sticker(conn["user_chat_id"], file_id)
                elif content_type == "animation":
                    await bot.send_animation(conn["user_chat_id"], file_id, caption=media_caption)
                elif content_type == "audio":
                    await bot.send_audio(conn["user_chat_id"], file_id, caption=media_caption)
                logger.info(f"DBM: media sent mid={mid} type={content_type}")
            except Exception as e:
                logger.error(f"DBM media send fail mid={mid} type={content_type}: {e}")


# ====================== Команды пользователя ======================

@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot):
    user_id = message.from_user.id
    await save_user(message.from_user)

    if await is_banned(user_id):
        await message.answer("❌ Ты забанен в использовании бота.")
        return

    args = message.text.split(maxsplit=1)
    if len(args) > 1 and args[1].startswith("ref_"):
        try:
            referrer_id = int(args[1][4:])
            if await save_referral(user_id, referrer_id):
                bonus_expires = await add_subscription(referrer_id, REFERRAL_BONUS)
                refs_total = await count_referrals(referrer_id)
                try:
                    await bot.send_message(
                        referrer_id,
                        f"🎉 По твоей ссылке пришёл новый пользователь!\n"
                        f"ID: <code>{user_id}</code>\n\n"
                        f"🎁 Тебе начислено <b>+3 дня</b> к подписке!\n"
                        f"Теперь действует до: <b>{bonus_expires.astimezone(MSK).strftime('%d.%m.%Y %H:%M')}</b> (МСК)\n"
                        f"Всего приглашено: <b>{refs_total}</b>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        except ValueError:
            pass

    if user_id != ADMIN_ID:
        if not await is_trial_used(user_id) and not await has_active_subscription(user_id):
            expires = await add_subscription(user_id, TRIAL_DURATION)
            await mark_trial_used(user_id)
            try:
                await message.answer(
                    f"🎁 <b>Пробный период активирован!</b>\n\n"
                    f"Тебе доступен 1 день бесплатного использования.\n"
                    f"Подписка действует до: <b>{expires.astimezone(MSK).strftime('%d.%m.%Y %H:%M')}</b> (МСК)\n\n"
                    f"Подключи бота в «Автоматизация чатов», чтобы начать.",
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.error(e)

    sub = await get_subscription_info(user_id)
    status = f"✅ Подписка активна до: <b>{sub}</b>" if sub else "❌ Подписка отсутствует"

    text = f"<b>Extra Dialog</b>\n\n{status}\n\nВыбери действие в меню ниже 👇"
    if user_id == ADMIN_ID:
        text += "\n\n/admin — админ-панель"

    await message.answer(text, reply_markup=main_reply_keyboard(), parse_mode="HTML")


@router.message(Command("status"))
async def cmd_status(message: Message):
    await save_user(message.from_user)
    if await is_banned(message.from_user.id):
        await message.answer("❌ Ты забанен в использовании бота.")
        return

    sub = await get_subscription_info(message.from_user.id)
    conn = await get_connection_by_user(message.from_user.id)
    refs = await count_referrals(message.from_user.id)

    text = (
        f"📊 <b>Статус</b>\n\n"
        f"Подписка: {'✅ до ' + sub if sub else '❌ нет'}\n"
        f"Подключение: {'✅ активно' if conn else '❌ нет'}\n"
        f"Приглашено друзей: {refs}"
    )
    await message.answer(text, parse_mode="HTML")


@router.message(Command("subscribe"))
async def cmd_subscribe(message: Message):
    await save_user(message.from_user)
    if await is_banned(message.from_user.id):
        await message.answer("❌ Ты забанен в использовании бота.")
        return

    if message.from_user.id == ADMIN_ID:
        await message.answer("Ты админ — подписка тебе не нужна 😎")
        return

    sub = await get_subscription_info(message.from_user.id)
    text = "<b>Выбери тариф:</b>\n\n"
    if sub:
        text += f"Текущая подписка действует до: <b>{sub}</b>\n\n"

    await message.answer(text, reply_markup=subscription_keyboard(), parse_mode="HTML")


# ====================== Кнопки меню ======================

@router.message(F.text == "💬 Связь с поддержкой")
async def menu_support(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    text = (
        f"💬 <b>Связь с поддержкой</b>\n\n"
        f"Напиши нам: @{SUPPORT_USERNAME}\n\n"
        f"Отвечаем в течение 24 часов."
    )
    await send_photo_or_text(message, bot, "support", text)


@router.message(F.text == "👥 Пригласить друга")
async def menu_invite(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    username = await get_bot_username(bot)
    ref_link = f"https://t.me/{username}?start=ref_{message.from_user.id}"

    share_url = (
        "https://t.me/share/url?"
        f"url={ref_link}&text=Попробуй%20Extra%20Dialog%20—%20бот%20для%20уведомлений%20об%20удалённых%20и%20изменённых%20сообщениях"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📤 Поделиться", url=share_url)]]
    )

    refs = await count_referrals(message.from_user.id)
    text = (
        f"👥 <b>Пригласить друга</b>\n\n"
        f"Твоя реферальная ссылка:\n"
        f"<code>{ref_link}</code>\n\n"
        f"За каждого нового друга — <b>+3 дня</b> к подписке 🎁\n"
        f"Уже приглашено: <b>{refs}</b>"
    )
    await send_photo_or_text(message, bot, "invite", text, reply_markup=keyboard)


@router.message(F.text == "🔗 Подключение бота")
async def menu_connect(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    caption = (
        "1. Открой настройки профиля Telegram.\n"
        "2. Найди «Автоматизация чатов» (Telegram Business).\n"
        "3. Добавь бота, выбери нужные диалоги и подтверди подключение.\n\n"
        "Там же можно исключить диалог или остановить бота.\n\n"
        "👀 Чтобы сохранить исчезающее фото — ответь на него (любым сообщением) до просмотра. "
        "Бот сразу пришлёт копию."
    )

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📲 Подключить", url="tg://settings/edit")],
        [InlineKeyboardButton(text="📋 Скопировать имя бота", callback_data="copy_bot_username")],
    ])

    await send_photo_or_text(message, bot, "connect", caption, reply_markup=keyboard)


@router.callback_query(F.data == "copy_bot_username")
async def copy_bot_username(callback: CallbackQuery, bot: Bot):
    username = await get_bot_username(bot)
    await callback.answer(f"@{username}", show_alert=True)
    try:
        await bot.send_message(
            callback.from_user.id,
            f"📋 <b>Имя бота для копирования:</b>\n\n"
            f"<code>@{username}</code>\n\n"
            f"Нажми на текст выше, чтобы скопировать.",
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.message(F.text == "🔒 Защита данных")
async def menu_privacy(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    text = (
        "🔒 <b>Защита данных</b>\n\n"
        "Бот сохраняет временные копии сообщений только для того, чтобы "
        "уведомить тебя об удалении или изменении. Срок хранения — 24 часа.\n\n"
        "• Мы не передаём данные третьим лицам в рекламных целях.\n"
        "• Доступ к данным имеют только технические системы бота.\n"
        "• Ты можешь в любой момент отключить бота в настройках «Автоматизация чатов».\n"
        "• Исчезающие фото сохраняются только по твоему действию (ответ на сообщение).\n\n"
        "Мы уважаем твою приватность и стараемся минимизировать объём хранимых данных."
    )
    await send_photo_or_text(message, bot, "privacy", text)


@router.message(F.text == "⭐ Моя подписка")
async def menu_subscription(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    user_id = message.from_user.id
    sub = await get_subscription_info(user_id)

    if sub:
        text = (
            f"⭐ <b>Моя подписка</b>\n\n"
            f"Статус: ✅ активна\n"
            f"Действует до: <b>{sub}</b> (МСК)"
        )
        await send_photo_or_text(message, bot, "subscription", text)
    else:
        text = (
            f"⭐ <b>Моя подписка</b>\n\n"
            f"Статус: ❌ отсутствует\n\n"
            f"Если тебе понравился пробный период — можешь продлить подписку:"
        )
        await send_photo_or_text(message, bot, "subscription", text, reply_markup=subscription_keyboard())


# ====================== Оплата ======================

@router.callback_query(F.data.startswith("buy_"))
async def process_buy(callback: CallbackQuery, bot: Bot):
    if await is_banned(callback.from_user.id):
        await callback.answer("Ты забанен", show_alert=True)
        return

    plan = callback.data.split("_")[1]
    if plan not in PRICES:
        await callback.answer("Неверный тариф")
        return

    data = PRICES[plan]
    prices = [LabeledPrice(label=data["title"], amount=data["stars"])]

    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=f"Подписка Extra Dialog — {data['title']}",
        description=f"Доступ к боту на {data['months']} мес.",
        payload=f"sub_{plan}_{callback.from_user.id}",
        provider_token="",
        currency="XTR",
        prices=prices,
    )
    await callback.answer()


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, bot: Bot):
    await bot.answer_pre_checkout_query(query.id, ok=True)


@router.message(F.successful_payment)
async def successful_payment(message: Message):
    if await is_banned(message.from_user.id):
        return

    payload = message.successful_payment.invoice_payload
    parts = payload.split("_")
    if len(parts) != 3 or parts[0] != "sub":
        return

    plan = parts[1]
    user_id = int(parts[2])
    if plan not in PRICES:
        return

    months = PRICES[plan]["months"]
    expires = await add_subscription(user_id, timedelta(days=30 * months))

    await message.answer(
        f"✅ <b>Оплата прошла успешно!</b>\n\n"
        f"Подписка активирована до: <b>{expires.astimezone(MSK).strftime('%d.%m.%Y %H:%M')}</b> (МСК)\n\n"
        f"Теперь можешь подключать бота в «Автоматизация чатов».",
        parse_mode="HTML",
    )

    try:
        await message.bot.send_message(
            ADMIN_ID,
            f"💰 Новая оплата!\n"
            f"Пользователь: {message.from_user.id}\n"
            f"Тариф: {PRICES[plan]['title']}\n"
            f"Звёзды: {message.successful_payment.total_amount}",
        )
    except Exception:
        pass


# ====================== Админ-панель ======================

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM subscriptions") as c:
            total_subs = (await c.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE expires_at > ?", (utcnow().isoformat(),)
        ) as c:
            active_subs = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM connections WHERE is_enabled = 1") as c:
            active_conns = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM trial_used") as c:
            trials_used = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM referrals") as c:
            total_refs = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM saved_media") as c:
            saved_count = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM banned_users") as c:
            banned_count = (await c.fetchone())[0]

    text = (
        f"🛠 <b>Админ-панель</b>\n\n"
        f"Всего подписок: {total_subs}\n"
        f"Активных подписок: {active_subs}\n"
        f"Активных подключений: {active_conns}\n"
        f"Использовано пробных: {trials_used}\n"
        f"Рефералов: {total_refs}\n"
        f"Сохранено исчезающих медиа: {saved_count}\n"
        f"Забанено: {banned_count}\n\n"
        f"Команды:\n"
        f"/give_sub @username 10min\n"
        f"/give_sub @username 1h / 1d / 1m / 1y\n"
        f"/remove_sub @username\n"
        f"/check_user @username\n"
        f"/ban @username [причина]\n"
        f"/unban @username\n"
        f"/banlist"
    )
    await message.answer(text, parse_mode="HTML")


@router.message(Command("give_sub"))
async def cmd_give_sub(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return

    args = message.text.split()
    if len(args) < 3:
        await message.answer(
            "Формат:\n"
            "<code>/give_sub @username 10min</code>\n"
            "<code>/give_sub @username 1h</code>\n"
            "<code>/give_sub @username 1d</code>\n"
            "<code>/give_sub @username 1m</code>",
            parse_mode="HTML",
        )
        return

    identifier = args[1]
    duration_str = args[2]
    delta = parse_duration(duration_str)
    if not delta:
        await message.answer(
            "❌ Неправильный формат времени.\n"
            "Примеры: <code>30s</code>, <code>10min</code>, <code>2h</code>, "
            "<code>1d</code>, <code>1w</code>, <code>1m</code>, <code>1y</code>",
            parse_mode="HTML",
        )
        return

    user_id = await resolve_user(bot, identifier)
    if not user_id:
        await message.answer(
            f"❌ Не нашёл пользователя <b>{identifier}</b>\n"
            f"Он должен хотя бы раз написать боту /start",
            parse_mode="HTML",
        )
        return

    expires = await add_subscription(user_id, delta)
    await message.answer(
        f"✅ <b>Подписка выдана!</b>\n\n"
        f"Кому: <code>{user_id}</code>\n"
        f"Срок: <b>{duration_str}</b>\n"
        f"Действует до: <b>{expires.astimezone(MSK).strftime('%d.%m.%Y %H:%M:%S')}</b> (МСК)",
        parse_mode="HTML",
    )


@router.message(Command("remove_sub"))
async def cmd_remove_sub(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return

    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Формат:\n<code>/remove_sub @username</code>\nили\n<code>/remove_sub 123456789</code>",
            parse_mode="HTML",
        )
        return

    identifier = args[1]
    user_id = await resolve_user(bot, identifier)
    if not user_id:
        await message.answer(f"❌ Не нашёл пользователя <b>{identifier}</b>", parse_mode="HTML")
        return

    sub = await get_subscription_info(user_id)
    await remove_subscription(user_id)

    if sub:
        await message.answer(f"✅ Подписка пользователя <code>{user_id}</code> обнулена.", parse_mode="HTML")
    else:
        await message.answer(f"ℹ️ У пользователя <code>{user_id}</code> не было активной подписки.", parse_mode="HTML")


@router.message(Command("check_user"))
async def cmd_check_user(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return

    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer(
            "Формат:\n<code>/check_user @username</code>\nили\n<code>/check_user 123456789</code>",
            parse_mode="HTML",
        )
        return

    identifier = args[1]
    user_id = await resolve_user(bot, identifier)
    if not user_id:
        await message.answer(f"❌ Не нашёл пользователя <b>{identifier}</b>", parse_mode="HTML")
        return

    sub = await get_subscription_info(user_id)
    conn = await get_connection_by_user(user_id)
    trial = await is_trial_used(user_id)
    banned = await is_banned(user_id)
    refs = await count_referrals(user_id)

    full_name = "—"
    username = "—"
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT full_name, username FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            if row:
                full_name = row[0] or "—"
                username = f"@{row[1]}" if row[1] else "—"

    text = (
        f"👤 <b>Пользователь найден</b>\n\n"
        f"ID: <code>{user_id}</code>\n"
        f"Имя: {full_name}\n"
        f"Username: {username}\n\n"
        f"Подписка: {'✅ до ' + sub if sub else '❌ отсутствует'}\n"
        f"Подключение: {'✅ активно' if conn else '❌ нет'}\n"
        f"Пробный период: {'✅ использован' if trial else '❌ не использован'}\n"
        f"Приглашено друзей: {refs}\n"
        f"Бан: {'⛔ забанен' if banned else '✅ нет'}"
    )
    await message.answer(text, parse_mode="HTML")


# ====================== Бан-лист (админ) ======================

@router.message(Command("ban"))
async def cmd_ban(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return

    args = message.text.split(maxsplit=2)
    if len(args) < 2:
        await message.answer(
            "Формат:\n<code>/ban @username [причина]</code>\nили\n<code>/ban 123456789 причина</code>",
            parse_mode="HTML",
        )
        return

    identifier = args[1]
    reason = args[2] if len(args) > 2 else "не указана"
    user_id = await resolve_user(bot, identifier)
    if not user_id:
        await message.answer(f"❌ Не нашёл пользователя <b>{identifier}</b>", parse_mode="HTML")
        return

    if user_id == ADMIN_ID:
        await message.answer("❌ Нельзя забанить админа.")
        return

    await ban_user(user_id, reason, message.from_user.id)
    await message.answer(
        f"⛔ <b>Пользователь забанен</b>\n\n"
        f"ID: <code>{user_id}</code>\n"
        f"Причина: {reason}",
        parse_mode="HTML",
    )


@router.message(Command("unban"))
async def cmd_unban(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return

    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.answer("Формат:\n<code>/unban @username</code>", parse_mode="HTML")
        return

    identifier = args[1]
    user_id = await resolve_user(bot, identifier)
    if not user_id:
        await message.answer(f"❌ Не нашёл пользователя <b>{identifier}</b>", parse_mode="HTML")
        return

    removed = await unban_user(user_id)
    if removed:
        await message.answer(f"✅ Пользователь <code>{user_id}</code> разбанен.", parse_mode="HTML")
    else:
        await message.answer(f"ℹ️ Пользователь <code>{user_id}</code> не был забанен.", parse_mode="HTML")


@router.message(Command("banlist"))
async def cmd_banlist(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    banned = await get_banned_list()
    if not banned:
        await message.answer("✅ Бан-лист пуст.")
        return

    lines = [f"⛔ <b>Бан-лист ({len(banned)})</b>\n"]
    for b in banned:
        uid = b["user_id"]
        uname = await get_username_by_id(uid)
        uname_display = f"@{uname}" if uname else "—"
        dt = datetime.fromisoformat(b["banned_at"]).astimezone(MSK).strftime("%d.%m.%Y %H:%M")
        lines.append(
            f"ID: <code>{uid}</code>\n"
            f"Username: {uname_display}\n"
            f"Причина: {b['reason'] or '—'}\n"
            f"Дата: {dt}"
        )
    await message.answer("\n\n".join(lines), parse_mode="HTML")


# ====================== Fallback ======================

@router.message(F.text == "🔌 Подключить")
async def menu_connect_old(message: Message, bot: Bot):
    await menu_connect(message, bot)


@router.callback_query()
async def fallback_callback(callback: CallbackQuery):
    try:
        await callback.answer("Кнопка устарела. Открой меню заново.", show_alert=False)
    except Exception:
        pass


@router.message()
async def fallback_message(message: Message):
    if message.chat.type in ("group", "supergroup"):
        return
    if await is_banned(message.from_user.id):
        return
    try:
        await message.answer("Выбери действие в меню ниже 👇", reply_markup=main_reply_keyboard())
    except Exception as e:
        logger.error(f"FALLBACK: {e}")


# ====================== Фоновые задачи ======================

async def background_worker():
    while True:
        try:
            await prune_old_messages()
        except Exception as e:
            logger.error(f"Prune error: {e}")
        await asyncio.sleep(30 * 60)


# ====================== Запуск ======================

async def main():
    await init_db()

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    await bot.delete_webhook(drop_pending_updates=True)
    me = await bot.get_me()
    logger.info(f"Бот @{me.username} (id={me.id}) — polling")

    asyncio.create_task(background_worker())

    try:
        await dp.start_polling(
            bot,
            allowed_updates=[
                "message",
                "callback_query",
                "pre_checkout_query",
                "business_connection",
                "business_message",
                "edited_business_message",
                "deleted_business_messages",
            ],
        )
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nБот остановлен")