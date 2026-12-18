import asyncio
import logging
import os
import re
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
from pathlib import Path
from html import escape
import json
import time
from contextlib import asynccontextmanager
from cryptography.fernet import Fernet, InvalidToken
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
    TelegramConflictError,
)
from aiogram.types import BotCommand
from uuid import uuid4
from weakref import WeakValueDictionary

BOT_TOKEN = (os.getenv("BOT_TOKEN") or "9239054912:AAGOuxFeukCC6j161JamyV01MHe76gElyRU").strip()
HOME = Path(os.getenv("LOCALAPPDATA", str(Path(__file__).parent))) / "DialogFantBot"
DB_PATH = str(HOME / "extra_dialog.db")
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

MSK = ZoneInfo("Europe/Moscow")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private")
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
        possible.append(os.path.join(os.path.dirname(__file__), name))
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


# ====================== Медиа по ответу ======================

_DB = None
_DIR = None
_check_access = None
_locks = WeakValueDictionary()
_EXT = {
    "photo": ".jpg",
    "video": ".mp4",
    "video_note": ".mp4",
    "voice": ".ogg",
    "animation": ".mp4",
    "document": ".bin",
    "sticker": ".webp",
    "audio": ".mp3",
}

_SCHEMA = """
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
CREATE TABLE IF NOT EXISTS saved_media_state (
    saved_id INTEGER PRIMARY KEY REFERENCES saved_media(id) ON DELETE CASCADE,
    connection_id TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    notice_sent INTEGER NOT NULL DEFAULT 0,
    delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS media_deadline ON saved_media_state(expires_at);
"""
_KEY = "owner_user_id=? AND chat_id=? AND message_id=?"


def _error(exc, file_id=None):
    text = str(exc).replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\d{5,}(?::|%3[Aa])[\w-]{15,}", "[token]", text)
    if file_id:
        text = text.replace(file_id, "[file_id]")
    return f"{type(exc).__name__}: {text[:500]}"


def _remove(path):
    path = Path(path)
    if path.parent != _DIR or not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]{1,6}", path.name):
        logger.error("Отказ удаления вне каталога медиа или при неверном имени")
        return False
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as exc:
        logger.error("Удаление %s: %s", path, _error(exc))
        return False


async def init_saved_media(db_path, directory, check_access=None):
    global _DB, _DIR, _check_access
    _DB = str(db_path)
    _DIR = Path(directory).resolve()
    _check_access = check_access
    _DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    async with aiosqlite.connect(_DB) as db:
        await db.execute("PRAGMA foreign_keys=ON")
        await db.executescript(_SCHEMA)
        await prune_saved_media(db)
        await db.commit()
        paths = {row[0] for row in await db.execute_fetchall("SELECT file_path FROM saved_media")}
    for path in _DIR.iterdir():
        if re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]{1,6}", path.name) and str(path) not in paths:
            _remove(path)


async def prune_saved_media(db, *, owner=None, connection=None):
    if owner is not None:
        where, params = "m.owner_user_id=?", (owner,)
    elif connection is not None:
        where, params = "s.connection_id=?", (connection,)
    else:
        where, params = "s.expires_at<=?", (int(time.time()),)
    rows = await db.execute_fetchall(
        "SELECT m.id,m.file_path FROM saved_media m JOIN saved_media_state s "
        "ON s.saved_id=m.id WHERE " + where, params)
    for saved_id, path in rows:
        if _remove(path):
            await db.execute("DELETE FROM saved_media_state WHERE saved_id=?", (saved_id,))
            await db.execute("DELETE FROM saved_media WHERE id=?", (saved_id,))
            logger.info("Удалена локальная копия id=%s", saved_id)


def _is_owner_message(message: Message, owner_user_id: int) -> bool:
    """Распознаём исходящие сообщения владельца в бизнес-чате."""
    if message.from_user and message.from_user.id == owner_user_id:
        return True
    if message.sender_chat and message.sender_chat.id == owner_user_id:
        return True
    if getattr(message, "sender_business_bot", None) is not None:
        return True
    if getattr(message, "is_outgoing", False) is True:
        return True
    if message.from_user is None and message.reply_to_message is not None:
        return True
    return False


def _extract_media_from_reply(reply: Message) -> tuple[str | None, str | None]:
    # Telegram дублирует animation в document. Проверяем animation раньше.
    for kind in ("photo", "animation", "video", "video_note", "voice", "audio", "document", "sticker"):
        media = getattr(reply, kind, None)
        if media:
            item = media[-1] if kind == "photo" else media
            file_id = getattr(item, "file_id", None)
            if file_id:
                return file_id, kind
    return None, None


async def is_media_already_saved(owner_user_id, chat_id, message_id):
    async with aiosqlite.connect(_DB) as db:
        async with db.execute("SELECT 1 FROM saved_media WHERE " + _KEY,
                              (owner_user_id, chat_id, message_id)) as cur:
            return await cur.fetchone() is not None


async def save_media_record(owner_user_id, chat_id, message_id, sender_id,
                            sender_name, sender_username, media_kind, file_path,
                            *, connection_id, expires_at):
    if not os.path.exists(file_path) or os.path.getsize(file_path) <= 0:
        raise OSError("У файла нет данных")
    async with aiosqlite.connect(_DB) as db:
        cur = await db.execute("""
            INSERT INTO saved_media
                (owner_user_id,chat_id,message_id,sender_id,sender_name,
                 sender_username,media_kind,file_path,saved_at)
            VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(owner_user_id,chat_id,message_id) DO NOTHING
        """, (owner_user_id, chat_id, message_id, sender_id, sender_name,
              sender_username, media_kind, str(file_path), datetime.now(timezone.utc).isoformat()))
        if cur.rowcount != 1:
            return None
        saved_id = cur.lastrowid
        await db.execute("INSERT INTO saved_media_state(saved_id,connection_id,expires_at) VALUES(?,?,?)",
                         (saved_id, connection_id, expires_at))
        await db.commit()
    logger.info("Запись saved_media id=%s, тип=%s", saved_id, media_kind)
    return saved_id


_media_results = {}
_owner_events = {}


def _media_result(conn, status):
    _media_results[conn["business_connection_id"]] = (time.time(), status)


def _last_result(conn):
    if conn:
        last = _media_results.get(conn["business_connection_id"])
        if last and last[0] + ARCHIVE_TTL.total_seconds() > time.time():
            when = datetime.fromtimestamp(last[0], MSK).strftime("%H:%M:%S")
            return f"{when} МСК · {last[1]}"
    return "Пока нет попыток после запуска. Ответь на доступное фото в выбранном чате."


