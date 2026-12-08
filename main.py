import os
import re
import io
import html
import time
import asyncio
import logging
import sqlite3
from contextlib import contextmanager
import threading
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pymupdf
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ============================================================
# MangaUz AI V2 — no credits / daily usage limit only
# ============================================================

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
DB_PATH = os.getenv("DB_PATH", "mangauz.sqlite3").strip()
PORT = int(os.getenv("PORT", "10000"))

DEFAULT_DAILY_LIMIT = int(os.getenv("DAILY_LIMIT", "5"))
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))
MAX_PDF_PAGES = int(os.getenv("MAX_PDF_PAGES", "30"))
MAX_TEXT_CHARS = int(os.getenv("MAX_TEXT_CHARS", "120000"))
MAX_IMAGE_BYTES = MAX_UPLOAD_MB * 1024 * 1024

ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}

TIMEZONE = ZoneInfo("Asia/Tashkent")
LANGUAGES = ["O'zbekcha", "Русский", "English", "한국어", "日本語", "中文"]

CHANNEL_ID = os.getenv("REQUIRED_CHANNEL_ID", "").strip()
CHANNEL_TITLE = os.getenv("REQUIRED_CHANNEL_TITLE", "MangaUz AI kanali").strip()
CHANNEL_URL = os.getenv("REQUIRED_CHANNEL_URL", "").strip()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("mangauz")

# One active translation per user prevents duplicate simultaneous jobs.
USER_LOCKS: dict[int, asyncio.Lock] = {}


def now_local() -> datetime:
    return datetime.now(TIMEZONE)


def today_string() -> str:
    return now_local().date().isoformat()


# --------------------------- Database ---------------------------

@contextmanager
def get_db():
    """Open a short-lived SQLite connection and always close it."""
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db() -> None:
    with get_db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                language TEXT NOT NULL DEFAULT 'O''zbekcha',
                used_today INTEGER NOT NULL DEFAULT 0,
                usage_day TEXT NOT NULL DEFAULT '',
                joined_at TEXT NOT NULL DEFAULT ''
            )
        """)
        # Migrate databases created by the previous MangaUz AI version.
        columns = {
            row["name"]
            for row in con.execute("PRAGMA table_info(users)").fetchall()
        }
        if "used_today" not in columns:
            con.execute(
                "ALTER TABLE users ADD COLUMN used_today INTEGER NOT NULL DEFAULT 0"
            )
            if "used" in columns:
                con.execute("UPDATE users SET used_today=used")
        if "usage_day" not in columns:
            con.execute(
                "ALTER TABLE users ADD COLUMN usage_day TEXT NOT NULL DEFAULT ''"
            )
            if "day" in columns:
                con.execute("UPDATE users SET usage_day=day")
        if "joined_at" not in columns:
            con.execute(
                "ALTER TABLE users ADD COLUMN joined_at TEXT NOT NULL DEFAULT ''"
            )

        con.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                file_name TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        con.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('daily_limit', ?)",
            (str(DEFAULT_DAILY_LIMIT),),
        )
def get_daily_limit() -> int:
    with get_db() as con:
        row = con.execute(
            "SELECT value FROM settings WHERE key='daily_limit'"
        ).fetchone()
    return max(0, int(row["value"])) if row else DEFAULT_DAILY_LIMIT


def set_daily_limit(value: int) -> None:
    with get_db() as con:
        con.execute(
            "INSERT INTO settings(key, value) VALUES('daily_limit', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(max(0, value)),),
        )


def ensure_user(user_id: int) -> sqlite3.Row:
    today = today_string()
    with get_db() as con:
        con.execute(
            """
            INSERT OR IGNORE INTO users(user_id, usage_day, joined_at)
            VALUES (?, ?, ?)
            """,
            (user_id, today, now_local().isoformat(timespec="seconds")),
        )
        con.execute(
            """
            UPDATE users
            SET used_today=0, usage_day=?
            WHERE user_id=? AND usage_day<>?
            """,
            (today, user_id, today),
        )
        row = con.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)
        ).fetchone()
    return row


def set_user_language(user_id: int, language: str) -> None:
    with get_db() as con:
        con.execute(
            "UPDATE users SET language=? WHERE user_id=?",
            (language, user_id),
        )


def reserve_daily_use(user_id: int) -> tuple[bool, int, int]:
    """Atomically reserve one daily use. Returns (allowed, used, limit)."""
    ensure_user(user_id)
    today = today_string()
    limit = get_daily_limit()

    with get_db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT used_today, usage_day FROM users WHERE user_id=?",
            (user_id,),
        ).fetchone()

        used = int(row["used_today"])
        if row["usage_day"] != today:
            used = 0
            con.execute(
                "UPDATE users SET used_today=0, usage_day=? WHERE user_id=?",
                (today, user_id),
            )

        if used >= limit:
            con.commit()
            return False, used, limit

        used += 1
        con.execute(
            "UPDATE users SET used_today=?, usage_day=? WHERE user_id=?",
            (used, today, user_id),
        )
        con.commit()
        return True, used, limit


def refund_daily_use(user_id: int) -> None:
    """Refund a reserved use if translation failed."""
    today = today_string()
    with get_db() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            """
            UPDATE users
            SET used_today=CASE WHEN used_today>0 THEN used_today-1 ELSE 0 END
            WHERE user_id=? AND usage_day=?
            """,
            (user_id, today),
        )
        con.commit()


def save_history(user_id: int, kind: str, file_name: str, language: str) -> None:
    with get_db() as con:
        con.execute(
            """
            INSERT INTO history(user_id, kind, file_name, language, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                kind,
                file_name[:200],
                language,
                now_local().isoformat(timespec="seconds"),
            ),
        )


def user_history(user_id: int, limit: int = 10) -> list[sqlite3.Row]:
    with get_db() as con:
        return con.execute(
            """
            SELECT kind, file_name, language, created_at
            FROM history WHERE user_id=?
            ORDER BY id DESC LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()


def admin_stats() -> tuple[int, int, int]:
    today = today_string()
    with get_db() as con:
        users = con.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        active = con.execute(
            "SELECT COUNT(*) AS n FROM users WHERE usage_day=? AND used_today>0",
            (today,),
        ).fetchone()["n"]
        translations = con.execute(
            "SELECT COUNT(*) AS n FROM history WHERE substr(created_at,1,10)=?",
            (today,),
        ).fetchone()["n"]
    return int(users), int(active), int(translations)
def all_user_ids() -> list[int]:
    with get_db() as con:
        rows = con.execute("SELECT user_id FROM users").fetchall()
    return [int(row["user_id"]) for row in rows]


# --------------------------- Health server ---------------------------

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"MangaUz AI V2 is running")

    def log_message(self, fmt, *args):
        return


def start_health_server() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health server started on port %s", PORT)


# --------------------------- Telegram UI ---------------------------

def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Tarjima boshlash", callback_data="translate")],
        [
            InlineKeyboardButton("🌐 Tilni tanlash", callback_data="language"),
            InlineKeyboardButton("📊 Hisobim", callback_data="account"),
        ],
        [
            InlineKeyboardButton("🕘 Tarjimalar tarixi", callback_data="history"),
            InlineKeyboardButton("ℹ️ Yordam", callback_data="help"),
        ],
    ])


def subscription_keyboard() -> InlineKeyboardMarkup:
    rows = []
    if CHANNEL_URL:
        rows.append([InlineKeyboardButton(f"📢 {CHANNEL_TITLE}", url=CHANNEL_URL)])
    rows.append([InlineKeyboardButton("✅ Tekshirish", callback_data="check_sub")])
    return InlineKeyboardMarkup(rows)


async def is_subscribed(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    if not CHANNEL_ID:
        return True
    try:
        member = await context.bot.get_chat_member(CHANNEL_ID, user_id)
        return member.status not in ("left", "kicked")
    except Exception:
        log.exception("Subscription check failed")
        return False


async def ask_subscription(message) -> None:
    await message.reply_text(
        "🔒 Botdan foydalanish uchun avval kanalga obuna bo‘ling, "
        "so‘ng «Tekshirish» tugmasini bosing.",
        reply_markup=subscription_keyboard(),
    )


async def send_home(message, user_id: int) -> None:
    ensure_user(user_id)
    await message.reply_text(
        "✨ <b>MangaUz AI</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Manga, manhwa rasmlari va PDF hujjatlarni AI yordamida tarjima qiling.\n\n"
        "🖼 Rasm yuboring — matnlarni tartib bilan tarjima qilaman.\n"
        "📄 PDF yuboring — tarjima qilingan PDF tayyorlayman.\n\n"
        "Quyidagi menyudan foydalaning:",
        parse_mode="HTML",
        reply_markup=main_keyboard(),
    )


# --------------------------- Gemini API ---------------------------

async def gemini_request(parts: list[dict], prompt: str) -> str:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY .env faylida sozlanmagan.")

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )
    payload = {
        "contents": [{
            "role": "user",
            "parts": [{"text": prompt}, *parts],
        }],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
        },
    }

    timeout = httpx.Timeout(180.0, connect=20.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(3):
            response = await client.post(
                url,
                headers={"x-goog-api-key": GEMINI_API_KEY},
                json=payload,
            )

            if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                await asyncio.sleep(2 ** attempt)
                continue

            if response.is_error:
                detail = response.text[:1000]
                log.error("Gemini API error %s: %s", response.status_code, detail)
                raise RuntimeError(
                    f"Gemini API xatosi: HTTP {response.status_code}"
                )

            data = response.json()
            candidates = data.get("candidates") or []
            if not candidates:
                feedback = data.get("promptFeedback", {})
                raise RuntimeError(
                    "Gemini tarjima uchun javob qaytarmadi. "
                    f"Holat: {feedback.get('blockReason', 'noma’lum')}"
                )

            content = candidates[0].get("content", {})
            response_parts = content.get("parts") or []
            text_result = "\n".join(
                item.get("text", "")
                for item in response_parts
                if item.get("text")
            ).strip()

            if not text_result:
                raise RuntimeError("Gemini bo‘sh javob qaytardi.")
            return text_result

    raise RuntimeError("Gemini API vaqtincha ishlamayapti.")


async def translate_image(data: bytes, mime_type: str, language: str) -> str:
    import base64

    encoded = base64.b64encode(data).decode("ascii")
    prompt = (
        f"Translate all readable dialogue and sound effects in this manga/manhwa "
        f"image into {language}. Preserve panel and speech-bubble reading order. "
        "Return only the translation, grouped by panel or bubble. "
        "Do not describe the artwork. Mark unreadable text as [noaniq]."
    )
    return await gemini_request(
        [{"inline_data": {"mime_type": mime_type, "data": encoded}}],
        prompt,
    )


async def translate_text_chunk(text: str, language: str) -> str:
    prompt = (
        f"Translate the following document text into {language}. "
        "Preserve headings, paragraph order, lists, names, numbers and meaning. "
        "Do not summarize or omit content. Return only the translation:\n\n"
        f"{text}"
    )
    return await gemini_request([], prompt)


def split_text(text: str, max_chars: int = 8000) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks = []
    while len(text) > max_chars:
        cut = text.rfind("\n", 0, max_chars)
        if cut < max_chars // 2:
            cut = text.rfind(" ", 0, max_chars)
        if cut < max_chars // 2:
            cut = max_chars
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks


async def translate_long_text(text: str, language: str) -> str:
    chunks = split_text(text)
    translated = []
    for index, chunk in enumerate(chunks, start=1):
        result = await translate_text_chunk(chunk, language)
        translated.append(result)
    return "\n\n".join(translated)


 # --------------------------- PDF processing ---------------------------

def find_unicode_font() -> str | None:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for candidate in candidates:
        if Path(candidate).exists():
            return candidate
    return None


def create_translation_pdf(text: str, output_path: Path) -> None:
    """Create a multi-page PDF; split text instead of clipping it."""
    document = pymupdf.open()
    font_path = find_unicode_font()
    font_name = "mangafont"

    # Approximate line wrapping, then paginate safely.
    max_chars_per_line = 92
    lines = []
    for paragraph in text.splitlines():
        if not paragraph.strip():
            lines.append("")
            continue
        words = paragraph.split()
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if len(candidate) > max_chars_per_line and current:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)

    if not lines:
        lines = ["Tarjima matni topilmadi."]

    lines_per_page = 48
    for start in range(0, len(lines), lines_per_page):
        page = document.new_page(width=595, height=842)
        block = "\n".join(lines[start:start + lines_per_page])
        if font_path:
            page.insert_font(fontname=font_name, fontfile=font_path)
            page.insert_textbox(
                pymupdf.Rect(42, 42, 553, 800),
                block,
                fontname=font_name,
                fontsize=9,
                lineheight=1.35,
            )
        else:
            page.insert_textbox(
                pymupdf.Rect(42, 42, 553, 800),
                block,
                fontname="helv",
                fontsize=9,
                lineheight=1.35,
            )

    document.save(output_path, garbage=4, deflate=True)
    document.close()


async def extract_pdf_text(pdf_path: Path, language: str) -> tuple[str, bool]:
    """Return translated text and whether OCR was used."""
    pdf = pymupdf.open(pdf_path)
    try:
        if pdf.page_count > MAX_PDF_PAGES:
            raise ValueError(
                f"PDF juda katta: {pdf.page_count} sahifa. "
                f"Maksimal limit: {MAX_PDF_PAGES} sahifa."
            )

        page_texts = [page.get_text("text").strip() for page in pdf]
        combined = "\n\n".join(
            f"[{index + 1}-sahifa]\n{text}"
            for index, text in enumerate(page_texts)
            if text
        )

        # If text exists, translate extracted document text in chunks.
        if len(combined.strip()) >= 30:
            if len(combined) > MAX_TEXT_CHARS:
                raise ValueError(
                    f"PDF matni juda uzun. Maksimal hajm {MAX_TEXT_CHARS} belgi."
                )
            return await translate_long_text(combined, language), False

        # Scanned PDF: render pages and use Gemini vision page by page.
        translated_pages = []
        for index, page in enumerate(pdf):
            pix = page.get_pixmap(
                matrix=pymupdf.Matrix(1.5, 1.5),
                alpha=False,
            )
            image_bytes = pix.tobytes("jpeg")
            result = await translate_image(
                image_bytes, "image/jpeg", language
            )
            translated_pages.append(f"[{index + 1}-sahifa]\n{result}")
        return "\n\n".join(translated_pages), True
    finally:
        pdf.close()


# --------------------------- User commands ---------------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not await is_subscribed(context, user_id):
        await ask_subscription(update.message)
        return
    await send_home(update.message, user_id)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "📘 <b>MangaUz AI yordam</b>\n\n"
        "1. Tarjima tilini tanlang.\n"
        "2. Manga rasmini yoki PDF faylni yuboring.\n"
        "3. Tarjima tayyor bo‘lishini kuting.\n\n"
        f"Kunlik bepul limit: <b>{get_daily_limit()} ta</b> tarjima.\n"
        "Limit har kuni Toshkent vaqti bilan yangilanadi.",
        parse_mode="HTML",
        reply_markup=main_keyboard(),
    )


async def account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    row = ensure_user(user_id)
    limit = get_daily_limit()
    remaining = max(0, limit - int(row["used_today"]))
    await update.message.reply_text(
        "📊 <b>Hisobingiz</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🌐 Til: <b>{html.escape(row['language'])}</b>\n"
        f"📅 Bugungi foydalanish: <b>{row['used_today']}/{limit}</b>\n"
        f"🎁 Qolgan tarjima: <b>{remaining}</b>\n"
        "💳 Kredit tizimi mavjud emas.",
        parse_mode="HTML",
        reply_markup=main_keyboard(),
    )


async def history_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = user_history(update.effective_user.id)
    if not rows:
        await update.message.reply_text("🕘 Hozircha tarjimalar tarixi yo‘q.")
        return

    lines = ["🕘 <b>Oxirgi tarjimalaringiz</b>", "━━━━━━━━━━━━━━━━━━"]
    for row in rows:
        name = html.escape(row["file_name"] or row["kind"])
        lang = html.escape(row["language"])
        when = html.escape(row["created_at"].replace("T", " "))
        lines.append(f"• {name} → {lang}\n  <i>{when}</i>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


# --------------------------- Callback menu ---------------------------

async def menu(update: Update, context:
ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query 
    await query.answer()
    user_id = query.from_user.id
    data = query.data or ""

    if data == "check_sub":
        if await is_subscribed(context, user_id):
            await query.message.reply_text("✅ Obuna tasdiqlandi.")
            await send_home(query.message, user_id)
        else:
            await query.message.reply_text(
                "❌ Obuna topilmadi. Kanalga qo‘shilib qayta tekshiring.",
                reply_markup=subscription_keyboard(),
            )
        return

    if not await is_subscribed(context, user_id):
        await ask_subscription(query.message)
        return

    row = ensure_user(user_id)
    language = row["language"]

    if data == "language":
        keyboard = [
            [InlineKeyboardButton(lang, callback_data=f"lang:{index}")]
            for index, lang in enumerate(LANGUAGES)
        ]
        await query.message.reply_text(
            f"🌐 Hozirgi til: <b>{html.escape(language)}</b>\nYangi tilni tanlang:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )

    elif data.startswith("lang:"):
        try:
            index = int(data.split(":", 1)[1])
            selected = LANGUAGES[index]
        except (ValueError, IndexError):
            await query.message.reply_text("Til tanlashda xatolik yuz berdi.")
            return
        set_user_language(user_id, selected)
        await query.message.reply_text(
            f"✅ Tarjima tili: <b>{html.escape(selected)}</b>",
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )

    elif data == "account":
        limit = get_daily_limit()
        used = int(row["used_today"])
        await query.message.reply_text(
            "📊 <b>Hisobingiz</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🌐 Til: <b>{html.escape(language)}</b>\n"
            f"📅 Bugun: <b>{used}/{limit}</b>\n"
            f"🎁 Qolgan: <b>{max(0, limit-used)}</b>\n"
            "💳 Kredit tizimi olib tashlangan.",
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )

    elif data == "history":
        rows = user_history(user_id)
        if not rows:
            await query.message.reply_text("🕘 Hozircha tarjimalar tarixi yo‘q.")
        else:
            lines = ["🕘 <b>Tarjimalar tarixi</b>"]
            for item in rows:
                lines.append(
                    f"• {html.escape(item['file_name'] or item['kind'])} "
                    f"— {html.escape(item['language'])}"
                )
            await query.message.reply_text(
                "\n".join(lines), parse_mode="HTML"
            )

    elif data == "help":
        await query.message.reply_text(
            "Rasm yoki PDF yuboring. Tarjima tili «Tilni tanlash» bo‘limida belgilanadi.\n"
            f"Kunlik limit: {get_daily_limit()} ta.",
            reply_markup=main_keyboard(),
        )

    elif data == "translate":
        await query.message.reply_text(
            "🚀 Manga/manhwa rasmini yoki PDF faylni shu chatga yuboring.",
            reply_markup=main_keyboard(),
        )
      # --------------------------- Translation handlers ---------------------------


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    message = update.message

    if not await is_subscribed(context, user_id):
        await ask_subscription(message)
        return

    lock = USER_LOCKS.setdefault(user_id, asyncio.Lock())
    if lock.locked():
        await message.reply_text("⏳ Oldingi tarjimangiz tugashini kuting.")
        return

    async with lock:
        photo = message.photo[-1]
        if photo.file_size and photo.file_size > MAX_IMAGE_BYTES:
            await message.reply_text(
                f"⚠️ Rasm hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
            )
            return

        allowed, used, limit = reserve_daily_use(user_id)
        if not allowed:
            await message.reply_text(
                f"⛔ Bugungi limitingiz tugadi ({used}/{limit})."
            )
            return

        status = await message.reply_text("🔎 Rasm o‘qilmoqda va tarjima qilinmoqda...")
        success = False
        try:
            await context.bot.send_chat_action(message.chat_id, ChatAction.TYPING)
            telegram_file = await context.bot.get_file(photo.file_id)
            image_data = bytes(await telegram_file.download_as_bytearray())
            if len(image_data) > MAX_IMAGE_BYTES:
                raise ValueError("Rasm belgilangan hajmdan katta.")

            language = ensure_user(user_id)["language"]
            result = await translate_image(image_data, "image/jpeg", language)
            safe_result = html.escape(result[:3500])
            await status.edit_text(
                "✅ <b>Tarjima tayyor</b>\n"
                "━━━━━━━━━━━━━━━━━━\n\n" + safe_result,
                parse_mode="HTML",
            )
            save_history(user_id, "Rasm", photo.file_unique_id, language)
            success = True
        except Exception:
            log.exception("Image translation failed")
            await status.edit_text(
                "❌ Tarjima amalga oshmadi. Urinishingiz limitdan qaytarildi. "
                "Birozdan so‘ng qayta urinib ko‘ring."
            )
        finally:
            if not success:
                refund_daily_use(user_id)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    message = update.message
    document = message.document

    if not await is_subscribed(context, user_id):
        await ask_subscription(message)
        return

    file_name = document.file_name or "document"
    lower_name = file_name.lower()

    if not lower_name.endswith(".pdf"):
        await message.reply_text("📎 Hozircha PDF fayl yuboring.")
        return

    if document.file_size and document.file_size > MAX_UPLOAD_MB * 1024 * 1024:
        await message.reply_text(
            f"⚠️ PDF hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
        )
        return

    lock = USER_LOCKS.setdefault(user_id, asyncio.Lock())
    if lock.locked():
        await message.reply_text("⏳ Oldingi tarjimangiz tugashini kuting.")
        return

    async with lock:
        allowed, used, limit = reserve_daily_use(user_id)
        if not allowed:
            await message.reply_text(
                f"⛔ Bugungi limitingiz tugadi ({used}/{limit})."
            )
            return

        status = await message.reply_text("📄 PDF qabul qilindi. Tarjima tayyorlanmoqda...")
        input_path = Path(f"/tmp/mangauz_{user_id}_{int(time.time())}.pdf")
        output_path = input_path.with_name(input_path.stem + "_translated.pdf")
        success = False

        try:
            telegram_file = await context.bot.get_file(document.file_id)
            await telegram_file.download_to_drive(custom_path=str(input_path))

            if input_path.stat().st_size > MAX_UPLOAD_MB * 1024 * 1024:
                raise ValueError("PDF belgilangan hajmdan katta.")

            language = ensure_user(user_id)["language"]
            translated_text, used_ocr = await extract_pdf_text(input_path, language)

            if not translated_text.strip():
                raise ValueError("PDF ichidan tarjima qilinadigan matn topilmadi.")

            create_translation_pdf(translated_text, output_path)

            caption = "✅ PDF tarjimasi tayyor!"
            if used_ocr:
                caption += " (OCR ishlatildi)"

            with output_path.open("rb") as file_obj:
                await message.reply_document(
                    document=file_obj,
                    filename="MangaUz_tarjima.pdf",
                    caption=caption,
                )

            await status.delete()
            save_history(user_id, "PDF", file_name, language)
            success = True

        except Exception as error:
            log.exception("PDF translation failed")
            message_text = str(error)
            if len(message_text) > 300:
                message_text = "PDF bilan ishlashda xatolik yuz berdi."
            await status.edit_text(
                "❌ PDF tarjima qilinmadi. Urinishingiz limitdan qaytarildi.\n"
                f"Sabab: {html.escape(message_text)}",
                parse_mode="HTML",
            )
        finally:
            if not success:
                refund_daily_use(user_id)
            input_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)

# --------------------------- Admin commands ---------------------------

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return

    users, active, translations = admin_stats()
    await update.message.reply_text(
        "👑 <b>MangaUz AI admin</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 Jami foydalanuvchilar: <b>{users}</b>\n"
        f"🟢 Bugun faol: <b>{active}</b>\n"
        f"🔤 Bugungi tarjimalar: <b>{translations}</b>\n"
        f"🎁 Kunlik limit: <b>{get_daily_limit()}</b>\n\n"
        "Buyruqlar:\n"
        "<code>/setlimit 5</code> — kunlik limitni o‘zgartirish\n"
        "<code>/broadcast Xabar</code> — hammaga xabar yuborish",
        parse_mode="HTML",
    )


async def setlimit_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.message.reply_text("Foydalanish: /setlimit 5")
        return

    value = int(context.args[0])
    if value > 1000:
        await update.message.reply_text("Limit 1000 dan katta bo‘lmasin.")
        return

    set_daily_limit(value)
    await update.message.reply_text(f"✅ Kunlik limit {value} taga o‘zgartirildi.")


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        await update.message.reply_text("Foydalanish: /broadcast Xabar matni")
        return

    ids = all_user_ids()
    sent = 0
    failed = 0
    status = await update.message.reply_text("📢 Xabar yuborish boshlandi...")

    for user_id in ids:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=text,
                disable_web_page_preview=True,
            )
            sent += 1
        except Exception as error:
            failed += 1
            log.warning("Broadcast failed for %s: %s", user_id, error)
        await asyncio.sleep(0.05)

    await status.edit_text(
        f"✅ Yuborildi: {sent}\n❌ Yuborilmadi: {failed}"
    )
  # --------------------------- Error handler and startup ---------------------------

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error(
        "Unhandled Telegram error",
        exc_info=context.error,
    )


def run() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN .env faylida ko‘rsatilmagan.")
    if not GEMINI_API_KEY:
        raise SystemExit("GEMINI_API_KEY .env faylida ko‘rsatilmagan.")

    init_db()
    start_health_server()

    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("account", account))
    application.add_handler(CommandHandler("history", history_command))

    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("setlimit", setlimit_command))
    application.add_handler(CommandHandler("broadcast", broadcast_command))

    application.add_handler(CallbackQueryHandler(menu))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    application.add_handler(
        MessageHandler(filters.Document.ALL, handle_document)
    )

    application.add_error_handler(error_handler)

    log.info("MangaUz AI V2 bot starting...")
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    run()