async def _download(bot, file_id, media_kind, file_path, conn, alternatives=()):
    logger.info("Скачивание kind=%s file_id=%s… path=%s", media_kind, file_id[:min(8, len(file_id) // 2)], file_path)
    try:
        stage = "getFile"
        ids = list(dict.fromkeys([file_id, *alternatives]))
        for index, fid in enumerate(ids):
            try:
                tg_file = await bot.get_file(fid)
                file_id = fid
                break
            except TelegramBadRequest as exc:
                reason = str(exc).lower()
                invalid_id = any(term in reason for term in (
                    "wrong file identifier", "wrong remote file", "file_id_invalid",
                    "file_reference_expired", "invalid file id", "file is too big"))
                if not invalid_id or index + 1 == len(ids):
                    raise
                logger.warning("Недоступен размер фото %d, проверяю следующий: %s", index + 1, _error(exc, fid))
        size = getattr(tg_file, "file_size", None)
        logger.info("get_file size=%s", size)
        stage = "скачивание"
        if tg_file.file_path:
            await bot.download_file(tg_file.file_path, destination=file_path)
        else:
            await bot.download(file=tg_file, destination=file_path)
        stage = "проверка размера"
        actual = os.path.getsize(file_path) if os.path.exists(file_path) else 0
        logger.info("download size=%s", actual)
        if actual <= 0:
            raise OSError("Файл отсутствует или пуст")
        if size and size > 0 and actual != size:
            raise OSError(f"Неполная загрузка: ожидалось {size}, получено {actual}")
        return True
    except asyncio.CancelledError:
        logger.warning("Скачивание отменено")
        _remove(file_path)
        raise
    except Exception as exc:
        logger.warning("Ошибка скачивания %s: %s", media_kind, _error(exc, file_id))
        reason = type(exc).__name__
        if isinstance(exc, TelegramBadRequest):
            reason = "файл превышает лимит Telegram" if "too big" in str(exc).lower() else "запрос отклонён Telegram"
        elif isinstance(exc, TimeoutError):
            reason = "истекло время ожидания"
        elif isinstance(exc, OSError):
            reason = "пустой или неполный файл" if stage == "проверка размера" else "ошибка ввода-вывода"
        _media_result(conn, f"{stage} · {reason}. Файл не сохранён.")
        _remove(file_path)
        return False


async def _notice(bot, conn, text, *, buttons=None):
    try:
        await bot.send_message(
            conn["user_chat_id"],
            text,
            parse_mode=None,
            disable_web_page_preview=True,
            reply_markup=buttons,
            protect_content=True,
            disable_notification=bool(conn.get("silent")),
        )
        logger.info("Уведомление отправлено владельцу")
        return True
    except Exception as exc:
        logger.error("Не удалось отправить уведомление: %s", _error(exc))
        return False


async def _allowed(conn, deadline):
    if _check_access and not await _check_access(conn):
        return False
    return time.time() < deadline


async def _send_saved(bot, conn, key, success_text):
    async with aiosqlite.connect(_DB) as db:
        async with db.execute("""
            SELECT m.id,m.file_path,s.expires_at,s.notice_sent
            FROM saved_media m JOIN saved_media_state s ON s.saved_id=m.id
            WHERE s.delivered=0 AND s.connection_id=? AND """ + _KEY,
            (conn["business_connection_id"], *key)) as cur:
            row = await cur.fetchone()
    if not row:
        _media_result(conn, "Медиа уже сохранено. Повторная отправка не требуется.")
        logger.info("Повторная отправка не требуется")
        return
    saved_id, file_path, deadline, notified = row
    if not await _allowed(conn, deadline):
        return
    path = Path(file_path)
    if (path.parent != _DIR or path.is_symlink() or not path.is_file()
            or os.path.getsize(path) <= 0):
        logger.error("Сохранённый файл недоступен id=%s", saved_id)
        await _notice(bot, conn, "❌ Локальная копия недоступна. Файл не отправлен.")
        return
    if not notified and await _notice(bot, conn, success_text):
        async with aiosqlite.connect(_DB) as db:
            await db.execute("UPDATE saved_media_state SET notice_sent=1 WHERE saved_id=?", (saved_id,))
            await db.commit()
    if not await _allowed(conn, deadline):
        return
    try:
        owner_chat_id = conn["user_chat_id"]
        logger.info("Отправка документа владельцу id=%s", saved_id)
        await bot.send_document(
            owner_chat_id,
            FSInputFile(file_path),
            protect_content=True,
            disable_notification=bool(conn.get("silent")),
        )
    except Exception as exc:
        _media_result(conn, "Файл скачан, отправка в личку не подтверждена.")
        logger.error("Ошибка отправки документа id=%s: %s", saved_id, _error(exc))
        await _notice(bot, conn, "⚠️ Файл скачан, но доставка не подтверждена. Ответь на исходное сообщение ещё раз для повтора.")
        return
    _media_result(conn, "Файл скачан и отправлен в личку.")
    logger.info("Документ отправлен владельцу id=%s", saved_id)
    async with aiosqlite.connect(_DB) as db:
        await db.execute("UPDATE saved_media_state SET delivered=1 WHERE saved_id=?", (saved_id,))
        await db.commit()


async def try_save_disappearing_media(message: Message, bot: Bot, conn: dict):
    """Только ответ владельца на доступное входящее медиа в этом же диалоге."""
    uid = conn["user_id"]
    cid = message.business_connection_id
    logger.info("DISC: старт uid=%s cid=%s is_owner=%s chat_type=%s",
                uid, cid, _is_owner_message(message, uid), message.chat.type)
    if (not _is_owner_message(message, uid) or not cid or message.chat.type != "private"
            or not conn.get("is_enabled", True) or cid != conn["business_connection_id"]):
        logger.info("DISC: отказ на входе")
        return
    reply = message.reply_to_message
    if (not reply or _is_owner_message(reply, uid)
            or reply.chat.id != message.chat.id
            or reply.business_connection_id not in (None, cid)
            or not reply.message_id):
        logger.info("DISC: отказ по reply (reply=%s)", reply is not None)
        return
    reply_date = reply.date
    if reply_date.tzinfo is None:
        reply_date = reply_date.replace(tzinfo=timezone.utc)
    deadline = int((reply_date + ARCHIVE_TTL).timestamp())
    if deadline <= time.time():
        _media_result(conn, "Срок хранения истёк или недоступна дата оригинала.")
        return
    file_id, media_kind = _extract_media_from_reply(reply)
    if not file_id:
        media_kind = next((k for k in _EXT if getattr(reply, k, None)), None)
        if not media_kind and reply.content_type != "unknown":
            return
        media_kind = media_kind or "неизвестно"
    sender = reply.from_user
    sender_id = sender.id if sender else None
    sender_name = sender.full_name if sender else (reply.chat.full_name or "Неизвестный автор")
    sender_username = sender.username if sender else reply.chat.username
    author = " ".join(sender_name.split())
    if sender_username:
        author += f" (@{sender_username})"
    dialog = " ".join((reply.chat.full_name or str(reply.chat.id)).split())
    sent = reply_date.astimezone(MSK).strftime("%d.%m.%Y %H:%M МСК")
    failure = f"❌ Не удалось скачать файл. Тип: {media_kind}. Отправитель: {author}. Время: {sent}."
    success = f"👀 Файл сохранён. Диалог: {dialog}. Автор: {author}. Тип: {media_kind}. Время: {sent}."
    key = uid, reply.chat.id, reply.message_id
    async with _locks.setdefault(key, asyncio.Lock()):
        try:
            if not await _allowed(conn, deadline):
                return
            if await is_media_already_saved(*key):
                logger.info("Медиа уже сохранено, проверяю только статус доставки")
                await _send_saved(bot, conn, key, success)
                return
            if not file_id:
                _media_result(conn, "Telegram передал ответ без доступного file_id.")
                logger.warning("В ответе недоступен file_id")
                await _notice(bot, conn, failure + " Telegram не передал файл в ответе.")
                return
            ext = _EXT.get(media_kind, ".bin")
            file_path = _DIR / (uuid4().hex + ext)
            alternatives = [p.file_id for p in reversed(reply.photo) if p.file_id and p.file_id != file_id] if media_kind == "photo" else []
            if not await _download(bot, file_id, media_kind, file_path, conn, alternatives):
                if await _allowed(conn, deadline):
                    await _notice(bot, conn, failure + "\n" + _last_result(conn))
                return
            saved_id = None
            try:
                if not await _allowed(conn, deadline):
                    return
                saved_id = await save_media_record(
                    *key, sender_id, sender_name, sender_username, media_kind, file_path,
                    connection_id=cid, expires_at=deadline)
            finally:
                if saved_id is None:
                    _remove(file_path)
            if saved_id is not None:
                await _send_saved(bot, conn, key, success)
        except Exception as exc:
            _media_result(conn, f"Ошибка обработки · {type(exc).__name__}")
            logger.error("Обработка медиа: %s", _error(exc, file_id))
            await _notice(bot, conn, "❌ Внутренняя ошибка. Проверь получение документа в личном чате с ботом.")


# ====================== База данных ======================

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
            CREATE TABLE IF NOT EXISTS banned_users (
                user_id INTEGER PRIMARY KEY,
                reason TEXT,
                banned_at TEXT NOT NULL,
                banned_by INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_subs_expires ON subscriptions(expires_at);

            CREATE TABLE IF NOT EXISTS charges (charge TEXT PRIMARY KEY, uid INTEGER, amount INTEGER);
            CREATE TABLE IF NOT EXISTS prefs (
                uid INTEGER PRIMARY KEY, enabled INTEGER DEFAULT 1, edits INTEGER DEFAULT 1,
                removed INTEGER DEFAULT 1, replies INTEGER DEFAULT 1, silent INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS archive (
                cid TEXT, peer INTEGER, mid INTEGER, deadline INTEGER, body BLOB,
                deleted INTEGER DEFAULT 0, replied INTEGER DEFAULT 0,
                PRIMARY KEY(cid,peer,mid));
            CREATE INDEX IF NOT EXISTS expiry ON archive(deadline);
            CREATE TABLE IF NOT EXISTS queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT, cid TEXT, peer INTEGER, mid INTEGER,
                event TEXT, body BLOB, due INTEGER DEFAULT 0, tries INTEGER DEFAULT 0,
                FOREIGN KEY(cid,peer,mid) REFERENCES archive(cid,peer,mid) ON DELETE CASCADE);
            CREATE INDEX IF NOT EXISTS queue_message ON queue(cid,peer,mid);
            CREATE TABLE IF NOT EXISTS theme (slot INTEGER PRIMARY KEY, emoji TEXT, icon TEXT);
        """)
        async with db.execute("PRAGMA table_info(connections)") as cur:
            conn_cols = {row[1] for row in await cur.fetchall()}
        if "rights_json" not in conn_cols:
            await db.execute("ALTER TABLE connections ADD COLUMN rights_json TEXT")
            logger.info("MIGRATION: connections.rights_json")

        await db.commit()
    await init_saved_media(DB_PATH, HOME / "saved_media", media_access)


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
    if referrer_id <= 0 or user_id == referrer_id:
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


async def add_subscription(user_id: int, delta: timedelta, payment=None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        if payment:
            result = await db.execute("INSERT OR IGNORE INTO charges VALUES(?,?,?)",
                                      (payment.telegram_payment_charge_id, user_id, payment.total_amount))
            if not result.rowcount:
                return None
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


def subscription_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=f"+{30 * data['months']} дн. · {data['stars']} ⭐", callback_data=f"buy_{key}")]
        for key, data in PRICES.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


MENU = [
    ("💬", "Связь с поддержкой", "💬📞☎🎧✉"),
    ("👥", "Пригласить друга", "👥🤝👋🎁"),
    ("🔗", "Подключение бота", "🔗🤖🔌🧩"),
    ("🔒", "Защита данных", "🔒🛡🔐🔑"),
    ("⭐", "Моя подписка", "⭐🌟💎👑"),
    ("🎛", "Настройки", "🎛⚙🔧🛠"),
    ("📊", "Состояние", "📊📈📋✅"),
    ("⚡", "Проверить", "⚡🚀🔎🔍"),
    ("🔄", "Продлить подписку", "🔄💫🗓⏳"),
]
auto_icons = {}
menu_icons = {}


async def load_icons(bot):
    try:
        stickers = await bot.get_forum_topic_icon_stickers(request_timeout=6)
        pool = {st.custom_emoji_id: (st.emoji or "").replace("\ufe0f", "")
                for st in stickers if st.custom_emoji_id and (st.is_animated or st.is_video)}
        for i, (_, _, matches) in enumerate(MENU):
            match = next((k for k, v in pool.items() if v and v in matches), None)
            if match:
                auto_icons[i] = match
                del pool[match]
        for i in range(len(MENU)):
            if pool and i not in auto_icons:
                auto_icons[i] = pool.popitem()[0]
    except Exception as exc:
        logger.warning("Значки Telegram: %s", type(exc).__name__)
    async with storage() as db:
        saved = await db.execute_fetchall("SELECT slot,icon FROM theme WHERE slot BETWEEN 10 AND 18")
        badge = await one(db, "SELECT icon FROM theme WHERE slot=1")
    for i in range(len(MENU)):
        auto_icons.setdefault(i, badge[0] if badge else "5368324170671202286")
    menu_icons.update(auto_icons)
    menu_icons.update({row[0] - 10: row[1] for row in saved})


def main_reply_keyboard(animated=True):
    buttons = []
    for i, (emoji, name, _) in enumerate(MENU):
        icon = menu_icons.get(i) if animated else None
        if icon:
            buttons.append(KeyboardButton(text=name, icon_custom_emoji_id=icon))
        else:
            buttons.append(KeyboardButton(text=f"{emoji} {name}"))
    return ReplyKeyboardMarkup(keyboard=[buttons[i:i + 2] for i in range(0, len(buttons), 2)],
                               resize_keyboard=True, is_persistent=True)


@router.message(Command("icons"))
async def configure_icons(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return
    ids = [e.custom_emoji_id for e in message.entities or [] if e.custom_emoji_id]
    args = message.text.split()
    if args[1:] == ["reset"]:
        async with storage() as db:
            await db.execute("DELETE FROM theme WHERE slot BETWEEN 10 AND 18")
        menu_icons.clear()
        menu_icons.update(auto_icons)
        return await welcome(message, "Стандартные значки восстановлены.")
    if len(args) < 2 or args[1] not in {str(n + 1) for n in range(len(MENU))} or len(ids) != 1:
        names = "\n".join(f"{n + 1}. {row[1]}" for n, row in enumerate(MENU))
        return await message.answer(f"Отправь /icons 4 и один анимированный Premium-эмодзи через пробел.\n\n{names}\n\n/icons reset — сброс.")
    index = int(args[1]) - 1
    stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=ids)
    if not stickers or not (stickers[0].is_animated or stickers[0].is_video):
        return await message.answer("Выбери анимированный эмодзи.")
    async with storage() as db:
        await db.execute("REPLACE INTO theme VALUES(?,?,?)", (index + 10, stickers[0].emoji or "✨", ids[0]))
    menu_icons[index] = ids[0]
    await welcome(message, f"Новый значок · {MENU[index][1]}. Другие пользователи увидят его после /start.")


cipher = None
flags = {"enabled": "Архив", "edits": "Правки", "removed": "Удаления",
         "replies": "Медиа по ответу", "silent": "Без звука"}
media_types = ("photo", "animation", "video", "video_note", "voice", "audio", "document", "sticker")


def prepare_storage():
    global cipher
    HOME.mkdir(parents=True, exist_ok=True)
    key = HOME / "archive.key"
    if not key.exists():
        with key.open("xb") as f:
            f.write(Fernet.generate_key())
    cipher = Fernet(key.read_bytes().strip())


def pack(data):
    return cipher.encrypt(json.dumps(data, ensure_ascii=False).encode())


def unpack(blob):
    return json.loads(cipher.decrypt(blob))


@asynccontextmanager
async def storage():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("PRAGMA secure_delete=ON")
        await db.execute("BEGIN IMMEDIATE")
        yield db
        await db.commit()


async def one(db, sql, args=()):
    async with db.execute(sql, args) as cur:
        return await cur.fetchone()


async def preferences(db, uid):
    await db.execute("INSERT OR IGNORE INTO prefs(uid) VALUES(?)", (uid,))
    return await one(db, "SELECT * FROM prefs WHERE uid=?", (uid,))


async def clear_owner(db, uid):
    for (cid,) in await db.execute_fetchall("SELECT business_connection_id FROM connections WHERE user_id=?", (uid,)):
        _media_results.pop(cid, None)
        _owner_events.pop(cid, None)
    await prune_saved_media(db, owner=uid)
    await db.execute("DELETE FROM archive WHERE cid IN (SELECT business_connection_id FROM connections WHERE user_id=?)", (uid,))


async def prune():
    for states in (_media_results, _owner_events):
        for cid, (ts, _) in list(states.items()):
            if ts + ARCHIVE_TTL.total_seconds() <= time.time():
                states.pop(cid, None)
    async with storage() as db:
        await prune_saved_media(db)
        inactive = await db.execute_fetchall("""
            SELECT DISTINCT s.connection_id FROM saved_media_state s
            JOIN saved_media m ON s.saved_id=m.id
            LEFT JOIN connections c ON c.business_connection_id=s.connection_id AND c.user_id=m.owner_user_id
            LEFT JOIN subscriptions u ON u.user_id=m.owner_user_id
            WHERE COALESCE(c.is_enabled,0)=0 OR m.owner_user_id IN (SELECT user_id FROM banned_users)
            OR (m.owner_user_id<>? AND COALESCE(u.expires_at,'')<=?)""", (ADMIN_ID, utcnow().isoformat()))
        for (cid,) in inactive:
            await prune_saved_media(db, connection=cid)
        await db.execute("DELETE FROM archive WHERE deadline<=?", (int(time.time()),))
        await db.execute("""DELETE FROM archive WHERE cid IN (
            SELECT business_connection_id FROM connections c LEFT JOIN subscriptions s ON c.user_id=s.user_id
            WHERE is_enabled=0 OR c.user_id IN (SELECT user_id FROM banned_users)
            OR (c.user_id<>? AND COALESCE(s.expires_at,'')<=?))""", (ADMIN_ID, utcnow().isoformat()))


def snapshot(m):
    kind = next((name for name in media_types if getattr(m, name, None)), None)
    media = getattr(m, kind) if kind else None
    if kind == "photo":
        media = media[-1]
    return {
        "author": m.from_user.full_name if m.from_user else "Unknown",
        "username": m.from_user.username if m.from_user else None,
        "alternates": [p.file_id for p in reversed(m.photo[:-1])] if kind == "photo" else [],
        "text": m.text or m.caption or "",
        "kind": kind or str(m.content_type).split(".")[-1].lower(),
        "file": media.file_id if media else None,
        "unique": media.file_unique_id if media else None,
    }


async def enqueue(db, key, event, text, media=()):
    parts = [{"text": text[i:i + 1900]} for i in range(0, len(text), 1900)]
    parts.extend({"kind": item["kind"], "file": item["file"], "alternates": item.get("alternates", [])}
                 for item in media if item and item["file"])
    await db.executemany("INSERT INTO queue(cid,peer,mid,event,body) VALUES(?,?,?,?,?)",
                         [(*key, event, pack(p)) for p in parts])


async def active_connection(bot, cid):
    if not cid:
        return None
    conn = await get_connection(cid)
    if not conn:
        async with storage() as db:
            if await one(db, "SELECT 1 FROM connections WHERE business_connection_id=?", (cid,)):
                return None
        bc = await bot.get_business_connection(business_connection_id=cid)
        if not bc.is_enabled or bc.id != cid:
            return None
        await save_connection(bc)
        conn = await get_connection(cid)
    uid = conn["user_id"]
    if await is_banned(uid) or not await has_active_subscription(uid):
        return None
    return conn


@router.business_connection()
async def connection(event: BusinessConnection, bot: Bot):
    await save_connection(event)
    async with storage() as db:
        if not event.is_enabled:
            _media_results.pop(event.id, None)
            _owner_events.pop(event.id, None)
            await db.execute("DELETE FROM archive WHERE cid=?", (event.id,))
        else:
            await db.execute("UPDATE connections SET is_enabled=0 WHERE user_id=? AND business_connection_id<>?",
                             (event.user.id, event.id))
    await prune()
    if await is_banned(event.user.id):
        return
    if not event.is_enabled:
        await send_photo_or_text(event.user_chat_id, bot, "bot_off", "🔌 Подключение отключено. Архив этого подключения очищен.")
    elif await has_active_subscription(event.user.id):
        await send_photo_or_text(event.user_chat_id, bot, "bot_on", "✅ Подключено. Проверь режим архива в /settings и доставку через /test.")
    else:
        await bot.send_message(event.user_chat_id, "Подключено. Для активации открой /start или /subscribe.")


def notice_header(data, sent):
    username = data.get("username")
    handle = f"@{username}" if username else "без username"
    name = " ".join(str(data.get("author") or "Unknown").split())
    return f"Автор: {name}\nПерсонаж: {handle}\nВремя: {format_msk(sent)} МСК"


def description(data):
    return data["text"] or "[" + data["kind"] + "]"


async def capture(m, bot, edited=False, conn=None):
    cid = m.business_connection_id
    conn = conn or await active_connection(bot, cid)
    if (not conn or not m.from_user or m.chat.type != "private" or getattr(m, "sender_business_bot", None)
            or m.from_user.id == conn["user_id"]):
        return
    uid = conn["user_id"]
    deadline = int((m.date + ARCHIVE_TTL).timestamp())
    if deadline <= time.time() or not m.message_id:
        return
    key = (cid, m.chat.id, m.message_id)
    data = snapshot(m)
    async with storage() as db:
        prefs = await preferences(db, uid)
        if not prefs["enabled"]:
            return
        old = await one(db, "SELECT * FROM archive WHERE cid=? AND peer=? AND mid=?", key)
        if old and (old["deleted"] or old["deadline"] <= time.time()):
            return
        if not old:
            await db.execute("INSERT INTO archive(cid,peer,mid,deadline,body) VALUES(?,?,?,?,?)",
                             (*key, deadline, pack(data)))
        header = notice_header(data, m.date)
        if edited:
            before = unpack(old["body"]) if old else None
            if before and (before["text"], before["unique"], before["kind"]) == (data["text"], data["unique"], data["kind"]):
                return
            await db.execute("UPDATE archive SET body=? WHERE cid=? AND peer=? AND mid=?", (pack(data), *key))
            if prefs["edits"]:
                previous = description(before) if before else "Исходная версия недоступна"
                changed = before and before["unique"] != data["unique"]
                body = f"✏️ Изменено\n\n{header}\n\nБыло\n{previous}\n\nСтало\n{description(data)}"
                if changed:
                    body += "\n\nВложения ниже в порядке «было → стало»."
                await enqueue(db, key, "edits", body, [before, data] if changed else [])


async def media_access(conn):
    uid = conn["user_id"]
    async with aiosqlite.connect(DB_PATH) as db:
        row = await one(db, """
            SELECT 1 FROM connections c
            JOIN prefs p ON p.uid=c.user_id
            LEFT JOIN subscriptions s ON s.user_id=c.user_id
            WHERE c.business_connection_id=? AND c.user_id=? AND c.user_chat_id=?
            AND c.is_enabled=1 AND p.enabled=1 AND p.replies=1
            AND c.user_id NOT IN (SELECT user_id FROM banned_users)
            AND (c.user_id=? OR s.expires_at>?)""",
            (conn["business_connection_id"], uid, conn["user_chat_id"], ADMIN_ID, utcnow().isoformat()))
    return bool(row)


@router.business_message()
async def on_business_message(message: Message, bot: Bot):
    conn = await active_connection(bot, message.business_connection_id)
    if not conn:
        logger.info("BM: нет активного подключения для %s", message.business_connection_id)
        return
    is_owner = _is_owner_message(message, conn["user_id"])
    if message.reply_to_message:
        logger.info("BM: ответ, is_owner=%s, from_user=%s, reply_from=%s",
                    is_owner,
                    message.from_user.id if message.from_user else None,
                    message.reply_to_message.from_user.id if message.reply_to_message.from_user else None)
    if is_owner:
        _owner_events[message.business_connection_id] = (time.time(), message.reply_to_message is not None)
        if message.reply_to_message:
            async with storage() as db:
                prefs = await preferences(db, conn["user_id"])
            logger.info("BM: prefs enabled=%s replies=%s", prefs["enabled"], prefs["replies"])
            if prefs["enabled"] and prefs["replies"]:
                conn["silent"] = bool(prefs["silent"])
                await try_save_disappearing_media(message, bot, conn)
        return
    await capture(message, bot, conn=conn)


@router.edited_business_message()
async def modification(message: Message, bot: Bot):
    await capture(message, bot, True)


@router.deleted_business_messages()
async def deletion(event: BusinessMessagesDeleted, bot: Bot):
    cid = event.business_connection_id
    conn = await active_connection(bot, cid)
    if not conn:
        return
    async with storage() as db:
        prefs = await preferences(db, conn["user_id"])
        for mid in event.message_ids:
            key = cid, event.chat.id, mid
            row = await one(db, "SELECT * FROM archive WHERE cid=? AND peer=? AND mid=? AND deleted=0", key)
            if not row or row["deadline"] <= time.time():
                continue
            await db.execute("UPDATE archive SET deleted=1 WHERE cid=? AND peer=? AND mid=?", key)
            if prefs["enabled"] and prefs["removed"]:
                data = unpack(row["body"])
                sent = datetime.fromtimestamp(row["deadline"], timezone.utc) - ARCHIVE_TTL
                body = f"🗑 Удалено\n\n{notice_header(data, sent)}\n\n{description(data)}"
                await enqueue(db, key, "removed", body, [data])


async def deliver(bot):
    async with storage() as db:
        item = await one(db, """SELECT q.*, a.deadline, c.user_id, c.user_chat_id, c.is_enabled
            FROM queue q JOIN archive a USING(cid,peer,mid)
            JOIN connections c ON c.business_connection_id=q.cid
            WHERE q.event<>'replies' AND q.due<=? AND NOT EXISTS(SELECT 1 FROM queue x WHERE x.cid=q.cid AND x.event<>'replies' AND x.id<q.id)
            ORDER BY q.id LIMIT 1""", (int(time.time()),))
        if not item:
            return False
        uid = item["user_id"]
        prefs = await preferences(db, uid)
    retry = 0
    replacement = None
    payload = None
    try:
        if (item["is_enabled"] and prefs["enabled"] and prefs[item["event"]]
                and not await is_banned(uid) and await has_active_subscription(uid)
                and item["deadline"] > time.time()):
            payload = unpack(item["body"])
            opts = dict(chat_id=item["user_chat_id"], protect_content=True,
                        disable_notification=bool(prefs["silent"]), request_timeout=15)
            if "text" in payload:
                await bot.send_message(text=payload["text"], disable_web_page_preview=True, **opts)
            else:
                kind = payload["kind"]
                if kind in media_types:
                    await getattr(bot, "send_" + kind)(**opts, **{kind: payload["file"]})
    except TelegramRetryAfter as exc:
        retry = exc.retry_after + 1
    except TelegramBadRequest as exc:
        if (payload and payload.get("kind") == "photo" and payload.get("alternates")
                and any(t in str(exc).lower() for t in ("file_id", "file identifier", "file reference", "file_reference", "wrong remote file"))):
            payload["file"] = payload["alternates"].pop(0)
            replacement = pack(payload)
        elif payload and "file" in payload:
            replacement = pack({"text": "📎 Telegram больше не предоставляет доступ к этому вложению."})
        else:
            logger.warning("Telegram отклонил текст уведомления")
    except (TelegramForbiddenError, InvalidToken) as exc:
        logger.warning("Доставка невозможна: %s", type(exc).__name__)
    except Exception as exc:
        logger.warning("Повтор доставки: %s", type(exc).__name__)
        retry = min(300, 2 ** min(9, item["tries"] + 1))
    async with storage() as db:
        if retry:
            await db.execute("UPDATE queue SET due=?, tries=tries+1 WHERE id=?", (int(time.time()) + retry, item["id"]))
        elif replacement:
            await db.execute("UPDATE queue SET body=? WHERE id=?", (replacement, item["id"]))
        else:
            await db.execute("DELETE FROM queue WHERE id=?", (item["id"],))
    return True


async def background(bot):
    while True:
        try:
            busy = await deliver(bot)
            await asyncio.sleep(0.1 if busy else 0.8)
        except Exception as exc:
            logger.error("Очередь: %s", type(exc).__name__)
            await asyncio.sleep(2)


async def cleaning():
    while True:
        try:
            await prune()
        except Exception as exc:
            logger.error("Очистка: %s", type(exc).__name__)
        await asyncio.sleep(5)


async def welcome(message, text):
    async with storage() as db:
        theme = await one(db, "SELECT emoji,icon FROM theme WHERE slot=1")
    emoji, icon = tuple(theme) if theme else ("👍", "5368324170671202286")
    badge = f'<tg-emoji emoji-id="{icon}">{escape(emoji)}</tg-emoji>'
    opts = dict(reply_markup=main_reply_keyboard(), parse_mode="HTML")
    try:
        await message.answer(f"{badge} {text}", **opts)
    except TelegramBadRequest as exc:
        logger.warning("Оформление отклонено: %s", type(exc).__name__)
        await message.answer(f"✨ {text}", reply_markup=main_reply_keyboard(False), parse_mode="HTML")


@router.message(Command("emoji"))
async def choose_emoji(message: Message, bot: Bot):
    if message.from_user.id != ADMIN_ID:
        return
    for entity in message.entities or []:
        if entity.custom_emoji_id:
            stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=[entity.custom_emoji_id])
            if stickers and (stickers[0].is_animated or stickers[0].is_video):
                async with storage() as db:
                    await db.execute("REPLACE INTO theme VALUES(1,?,?)",
                                     (stickers[0].emoji or "✨", entity.custom_emoji_id))
                return await welcome(message, "<b>Анимация обновлена</b>")
    await message.answer("Напиши /emoji и добавь через пробел анимированный эмодзи из Premium.")


async def panel(message, uid, edit=False):
    async with storage() as db:
        prefs = await preferences(db, uid)
        counts = await one(db, """SELECT COUNT(*),SUM(deleted),MIN(deadline)
            FROM archive a JOIN connections c ON a.cid=c.business_connection_id
            WHERE c.user_id=? AND deadline>?""", (uid, time.time()))
        media = await one(db, """SELECT COUNT(*),MIN(s.expires_at) FROM saved_media m
            JOIN saved_media_state s ON m.id=s.saved_id WHERE m.owner_user_id=? AND s.expires_at>?""",
            (uid, time.time()))
        pending = await one(db, """SELECT COUNT(*) FROM queue q JOIN connections c
            ON q.cid=c.business_connection_id WHERE c.user_id=? AND q.event<>'replies'""", (uid,))
    rows = [[InlineKeyboardButton(text=("🟢 " if prefs[k] else "⚪ ") + label, callback_data="opt:" + k)]
            for k, label in flags.items()]
    rows.append([InlineKeyboardButton(text="Очистить архив", callback_data="opt:confirm")])
    earliest = min((t for t in (counts[2], media[1]) if t), default=None)
    expiry = format_msk(datetime.fromtimestamp(earliest, timezone.utc)) + " МСК" if earliest else "—"
    body = (f"🎛 Dialog Fant · 24 часа\n\nВ архиве  {counts[0]}   ·   Удалено  {counts[1] or 0}\n"
            f"Файлов на диске  {media[0]}   ·   В очереди  {pending[0]}\nБлижайшая очистка  {expiry}\n\n"
            "Отключение архива стирает копии и очередь. Уже отправленные сообщения остаются в личке.")
    await (message.edit_text if edit else message.answer)(body, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(Command("settings"))
@router.message(F.text.in_({"🎛 Настройки", "Настройки"}))
async def settings(message: Message):
    await panel(message, message.from_user.id)


@router.callback_query(F.data.startswith("opt:"))
async def toggle(callback: CallbackQuery):
    uid = callback.from_user.id
    action = callback.data[4:]
    if not callback.message or callback.message.chat.id != uid:
        return await callback.answer()
    if action == "confirm":
        await callback.answer()
        return await callback.message.edit_text(
            "Стереть копии и очередь без возможности восстановления?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Стереть", callback_data="opt:clear"),
                InlineKeyboardButton(text="Отмена", callback_data="opt:back"),
            ]]))
    async with storage() as db:
        prefs = await preferences(db, uid)
        if action in flags:
            await db.execute(f"UPDATE prefs SET {action}=1-{action} WHERE uid=?", (uid,))
            if prefs[action] and action != "silent":
                await db.execute("""DELETE FROM queue WHERE event=? AND cid IN
                    (SELECT business_connection_id FROM connections WHERE user_id=?)""", (action, uid))
        if action == "clear" or (action == "enabled" and prefs["enabled"]):
            await clear_owner(db, uid)
    await callback.answer("Архив очищен" if action == "clear" else None)
    await panel(callback.message, uid, True)


@router.message(Command("test"))
@router.message(F.text.in_({"⚡ Проверить", "Проверить"}))
async def diagnostics(message: Message, bot: Bot):
    uid = message.from_user.id
    conn = await get_connection_by_user(uid)
    state = "нет · открой «Автоматизация чатов»"
    if conn:
        try:
            current = await bot.get_business_connection(business_connection_id=conn["business_connection_id"])
            await save_connection(current)
            state = "активно" if current.is_enabled else "отключено"
            await prune()
        except Exception as exc:
            logger.warning("Проверка подключения: %s", type(exc).__name__)
            state = "не удалось проверить через Telegram"
    sub = await has_active_subscription(uid) and not await is_banned(uid)
    async with storage() as db:
        prefs = await preferences(db, uid)
    event = _owner_events.get(conn["business_connection_id"]) if conn else None
    outcome = "пока не получено после запуска"
    if event:
        stamp = datetime.fromtimestamp(event[0], MSK).strftime("%H:%M:%S")
        outcome = stamp + (" МСК · с ответом" if event[1] else " МСК · без поля reply_to_message")
    await welcome(message, f"<b>Проверка доставки</b>\n\nЛичные сообщения работают ✅\n"
                  f"Подключение · {state}\nДоступ · {'есть' if sub else 'нет'}\n"
                  f"Архив · {'включён' if prefs['enabled'] else 'выключен'}\n\n"
                  f"Медиа по ответу · {'включено' if prefs['replies'] else 'выключено'}\n"
                  f"Последнее исходящее · {outcome}\n"
                  f"Последняя попытка · {escape(_last_result(conn))}")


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
                except Exception as exc:
                    logger.warning("Не удалось выполнить действие в %s: %s", __name__, type(exc).__name__)
        except ValueError as exc:
            logger.warning("Не удалось выполнить действие в %s: %s", __name__, type(exc).__name__)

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

    text = f"<b>Dialog Fant</b>\n\n{status}\n\nВыбери действие в меню ниже 👇"
    if user_id == ADMIN_ID:
        text += "\n/emoji — выбрать анимацию\n/icons — значки кнопок"
        text += "\n\n/admin — админ-панель"

    text += "\n\n⏳ Входящие хранятся до 24 часов. Предупреди собеседников и получи их согласие перед подключением.\n/test · проверка   /settings · архив"
    await welcome(message, text)


@router.message(F.text.in_({"📊 Состояние", "Состояние"}))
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


@router.message(F.text.in_({"🔄 Продлить подписку", "Продлить подписку"}))
@router.message(Command("renew", "subscribe"))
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
        text = (f"🔄 <b>Продлить подписку</b>\n\nОплачено до {sub} МСК.\n"
                "Новый срок прибавится к текущему. Оставшиеся дни сохранятся.\n\n"
                "Выбери срок. Оплата разовая, без автосписаний.")

    await message.answer(text, reply_markup=subscription_keyboard(), parse_mode="HTML")


# ====================== Кнопки меню ======================

@router.message(Command("paysupport"))
@router.message(F.text.in_({"💬 Связь с поддержкой", "Связь с поддержкой"}))
async def menu_support(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    text = (
        f"💬 <b>Связь с поддержкой</b>\n\n"
        f"Напиши нам: @{SUPPORT_USERNAME}\n\n"
        f"Отвечаем в течение 24 часов."
    )
    await send_photo_or_text(message, bot, "support", text)


@router.message(F.text.in_({"👥 Пригласить друга", "Пригласить друга"}))
async def menu_invite(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    username = await get_bot_username(bot)
    ref_link = f"https://t.me/{username}?start=ref_{message.from_user.id}"

    share_url = (
        "https://t.me/share/url?"
        f"url={ref_link}&text=Попробуй%20Dialog%20Fant%20—%20бот%20для%20уведомлений%20об%20удалённых%20и%20изменённых%20сообщениях"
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


@router.message(F.text.in_({"🔗 Подключение бота", "Подключение бота"}))
async def menu_connect(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    caption = (
        "1. Открой настройки профиля Telegram.\n"
        "2. Найди «Автоматизация чатов» (Telegram Business).\n"
        "3. Добавь бота, выбери нужные диалоги и подтверди подключение.\n\n"
        "Там же можно исключить диалог или остановить бота.\n\n"
        "📷 Ответь на входящее медиа, чтобы получить файл в личке. "
        "Работает с доступными боту файлами. Проверить подключение — /test."
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Скопировать имя бота", callback_data="copy_bot_username")]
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
    except Exception as exc:
        logger.warning("Не удалось выполнить действие в %s: %s", __name__, type(exc).__name__)


@router.message(F.text.in_({"🔒 Защита данных", "Защита данных"}))
async def menu_privacy(message: Message, bot: Bot):
    if await is_banned(message.from_user.id):
        return
    text = (
        "🔒 <b>Твои данные</b>\n\n"
        "В выбранных чатах сохраняю входящий текст, подписи и ссылки на медиа на 24 часа "
        "с момента отправки. Правки срок не продлевают. Предупреди собеседников и получи их согласие.\n\n"
        "Ответ на фото, видео, кружок, голосовое, анимацию или документ сохраняет доступный файл "
        "на компьютере бота без шифрования до конца тех же 24 часов. Это касается и обычных файлов. "
        "Копии в личке остаются в Telegram. "
        "Настройки и досрочная очистка — /settings. Отключение стирает локальный архив."
    )
    await send_photo_or_text(message, bot, "privacy", text)


@router.message(F.text.in_({"⭐ Моя подписка", "Моя подписка"}))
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
            + ("\n\nПродлить без потери оставшихся дней 👇" if user_id != ADMIN_ID else "")
        )
        await send_photo_or_text(message, bot, "subscription", text,
                                 reply_markup=subscription_keyboard() if user_id != ADMIN_ID else None)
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

    plan = callback.data.removeprefix("buy_")
    if plan not in PRICES:
        await callback.answer("Неверный тариф")
        return

    data = PRICES[plan]
    prices = [LabeledPrice(label=data["title"], amount=data["stars"])]

    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=f"Подписка Dialog Fant — {data['title']}",
        description=f"Доступ на {30 * data['months']} дней. Разовая оплата.",
        payload=f"sub_{plan}_{callback.from_user.id}",
        provider_token="",
        currency="XTR",
        prices=prices,
    )
    await callback.answer()


def valid_plan(uid, payment):
    for plan, data in PRICES.items():
        if (payment.invoice_payload == f"sub_{plan}_{uid}" and payment.currency == "XTR"
                and payment.total_amount == data["stars"]):
            return plan


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, bot: Bot):
    uid = query.from_user.id
    ok = bool(valid_plan(uid, query)) and not await is_banned(uid)
    await bot.answer_pre_checkout_query(query.id, ok=ok, error_message=None if ok else "Обнови счёт через /subscribe")


@router.message(F.successful_payment)
async def successful_payment(message: Message):
    user_id = message.from_user.id
    payment = message.successful_payment
    plan = valid_plan(user_id, payment)
    if not plan:
        await message.answer("Не удалось сверить платёж. Обратись в /paysupport")
        return
    expires = await add_subscription(user_id, timedelta(days=30 * PRICES[plan]["months"]), payment)
    if not expires:
        return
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
    except Exception as exc:
        logger.warning("Не удалось выполнить действие в %s: %s", __name__, type(exc).__name__)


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
            saved_photos_count = (await c.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM banned_users") as c:
            banned_count = (await c.fetchone())[0]

    text = (
        f"🛠 <b>Админ-панель</b>\n\n"
        f"Всего подписок: {total_subs}\n"
        f"Активных подписок: {active_subs}\n"
        f"Активных подключений: {active_conns}\n"
        f"Использовано пробных: {trials_used}\n"
        f"Рефералов: {total_refs}\n"
        f"Сохранённых медиа: {saved_photos_count}\n"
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
            f"❌ Не нашёл пользователя <b>{escape(identifier)}</b>\n"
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
        await message.answer(f"❌ Не нашёл пользователя <b>{escape(identifier)}</b>", parse_mode="HTML")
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
        await message.answer(f"❌ Не нашёл пользователя <b>{escape(identifier)}</b>", parse_mode="HTML")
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
        f"Имя: {escape(full_name)}\n"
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
        await message.answer(f"❌ Не нашёл пользователя <b>{escape(identifier)}</b>", parse_mode="HTML")
        return

    if user_id == ADMIN_ID:
        await message.answer("❌ Нельзя забанить админа.")
        return

    await ban_user(user_id, reason, message.from_user.id)
    await message.answer(
        f"⛔ <b>Пользователь забанен</b>\n\n"
        f"ID: <code>{user_id}</code>\n"
        f"Причина: {escape(reason)}",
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
        await message.answer(f"❌ Не нашёл пользователя <b>{escape(identifier)}</b>", parse_mode="HTML")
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
            f"Причина: {escape(b['reason'] or '—')}\n"
            f"Дата: {dt}"
        )
    await message.answer("\n\n".join(lines), parse_mode="HTML")


# ====================== Fallback ======================

@router.message(F.text.in_({"🔌 Подключить", "Подключить"}))
async def menu_connect_old(message: Message, bot: Bot):
    await menu_connect(message, bot)


@router.callback_query()
async def fallback_callback(callback: CallbackQuery):
    try:
        await callback.answer("Кнопка устарела. Открой меню заново.", show_alert=False)
    except Exception as exc:
        logger.warning("Не удалось выполнить действие в %s: %s", __name__, type(exc).__name__)


@router.message()
async def fallback_message(message: Message):
    if message.chat.type in ("group", "supergroup"):
        return
    if await is_banned(message.from_user.id):
        return
    try:
        await welcome(message, "Выбери действие в меню ниже 👇")
    except Exception as e:
        logger.error(f"FALLBACK: {e}")


async def main():
    if not re.fullmatch(r"\d+:[\w-]{20,}", BOT_TOKEN):
        raise SystemExit("Укажи токен в начале FantBot.py из @BotFather или задай BOT_TOKEN.")
    prepare_storage()
    await init_db()
    dp = Dispatcher()
    dp.include_router(router)
    async with Bot(token=BOT_TOKEN) as bot:
        me = await bot.get_me()
        async with storage() as db:
            await db.execute("CREATE TABLE IF NOT EXISTS instance (bot_id INTEGER PRIMARY KEY)")
            bound = await one(db, "SELECT bot_id FROM instance")
            if bound and bound[0] != me.id:
                raise SystemExit("В этом хранилище уже есть данные другого бота. Выбери отдельную папку HOME.")
            await db.execute("INSERT OR IGNORE INTO instance VALUES(?)", (me.id,))
            connections = await db.execute_fetchall("SELECT business_connection_id FROM connections WHERE is_enabled=1")
        for (cid,) in connections:
            try:
                current = await bot.get_business_connection(business_connection_id=cid)
            except TelegramBadRequest as exc:
                logger.warning("Подключение недоступно: %s", type(exc).__name__)
                async with storage() as db:
                    await db.execute("UPDATE connections SET is_enabled=0 WHERE business_connection_id=?", (cid,))
            else:
                await save_connection(current)
        await prune()
        await load_icons(bot)
        await bot.delete_webhook(drop_pending_updates=True)
        try:
            commands = {
                "start": "Главная",
                "test": "Проверка доставки",
                "settings": "Архив и уведомления",
                "status": "Статус подписки",
                "subscribe": "Тарифы",
                "renew": "Продлить подписку",
                "paysupport": "Помощь с оплатой",
            }
            await bot.set_my_commands([BotCommand(command=k, description=v) for k, v in commands.items()])
        except Exception as exc:
            logger.warning("Меню команд: %s", type(exc).__name__)
        logger.info("Запущен @%s (id=%s). Ожидание обновлений...", me.username, me.id)
        workers = [asyncio.create_task(background(bot)), asyncio.create_task(cleaning())]
        try:
            await dp.start_polling(
                bot,
                allowed_updates=dp.resolve_used_update_types(),
                handle_as_tasks=False,
                close_bot_session=False,
            )
        except TelegramConflictError:
            logger.error("Другой экземпляр бота уже запущен и получает обновления! "
                         "Закрой старое окно терминала или останови процесс python.exe и запусти снова.")
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Бот остановлен")