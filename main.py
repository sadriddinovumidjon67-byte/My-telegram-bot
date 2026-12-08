# ============================================================
# MANGA UZ AI V3
# Manga va manhwa sahifalarini ingliz tilidan o'zbek tiliga
# rasmning o'zida tarjima qiluvchi Telegram bot
# ============================================================

import os
import re
import io
import json
import html
import time
import base64
import asyncio
import logging
import sqlite3
import threading

from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import contextmanager

import httpx
import cv2
import numpy as np

from PIL import Image, ImageDraw, ImageFont

from dotenv import load_dotenv

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
)

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class _Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, *args):
        pass

threading.Thread(
    target=ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", 10000))), _Health).serve_forever,
    daemon=True
).start()

from telegram.constants import (
    ChatAction,
    ParseMode,
)

from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

# ============================================================
# ENVIRONMENT
# ============================================================

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-2.5-flash"
).strip()

DB_PATH = os.getenv(
    "DB_PATH",
    "mangauz.sqlite3"
)

ADMIN_IDS = set()

for item in os.getenv("ADMIN_IDS", "").split(","):
    item = item.strip()
    if item.isdigit():
        ADMIN_IDS.add(int(item))

TIMEZONE = ZoneInfo("Asia/Tashkent")

CHANNEL_USERNAME = os.getenv(
    "CHANNEL_USERNAME",
    ""
).strip()

MAX_UPLOAD_MB = int(
    os.getenv("MAX_UPLOAD_MB", "20")
)

MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

MAX_IMAGE_SIDE = int(
    os.getenv("MAX_IMAGE_SIDE", "3000")
)

GEMINI_TIMEOUT = int(
    os.getenv("GEMINI_TIMEOUT", "180")
)

FONT_PATH = os.getenv(
    "FONT_PATH",
    "DejaVuSans.ttf"
)

# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)

log = logging.getLogger("MangaUzAI")

# ============================================================
# CONSTANTS
# ============================================================

LANGUAGES = {
    "uz": "🇺🇿 O‘zbekcha",
    "ru": "🇷🇺 Русский",
    "en": "🇬🇧 English",
    "ko": "🇰🇷 한국어",
    "ja": "🇯🇵 日本語",
    "zh": "🇨🇳 中文",
}

DEFAULT_LANGUAGE = "uz"

# Conversation states
(
    ADMIN_MANGA_TITLE,
    ADMIN_MANGA_DESCRIPTION,
    ADMIN_MANGA_COVER,
    ADMIN_CHAPTER_TITLE,
    ADMIN_CHAPTER_PAGES,
) = range(5)

# ============================================================
# DATABASE CONNECTION
# ============================================================

DB_LOCK = threading.RLock()


@contextmanager
def db_connection():
    conn = sqlite3.connect(
        DB_PATH,
        timeout=30,
        check_same_thread=False,
    )

    conn.row_factory = sqlite3.Row

    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 30000")

        yield conn

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def init_database():

    with DB_LOCK:
        with db_connection() as db:

            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT DEFAULT '',
                    first_name TEXT DEFAULT '',
                    language TEXT DEFAULT 'uz',
                    joined_at TEXT DEFAULT '',
                    last_seen TEXT DEFAULT '',
                    used_today INTEGER DEFAULT 0,
                    usage_day TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    original_name TEXT DEFAULT '',
                    translated_at TEXT DEFAULT '',
                    language TEXT DEFAULT 'uz',
                    FOREIGN KEY(user_id)
                        REFERENCES users(user_id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS mangas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    cover_file_id TEXT DEFAULT '',
                    created_by INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT '',
                    is_published INTEGER DEFAULT 0,
                    rights_confirmed INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS genres (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL
                );

                CREATE TABLE IF NOT EXISTS manga_genres (
                    manga_id INTEGER NOT NULL,
                    genre_id INTEGER NOT NULL,
                    PRIMARY KEY(manga_id, genre_id),
                    FOREIGN KEY(manga_id)
                        REFERENCES mangas(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY(genre_id)
                        REFERENCES genres(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS chapters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    manga_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    chapter_number REAL DEFAULT 0,
                    created_at TEXT DEFAULT '',
                    is_published INTEGER DEFAULT 0,
                    FOREIGN KEY(manga_id)
                        REFERENCES mangas(id)
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chapter_id INTEGER NOT NULL,
                    page_number INTEGER NOT NULL,
                    telegram_file_id TEXT DEFAULT '',
                    image_url TEXT DEFAULT '',
                    created_at TEXT DEFAULT '',
                    FOREIGN KEY(chapter_id)
                        REFERENCES chapters(id)
                        ON DELETE CASCADE,
                    UNIQUE(chapter_id, page_number)
                );

                CREATE TABLE IF NOT EXISTS reading_progress (
                    user_id INTEGER NOT NULL,
                    manga_id INTEGER NOT NULL,
                    chapter_id INTEGER NOT NULL,
                    page_number INTEGER DEFAULT 1,
                    updated_at TEXT DEFAULT '',
                    PRIMARY KEY(user_id, manga_id),
                    FOREIGN KEY(user_id)
                        REFERENCES users(user_id)
                        ON DELETE CASCADE,
                    FOREIGN KEY(manga_id)
                        REFERENCES mangas(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY(chapter_id)
                        REFERENCES chapters(id)
                        ON DELETE CASCADE
                );
            """)

            # Eski bazalar uchun ustunlarni tekshirish
            migrations = {
                "users": {
                    "username": "TEXT DEFAULT ''",
                    "first_name": "TEXT DEFAULT ''",
                    "language": "TEXT DEFAULT 'uz'",
                    "joined_at": "TEXT DEFAULT ''",
                    "last_seen": "TEXT DEFAULT ''",
                    "used_today": "INTEGER DEFAULT 0",
                    "usage_day": "TEXT DEFAULT ''",
                },
                "mangas": {
                    "description": "TEXT DEFAULT ''",
                    "cover_file_id": "TEXT DEFAULT ''",
                    "created_by": "INTEGER DEFAULT 0",
                    "created_at": "TEXT DEFAULT ''",
                    "is_published": "INTEGER DEFAULT 0",
                    "rights_confirmed": "INTEGER DEFAULT 0",
                },
                "chapters": {
                    "chapter_number": "REAL DEFAULT 0",
                    "created_at": "TEXT DEFAULT ''",
                    "is_published": "INTEGER DEFAULT 0",
                },
                "pages": {
                    "telegram_file_id": "TEXT DEFAULT ''",
                    "image_url": "TEXT DEFAULT ''",
                    "created_at": "TEXT DEFAULT ''",
                },
            }

            for table, columns in migrations.items():

                existing = {
                    row["name"]
                    for row in db.execute(
                        f"PRAGMA table_info({table})"
                    ).fetchall()
                }

                for column, definition in columns.items():

                    if column not in existing:
                        db.execute(
                            f"ALTER TABLE {table} "
                            f"ADD COLUMN {column} {definition}"
                        )

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_manga_title
                ON mangas(title)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_chapter_manga
                ON chapters(manga_id)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_page_chapter
                ON pages(chapter_id)
            """)

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_history_user
                ON history(user_id)
            """)

    log.info("Database initialized successfully")


# ============================================================
# GENERAL HELPERS
# ============================================================

def now_string():
    return datetime.now(TIMEZONE).isoformat(timespec="seconds")


def today_string():
    return datetime.now(TIMEZONE).strftime("%Y-%m-%d")


def is_admin(user_id):
    return user_id in ADMIN_IDS


def escape_html(value):
    return html.escape(str(value or ""))


def row_value(row, key, default=None):

    if row is None:
        return default

    try:
        value = row[key]
        return default if value is None else value

    except (KeyError, IndexError, TypeError):
        return default


def get_user_language(user_id):

    with db_connection() as db:
        row = db.execute(
            "SELECT language FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()

    return row_value(row, "language", DEFAULT_LANGUAGE)


# ============================================================
# USER DATABASE FUNCTIONS
# ============================================================

def ensure_user(user):

    current_time = now_string()

    with DB_LOCK:
        with db_connection() as db:

            db.execute("""
                INSERT INTO users (
                    user_id,
                    username,
                    first_name,
                    language,
                    joined_at,
                    last_seen
                )
                VALUES (?, ?, ?, ?, ?, ?)

                ON CONFLICT(user_id)
                DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name,
                    last_seen = excluded.last_seen
            """, (
                user.id,
                user.username or "",
                user.first_name or "",
                DEFAULT_LANGUAGE,
                current_time,
                current_time,
            ))


def set_user_language(user_id, language):

    if language not in LANGUAGES:
        return False

    with db_connection() as db:
        db.execute("""
            UPDATE users
            SET language = ?
            WHERE user_id = ?
        """, (language, user_id))

    return True


def add_history(user_id, original_name, language="uz"):

    with db_connection() as db:
        db.execute("""
            INSERT INTO history (
                user_id,
                original_name,
                translated_at,
                language
            )
            VALUES (?, ?, ?, ?)
        """, (
            user_id,
            original_name,
            now_string(),
            language,
        ))


def get_user_history(user_id, limit=10):

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM history
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
        """, (user_id, limit)).fetchall()


def get_user_count():

    with db_connection() as db:
        row = db.execute(
            "SELECT COUNT(*) AS total FROM users"
        ).fetchone()

    return row_value(row, "total", 0)


# ============================================================
# IMPORTANT:
# Bot ichida kunlik tarjima limiti yo'q.
# Kredit yoki hamyon tizimi yo'q.
# Eski bazadagi used_today va usage_day ustunlari
# eski ma'lumotlar mosligini saqlash uchun qoldirilgan.
# ============================================================

# ============================================================
# IMAGE HELPERS
# ============================================================

def detect_image_mime(data):

    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"

    if data.startswith(b"GIF8"):
        return "image/gif"

    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"

    return "image/jpeg"


def open_image(data):

    image = Image.open(io.BytesIO(data)).convert("RGB")

    if max(image.size) > MAX_IMAGE_SIDE:
        image.thumbnail(
            (MAX_IMAGE_SIDE, MAX_IMAGE_SIDE),
            Image.Resampling.LANCZOS,
        )

    return image


def image_to_bytes(image, image_format="PNG"):

    output = io.BytesIO()

    image.save(
        output,
        format=image_format,
        optimize=True,
    )

    output.seek(0)

    return output.getvalue()


# ============================================================
# GEMINI API
# ============================================================

async def gemini_request(
    parts,
    prompt=None,
    response_json=False,
):

    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY sozlanmagan.")

    url = (
        "https://generativelanguage.googleapis.com/"
        f"v1beta/models/{GEMINI_MODEL}:generateContent"
    )

    content_parts = []

    if prompt:
        content_parts.append({
            "text": prompt
        })

    content_parts.extend(parts)

    payload = {
        "contents": [
            {
                "role": "user",
                "parts": content_parts,
            }
        ],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
        },
    }

    if response_json:
        payload["generationConfig"]["responseMimeType"] = (
            "application/json"
        )

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }

    timeout = httpx.Timeout(
        GEMINI_TIMEOUT,
        connect=30,
    )

    async with httpx.AsyncClient(timeout=timeout) as client:

        response = await client.post(
            url,
            headers=headers,
            json=payload,
        )

    if response.status_code != 200:

        try:
            error_data = response.json()
            error_message = error_data.get(
                "error", {}
            ).get(
                "message",
                response.text[:1000],
            )

        except Exception:
            error_message = response.text[:1000]

        raise RuntimeError(
            f"Gemini API HTTP {response.status_code}: "
            f"{error_message}"
        )

    data = response.json()

    candidates = data.get("candidates", [])

    if not candidates:
        raise RuntimeError(
            "Gemini javob qaytarmadi."
        )

    response_parts = (
        candidates[0]
        .get("content", {})
        .get("parts", [])
    )

    result = []

    for part in response_parts:

        text_value = part.get("text")

        if text_value:
            result.append(text_value)

    if not result:
        raise RuntimeError(
            "Gemini javobida matn topilmadi."
        )

    return "\n".join(result)


# ============================================================
# JSON PARSER
# ============================================================

def extract_json(text_value):

    text_value = text_value.strip()

    text_value = re.sub(
        r"^```(?:json)?",
        "",
        text_value,
        flags=re.IGNORECASE,
    )

    text_value = re.sub(
        r"```$",
        "",
        text_value,
    )

    text_value = text_value.strip()

    try:
        return json.loads(text_value)

    except json.JSONDecodeError:
        pass

    start = text_value.find("{")
    end = text_value.rfind("}")

    if start == -1 or end == -1 or end <= start:
        raise ValueError(
            "AI javobidan JSON ajratib olinmadi."
        )

    return json.loads(
        text_value[start:end + 1]
    )


# ============================================================
# MANGA TEXT DETECTION AND TRANSLATION
# ============================================================

async def detect_and_translate_image(
    image_data,
    target_language="uz",
):

    mime_type = detect_image_mime(image_data)

    encoded_image = base64.b64encode(
        image_data
    ).decode("utf-8")

    language_name = {
        "uz": "Uzbek",
        "ru": "Russian",
        "en": "English",
        "ko": "Korean",
        "ja": "Japanese",
        "zh": "Chinese",
    }.get(target_language, "Uzbek")

    prompt = f"""
You are a professional manga and manhwa localization assistant.

Analyze the supplied manga/manhwa page.

Your task:
1. Find every readable text region.
2. Include speech bubbles, narration boxes, signs and sound effects.
3. Translate the English text into natural {language_name}.
4. Preserve the original meaning and character tone.
5. Do not invent text.
6. Do not include decorative artwork as text.
7. Return bounding boxes for each text region.

Coordinates:
- Use normalized coordinates from 0 to 1000.
- x is measured from the left.
- y is measured from the top.
- x2 and y2 are the right and bottom edges.
- Bounding boxes must cover the original text area.
- Do not return coordinates outside 0..1000.

Return ONLY valid JSON in this exact structure:

{{
  "texts": [
    {{
      "original": "original English text",
      "translation": "translated text",
      "box": [x1, y1, x2, y2],
      "kind": "bubble"
    }}
  ]
}}

Allowed kinds:
bubble, narration, sound_effect, sign, other.

If there is no readable text, return:
{{"texts": []}}
"""

    result = await gemini_request(
        parts=[
            {
                "inline_data": {
                    "mime_type": mime_type,
                    "data": encoded_image,
                }
            }
        ],
        prompt=prompt,
        response_json=True,
    )

    parsed = extract_json(result)

    if not isinstance(parsed, dict):
        raise ValueError(
            "AI noto'g'ri JSON format qaytardi."
        )

    texts = parsed.get("texts", [])

    if not isinstance(texts, list):
        raise ValueError(
            "AI tarjima ro'yxati noto'g'ri."
        )

    valid_items = []

    for item in texts:

        if not isinstance(item, dict):
            continue

        original = str(
            item.get("original", "")
        ).strip()

        translation = str(
            item.get("translation", "")
        ).strip()

        box = item.get("box")

        if not original or not translation:
            continue

        if (
            not isinstance(box, list)
            or len(box) != 4
        ):
            continue

        try:
            x1, y1, x2, y2 = [
                max(0, min(1000, int(value)))
                for value in box
            ]

        except (ValueError, TypeError):
            continue

        if x2 <= x1 or y2 <= y1:
            continue

        valid_items.append({
            "original": original,
            "translation": translation,
            "box": [x1, y1, x2, y2],
            "kind": str(
                item.get("kind", "bubble")
            ),
        })

    return valid_items

# ============================================================
# FONT HELPERS
# ============================================================

def get_font(size):

    possible_fonts = [
        FONT_PATH,
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]

    for path in possible_fonts:

        try:
            if Path(path).exists():
                return ImageFont.truetype(
                    path,
                    size=size,
                )

        except Exception:
            continue

    return ImageFont.load_default()


def text_width(draw, text_value, font):

    try:
        box = draw.textbbox(
            (0, 0),
            text_value,
            font=font,
        )

        return box[2] - box[0]

    except Exception:
        return len(text_value) * 8


def wrap_text(draw, text_value, font, max_width):

    words = text_value.split()

    if not words:
        return []

    lines = []
    current = ""

    for word in words:

        candidate = (
            word if not current
            else current + " " + word
        )

        if (
            text_width(draw, candidate, font)
            <= max_width
        ):
            current = candidate

        else:

            if current:
                lines.append(current)

            current = word

    if current:
        lines.append(current)

    return lines


def fit_translation(
    draw,
    text_value,
    box_width,
    box_height,
):

    max_font = max(
        10,
        min(42, int(box_height * 0.38)),
    )

    min_font = 8

    for size in range(
        max_font,
        min_font - 1,
        -1,
    ):

        font = get_font(size)

        lines = wrap_text(
            draw,
            text_value,
            font,
            max(10, box_width - 8),
        )

        if not lines:
            continue

        line_height = size * 1.25

        total_height = (
            len(lines) * line_height
        )

        widest = max(
            text_width(draw, line, font)
            for line in lines
        )

        if (
            widest <= box_width - 6
            and total_height <= box_height - 6
        ):
            return font, lines, line_height

    font = get_font(min_font)

    return (
        font,
        wrap_text(
            draw,
            text_value,
            font,
            max(10, box_width - 8),
        ),
        min_font * 1.25,
    )


# ============================================================
# BOX CONVERSION
# ============================================================

def normalized_box_to_pixels(
    box,
    image_width,
    image_height,
):

    x1, y1, x2, y2 = box

    left = int(x1 * image_width / 1000)
    top = int(y1 * image_height / 1000)

    right = int(x2 * image_width / 1000)
    bottom = int(y2 * image_height / 1000)

    left = max(0, min(image_width - 1, left))
    top = max(0, min(image_height - 1, top))

    right = max(left + 1, min(image_width, right))
    bottom = max(top + 1, min(image_height, bottom))

    return left, top, right, bottom


# ============================================================
# IMAGE CLEANING
# ============================================================

def clean_original_text(image, text_items):

    rgb = np.array(image.convert("RGB"))

    bgr = cv2.cvtColor(
        rgb,
        cv2.COLOR_RGB2BGR,
    )

    height, width = bgr.shape[:2]

    mask = np.zeros(
        (height, width),
        dtype=np.uint8,
    )

    for item in text_items:

        left, top, right, bottom = (
            normalized_box_to_pixels(
                item["box"],
                width,
                height,
            )
        )

        box_width = right - left
        box_height = bottom - top

        padding = max(
            2,
            min(
                12,
                int(min(box_width, box_height) * 0.08),
            ),
        )

        left = max(0, left - padding)
        top = max(0, top - padding)

        right = min(width, right + padding)
        bottom = min(height, bottom + padding)

        cv2.rectangle(
            mask,
            (left, top),
            (right, bottom),
            255,
            thickness=-1,
        )

    if np.count_nonzero(mask) == 0:
        return image.copy()

    cleaned = cv2.inpaint(
        bgr,
        mask,
        3,
        cv2.INPAINT_TELEA,
    )

    cleaned_rgb = cv2.cvtColor(
        cleaned,
        cv2.COLOR_BGR2RGB,
    )

    return Image.fromarray(cleaned_rgb)


# ============================================================
# TRANSLATION DRAWING
# ============================================================

def draw_translations(
    image,
    text_items,
):

    result = image.convert("RGB").copy()

    draw = ImageDraw.Draw(result)

    width, height = result.size

    for item in text_items:

        left, top, right, bottom = (
            normalized_box_to_pixels(
                item["box"],
                width,
                height,
            )
        )

        box_width = right - left
        box_height = bottom - top

        if box_width < 8 or box_height < 8:
            continue

        translation = item["translation"]

        font, lines, line_height = fit_translation(
            draw,
            translation,
            box_width,
            box_height,
        )

        if not lines:
            continue

        total_height = (
            len(lines) * line_height
        )

        current_y = (
            top
            + (box_height - total_height) / 2
        )

        for line in lines:

            line_width = text_width(
                draw,
                line,
                font,
            )

            current_x = (
                left
                + (box_width - line_width) / 2
            )

            draw.text(
                (current_x, current_y),
                line,
                font=font,
                fill=(20, 20, 20),
                stroke_width=0,
            )

            current_y += line_height

    return result


# ============================================================
# COMPLETE IMAGE TRANSLATION
# ============================================================

async def translate_manga_image(
    image_data,
    target_language="uz",
):

    if not image_data:
        raise ValueError(
            "Rasm ma'lumotlari bo'sh."
        )

    if len(image_data) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Rasm hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
        )

    original_image = open_image(image_data)

    # AI rasm ichidagi yozuvlarni aniqlaydi
    text_items = await detect_and_translate_image(
        image_data,
        target_language,
    )

    if not text_items:
        raise ValueError(
            "Rasmda tarjima qilinadigan yozuv topilmadi."
        )

    # Eski yozuvlarni tozalash
    cleaned_image = clean_original_text(
        original_image,
        text_items,
    )

    # Tarjimalarni rasmning o'ziga yozish
    translated_image = draw_translations(
        cleaned_image,
        text_items,
    )

    return image_to_bytes(
        translated_image,
        "PNG",
    )

# ============================================================
# MAIN KEYBOARD
# ============================================================

def main_keyboard(user_id):

    keyboard = [
        [
            InlineKeyboardButton(
                "🖼 Manga tarjima qilish",
                callback_data="translate",
            )
        ],
        [
            InlineKeyboardButton(
                "📚 Manga kutubxonasi",
                callback_data="library",
            )
        ],
        [
            InlineKeyboardButton(
                "👤 Profilim",
                callback_data="profile",
            ),
            InlineKeyboardButton(
                "⚙️ Sozlamalar",
                callback_data="settings",
            ),
        ],
        [
            InlineKeyboardButton(
                "📖 Tarjimalar tarixi",
                callback_data="history",
            ),
            InlineKeyboardButton(
                "ℹ️ Yordam",
                callback_data="help",
            ),
        ],
    ]

    if is_admin(user_id):
        keyboard.append([
            InlineKeyboardButton(
                "🛠 Admin panel",
                callback_data="admin",
            )
        ])

    return InlineKeyboardMarkup(keyboard)


def back_keyboard():

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "⬅️ Bosh menyu",
                callback_data="home",
            )
        ]
    ])


# ============================================================
# LANGUAGE KEYBOARD
# ============================================================

def language_keyboard():

    keyboard = []

    for code, title in LANGUAGES.items():

        keyboard.append([
            InlineKeyboardButton(
                title,
                callback_data=f"lang:{code}",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Orqaga",
            callback_data="home",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


# ============================================================
# CHANNEL SUBSCRIPTION
# ============================================================

async def check_subscription(
    context,
    user_id,
):

    if not CHANNEL_USERNAME:
        return True

    channel = CHANNEL_USERNAME

    if not channel.startswith("@"):
        channel = "@" + channel

    try:

        member = await context.bot.get_chat_member(
            chat_id=channel,
            user_id=user_id,
        )

        return member.status in (
            "member",
            "administrator",
            "creator",
        )

    except Exception as error:

        log.warning(
            "Subscription check failed: %s",
            error,
        )

        return False


async def subscription_message(
    update,
    context,
):

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "📢 Kanalga obuna bo‘lish",
                url=(
                    "https://t.me/"
                    + CHANNEL_USERNAME.lstrip("@")
                ),
            )
        ],
        [
            InlineKeyboardButton(
                "🔄 Tekshirish",
                callback_data="check_sub",
            )
        ],
    ])

    text_value = (
        "🔒 Botdan foydalanish uchun "
        "kanalga obuna bo‘ling."
    )

    if update.callback_query:

        await update.callback_query.message.reply_text(
            text_value,
            reply_markup=keyboard,
        )

    elif update.message:

        await update.message.reply_text(
            text_value,
            reply_markup=keyboard,
        )


# ============================================================
# START COMMAND
# ============================================================

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    user = update.effective_user

    if not user:
        return

    ensure_user(user)

    if not await check_subscription(
        context,
        user.id,
    ):

        await subscription_message(
            update,
            context,
        )

        return

    welcome = (
        "👋 <b>MangaUz AI V3</b> ga xush kelibsiz!\n\n"
        "🖼 Ingliz tilidagi manga va manhwa "
        "sahifalarini o‘zbek tiliga tarjima qiling.\n\n"
        "Tarjima oddiy matn ko‘rinishida emas, "
        "rasmning o‘ziga joylashtiriladi.\n\n"
        "Quyidagi menyudan kerakli bo‘limni tanlang."
    )

    await update.message.reply_text(
        welcome,
        parse_mode=ParseMode.HTML,
        reply_markup=main_keyboard(user.id),
    )


# ============================================================
# HELP COMMAND
# ============================================================

async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    text_value = (
        "ℹ️ <b>YORDAM</b>\n\n"
        "🖼 <b>Rasm tarjimasi:</b>\n"
        "Ingliz tilidagi manga yoki manhwa "
        "sahifasini rasm ko‘rinishida yuboring.\n\n"
        "AI yozuvlarni aniqlaydi, tarjima qiladi "
        "va tarjimani rasmga joylashtiradi.\n\n"
        "📚 <b>Kutubxona:</b>\n"
        "Botga joylangan manga va boblarni o‘qishingiz mumkin.\n\n"
        "⚙️ <b>Sozlamalar:</b>\n"
        "Tarjima tilini o‘zgartirishingiz mumkin.\n\n"
        "Botda ichki kunlik tarjima limiti "
        "yoki kredit tizimi mavjud emas."
    )

    await update.message.reply_text(
        text_value,
        parse_mode=ParseMode.HTML,
        reply_markup=back_keyboard(),
    )


# ============================================================
# PROFILE
# ============================================================

async def show_profile(
    query,
    user_id,
):

    with db_connection() as db:

        user = db.execute("""
            SELECT *
            FROM users
            WHERE user_id = ?
        """, (user_id,)).fetchone()

        history_count = db.execute("""
            SELECT COUNT(*) AS total
            FROM history
            WHERE user_id = ?
        """, (user_id,)).fetchone()

    if not user:
        await query.message.reply_text(
            "Profil topilmadi."
        )
        return

    language = LANGUAGES.get(
        row_value(user, "language", "uz"),
        "🇺🇿 O‘zbekcha",
    )

    total = row_value(
        history_count,
        "total",
        0,
    )

    joined = row_value(
        user,
        "joined_at",
        "",
    )

    text_value = (
        "👤 <b>PROFIL</b>\n\n"
        f"🆔 ID: <code>{user_id}</code>\n"
        f"👤 Ism: {escape_html(row_value(user, 'first_name', ''))}\n"
        f"🌐 Til: {language}\n"
        f"📅 Ro‘yxatdan o‘tgan: {escape_html(joined[:10] if joined else '—')}\n"
        f"🖼 Tarjimalar soni: {total}\n\n"
        "♾ Ichki kunlik limit: mavjud emas."
    )

    await query.message.reply_text(
        text_value,
        parse_mode=ParseMode.HTML,
        reply_markup=back_keyboard(),
    )


# ============================================================
# HISTORY
# ============================================================

async def show_history(
    query,
    user_id,
):

    history = get_user_history(
        user_id,
        limit=15,
    )

    if not history:

        await query.message.reply_text(
            "📖 Tarjimalar tarixi hozircha bo‘sh.",
            reply_markup=back_keyboard(),
        )

        return

    lines = [
        "📖 <b>SO‘NGGI TARJIMALAR</b>\n"
    ]

    for index, item in enumerate(
        history,
        start=1,
    ):

        name = escape_html(
            row_value(
                item,
                "original_name",
                "Manga sahifasi",
            )
        )

        date = escape_html(
            row_value(
                item,
                "translated_at",
                "",
            )
        )

        lines.append(
            f"{index}. {name}\n"
            f"   🕒 {date[:16]}"
        )

    await query.message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=back_keyboard(),
    )


# ============================================================
# SETTINGS
# ============================================================

async def show_settings(query):

    await query.message.reply_text(
        "⚙️ <b>SOZLAMALAR</b>\n\n"
        "Tarjima tilini tanlang:",
        parse_mode=ParseMode.HTML,
        reply_markup=language_keyboard(),
    )


async def change_language(
    query,
    user_id,
    language,
):

    if not set_user_language(
        user_id,
        language,
    ):

        await query.answer(
            "Noto‘g‘ri til tanlandi.",
            show_alert=True,
        )

        return

    await query.message.reply_text(
        "✅ Tarjima tili o‘zgartirildi: "
        + LANGUAGES[language],
        reply_markup=back_keyboard(),
    )

# ============================================================
# IMAGE DOWNLOAD
# ============================================================

async def download_telegram_file(
    context,
    file_id,
):

    telegram_file = await context.bot.get_file(
        file_id
    )

    data = await telegram_file.download_as_bytearray()

    return bytes(data)


# ============================================================
# IMAGE TRANSLATION HANDLER
# ============================================================

async def handle_image_translation(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    user = update.effective_user
    message = update.effective_message

    if not user or not message:
        return

    ensure_user(user)

    if not await check_subscription(
        context,
        user.id,
    ):

        await subscription_message(
            update,
            context,
        )

        return

    if message.photo:

        photo = message.photo[-1]
        file_id = photo.file_id
        file_size = photo.file_size or 0

    elif (
        message.document
        and message.document.mime_type
        and message.document.mime_type.startswith("image/")
    ):

        file_id = message.document.file_id
        file_size = message.document.file_size or 0

    else:
        return

    if file_size > MAX_UPLOAD_BYTES:

        await message.reply_text(
            f"❌ Rasm hajmi {MAX_UPLOAD_MB} MB dan katta."
        )

        return

    busy_key = f"translating_{user.id}"

    if context.application.bot_data.get(busy_key):

        await message.reply_text(
            "⏳ Oldingi rasmingiz hali tarjima qilinmoqda."
        )

        return

    context.application.bot_data[busy_key] = True

    status = await message.reply_text(
        "🔍 Rasm tahlil qilinmoqda...\n"
        "Iltimos, kuting."
    )

    try:

        await context.bot.send_chat_action(
            chat_id=message.chat_id,
            action=ChatAction.TYPING,
        )

        image_data = await download_telegram_file(
            context,
            file_id,
        )

        language = get_user_language(
            user.id
        )

        await status.edit_text(
            "🧠 AI yozuvlarni aniqlamoqda "
            "va tarjima qilmoqda..."
        )

        translated_data = await translate_manga_image(
            image_data,
            language,
        )

        await status.edit_text(
            "🎨 Tarjima rasmga joylashtirilmoqda..."
        )

        output = io.BytesIO(
            translated_data
        )

        output.name = "mangauz_translated.png"

        output.seek(0)

        await message.reply_photo(
            photo=output,
            caption=(
                "✅ <b>Tarjima tayyor!</b>\n\n"
                "🇺🇿 Tarjima rasmning o‘ziga joylashtirildi."
            ),
            parse_mode=ParseMode.HTML,
        )

        add_history(
            user.id,
            "Manga / Manhwa sahifasi",
            language,
        )

        await status.delete()

    except Exception as error:

        log.exception(
            "Image translation error"
        )

        error_text = str(error)

        if len(error_text) > 700:
            error_text = error_text[:700]

        try:
            await status.edit_text(
                "❌ Rasm tarjima qilinmadi.\n\n"
                + escape_html(error_text),
                parse_mode=ParseMode.HTML,
            )

        except Exception:
            await message.reply_text(
                "❌ Rasm tarjima qilinmadi."
            )

    finally:

        context.application.bot_data.pop(
            busy_key,
            None,
        )


# ============================================================
# TEXT MESSAGE HANDLER
# ============================================================

async def handle_text_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    message = update.effective_message

    if not message:
        return

    text_value = (message.text or "").strip()

    if not text_value:
        return

    if text_value.startswith("/"):
        return

    await message.reply_text(
        "🖼 Manga yoki manhwa sahifasini "
        "rasm ko‘rinishida yuboring.\n\n"
        "Men uni o‘zbek tiliga tarjima qilib, "
        "tayyor rasmni qaytaraman."
    )


# ============================================================
# MENU CALLBACK ROUTER
# ============================================================

async def menu_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    if not query:
        return

    await query.answer()

    user = query.from_user

    ensure_user(user)

    data = query.data or ""

    if data == "check_sub":

        if await check_subscription(
            context,
            user.id,
        ):

            await query.message.reply_text(
                "✅ Obuna tasdiqlandi!",
                reply_markup=main_keyboard(user.id),
            )

        else:

            await query.answer(
                "Avval kanalga obuna bo‘ling.",
                show_alert=True,
            )

        return

    if data == "home":

        await query.message.reply_text(
            "🏠 <b>Bosh menyu</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=main_keyboard(user.id),
        )

        return

    if data == "translate":

        await query.message.reply_text(
            "🖼 Ingliz tilidagi manga yoki manhwa "
            "sahifasini rasm ko‘rinishida yuboring."
        )

        return

    if data == "profile":

        await show_profile(
            query,
            user.id,
        )

        return

    if data == "history":

        await show_history(
            query,
            user.id,
        )

        return

    if data == "settings":

        await show_settings(query)

        return

    if data == "help":

        await query.message.reply_text(
            "ℹ️ Manga sahifasini rasm ko‘rinishida yuboring. "
            "Bot uni o‘zbek tiliga tarjima qilib, "
            "tarjima yozilgan rasmni qaytaradi.",
            reply_markup=back_keyboard(),
        )

        return

    if data.startswith("lang:"):

        language = data.split(":", 1)[1]

        await change_language(
            query,
            user.id,
            language,
        )

        return

    if data == "library":

        await show_library(
            query,
            context,
            page=0,
        )

        return

    if data.startswith("lib:"):

        await library_callback(
            update,
            context,
        )

        return

    if data.startswith("read:"):

        await library_callback(
            update,
            context,
        )

        return

    if data.startswith("ch:"):

        await library_callback(
            update,
            context,
        )

        return

    if data.startswith("pg:"):

        await library_callback(
            update,
            context,
        )

        return

    if data.startswith("admin"):

        if not is_admin(user.id):

            await query.answer(
                "Bu bo‘lim faqat adminlar uchun.",
                show_alert=True,
            )

            return

        await admin_callback(
            update,
            context,
        )

        return

# ============================================================
# LIBRARY DATABASE FUNCTIONS
# ============================================================

def get_published_mangas(
    page=0,
    per_page=8,
):

    offset = page * per_page

    with db_connection() as db:

        mangas = db.execute("""
            SELECT *
            FROM mangas
            WHERE is_published = 1
            ORDER BY id DESC
            LIMIT ? OFFSET ?
        """, (
            per_page,
            offset,
        )).fetchall()

        total = db.execute("""
            SELECT COUNT(*) AS total
            FROM mangas
            WHERE is_published = 1
        """).fetchone()

    return mangas, row_value(total, "total", 0)


def get_manga(manga_id):

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM mangas
            WHERE id = ?
        """, (manga_id,)).fetchone()


def get_manga_chapters(manga_id):

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM chapters
            WHERE manga_id = ?
              AND is_published = 1
            ORDER BY chapter_number ASC, id ASC
        """, (manga_id,)).fetchall()


def get_chapter(chapter_id):

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM chapters
            WHERE id = ?
        """, (chapter_id,)).fetchone()


def get_chapter_pages(chapter_id):

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM pages
            WHERE chapter_id = ?
            ORDER BY page_number ASC
        """, (chapter_id,)).fetchall()


def get_chapter_page(
    chapter_id,
    page_number,
):

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM pages
            WHERE chapter_id = ?
              AND page_number = ?
        """, (
            chapter_id,
            page_number,
        )).fetchone()


# ============================================================
# READING PROGRESS
# ============================================================

def save_reading_progress(
    user_id,
    manga_id,
    chapter_id,
    page_number,
):

    with db_connection() as db:

        db.execute("""
            INSERT INTO reading_progress (
                user_id,
                manga_id,
                chapter_id,
                page_number,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?)

            ON CONFLICT(user_id, manga_id)
            DO UPDATE SET
                chapter_id = excluded.chapter_id,
                page_number = excluded.page_number,
                updated_at = excluded.updated_at
        """, (
            user_id,
            manga_id,
            chapter_id,
            page_number,
            now_string(),
        ))


def get_reading_progress(user_id):

    with db_connection() as db:
        return db.execute("""
            SELECT
                rp.*,
                m.title AS manga_title,
                c.title AS chapter_title
            FROM reading_progress rp
            JOIN mangas m
                ON m.id = rp.manga_id
            JOIN chapters c
                ON c.id = rp.chapter_id
            WHERE rp.user_id = ?
            ORDER BY rp.updated_at DESC
        """, (user_id,)).fetchall()


# ============================================================
# LIBRARY KEYBOARDS
# ============================================================

def library_keyboard(
    mangas,
    page,
    total,
    per_page=8,
):

    keyboard = []

    for manga in mangas:

        keyboard.append([
            InlineKeyboardButton(
                "📘 " + str(
                    row_value(manga, "title", "Nomsiz")
                )[:55],
                callback_data=f"lib:manga:{manga['id']}",
            )
        ])

    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️",
                callback_data=f"lib:page:{page - 1}",
            )
        )

    if (page + 1) * per_page < total:
        navigation.append(
            InlineKeyboardButton(
                "➡️",
                callback_data=f"lib:page:{page + 1}",
            )
        )

    if navigation:
        keyboard.append(navigation)

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Bosh menyu",
            callback_data="home",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


def chapters_keyboard(
    manga_id,
    chapters,
):

    keyboard = []

    for chapter in chapters:

        title = row_value(
            chapter,
            "title",
            "Bob",
        )

        number = row_value(
            chapter,
            "chapter_number",
            0,
        )

        keyboard.append([
            InlineKeyboardButton(
                f"📖 {number}. {title}"[:60],
                callback_data=f"ch:{chapter['id']}",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Kutubxona",
            callback_data="library",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


# ============================================================
# SHOW LIBRARY
# ============================================================

async def show_library(
    query,
    context,
    page=0,
):

    mangas, total = get_published_mangas(
        page=page,
    )

    if not mangas:

        await query.message.reply_text(
            "📚 Kutubxona hozircha bo‘sh.",
            reply_markup=back_keyboard(),
        )

        return

    await query.message.reply_text(
        "📚 <b>MANGA KUTUBXONASI</b>\n\n"
        f"Jami manga: {total}\n"
        "Kerakli asarni tanlang:",
        parse_mode=ParseMode.HTML,
        reply_markup=library_keyboard(
            mangas,
            page,
            total,
        ),
    )


# ============================================================
# SHOW MANGA DETAILS
# ============================================================

async def show_manga_details(
    query,
    context,
    manga_id,
):

    manga = get_manga(manga_id)

    if not manga or not row_value(
        manga,
        "is_published",
        0,
    ):

        await query.message.reply_text(
            "❌ Manga topilmadi."
        )

        return

    chapters = get_manga_chapters(
        manga_id
    )

    description = escape_html(
        row_value(
            manga,
            "description",
            "Tavsif mavjud emas.",
        )
    )

    title = escape_html(
        row_value(
            manga,
            "title",
            "Nomsiz",
        )
    )

    text_value = (
        f"📘 <b>{title}</b>\n\n"
        f"{description}\n\n"
        f"📖 Boblar soni: {len(chapters)}"
    )

    keyboard = chapters_keyboard(
        manga_id,
        chapters,
    )

    cover_file_id = row_value(
        manga,
        "cover_file_id",
        "",
    )

    if cover_file_id:

        try:

            await query.message.reply_photo(
                photo=cover_file_id,
                caption=text_value,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )

            return

        except Exception:
            log.warning(
                "Manga cover could not be sent."
            )

    await query.message.reply_text(
        text_value,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


# ============================================================
# SEND MANGA PAGE
# ============================================================

async def send_manga_page(
    query,
    context,
    chapter_id,
    page_number,
):

    chapter = get_chapter(chapter_id)

    if not chapter:
        await query.message.reply_text(
            "❌ Bob topilmadi."
        )
        return

    manga_id = row_value(
        chapter,
        "manga_id",
        0,
    )

    manga = get_manga(manga_id)

    page = get_chapter_page(
        chapter_id,
        page_number,
    )

    if not page:

        await query.message.reply_text(
            "❌ Bu sahifa mavjud emas."
        )

        return

    file_id = row_value(
        page,
        "telegram_file_id",
        "",
    )

    if not file_id:

        await query.message.reply_text(
            "❌ Sahifa fayli topilmadi."
        )

        return

    try:

        await context.bot.send_photo(
            chat_id=query.message.chat_id,
            photo=file_id,
            caption=(
                f"📘 {escape_html(row_value(manga, 'title', 'Manga'))}\n"
                f"📖 {escape_html(row_value(chapter, 'title', 'Bob'))}\n"
                f"📄 Sahifa: {page_number}"
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        "⬅️ Oldingi",
                        callback_data=(
                            f"pg:{chapter_id}:{page_number - 1}"
                        ),
                    ),
                    InlineKeyboardButton(
                        "Keyingi ➡️",
                        callback_data=(
                            f"pg:{chapter_id}:{page_number + 1}"
                        ),
                    ),
                ],
                [
                    InlineKeyboardButton(
                        "📚 Boblar",
                        callback_data=(
                            f"read:{manga_id}"
                        ),
                    )
                ],
            ]),
        )

        save_reading_progress(
            query.from_user.id,
            manga_id,
            chapter_id,
            page_number,
        )

    except Exception as error:

        log.exception(
            "Manga page sending error"
        )

        await query.message.reply_text(
            "❌ Sahifani yuborishda xatolik: "
            + escape_html(error),
            parse_mode=ParseMode.HTML,
        )


# ============================================================
# LIBRARY CALLBACKS
# ============================================================

async def library_callback(
    update,
    context,
):

    query = update.callback_query

    data = query.data or ""

    if data.startswith("lib:page:"):

        try:
            page = int(
                data.split(":")[2]
            )
        except (ValueError, IndexError):
            page = 0

        mangas, total = get_published_mangas(
            page=page,
        )

        await query.message.reply_text(
            "📚 <b>MANGA KUTUBXONASI</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=library_keyboard(
                mangas,
                page,
                total,
            ),
        )

        return

    if data.startswith("lib:manga:"):

        try:
            manga_id = int(
                data.split(":")[2]
            )
        except (ValueError, IndexError):
            return

        await show_manga_details(
            query,
            context,
            manga_id,
        )

        return

    if data.startswith("ch:"):

        try:
            chapter_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        pages = get_chapter_pages(
            chapter_id
        )

        if not pages:

            await query.message.reply_text(
                "❌ Bu bobda sahifalar yo‘q."
            )

            return

        await send_manga_page(
            query,
            context,
            chapter_id,
            1,
        )

        return

    if data.startswith("pg:"):

        try:

            _, chapter_id, page_number = (
                data.split(":")
            )

            chapter_id = int(chapter_id)
            page_number = int(page_number)

        except (ValueError, IndexError):
            return

        if page_number < 1:

            await query.answer(
                "Bu birinchi sahifa.",
                show_alert=True,
            )

            return

        pages = get_chapter_pages(
            chapter_id
        )

        if page_number > len(pages):

            await query.answer(
                "Bu oxirgi sahifa.",
                show_alert=True,
            )

            return

        await send_manga_page(
            query,
            context,
            chapter_id,
            page_number,
        )

        return

    if data.startswith("read:"):

        try:
            manga_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        await show_manga_details(
            query,
            context,
            manga_id,
        )

        return

# ============================================================
# ADMIN KEYBOARD
# ============================================================

def admin_keyboard():

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "➕ Manga qo‘shish",
                callback_data="admin_add",
            )
        ],
        [
            InlineKeyboardButton(
                "📚 Manga ro‘yxati",
                callback_data="admin_list",
            )
        ],
        [
            InlineKeyboardButton(
                "📊 Statistika",
                callback_data="admin_stats",
            )
        ],
        [
            InlineKeyboardButton(
                "📢 Xabar yuborish",
                callback_data="admin_broadcast",
            )
        ],
        [
            InlineKeyboardButton(
                "⬅️ Bosh menyu",
                callback_data="home",
            )
        ],
    ])


# ============================================================
# ADMIN PANEL
# ============================================================

async def show_admin_panel(
    query,
    context,
):

    if not is_admin(query.from_user.id):
        return

    await query.message.reply_text(
        "🛠 <b>ADMIN PANEL</b>\n\n"
        "Kerakli bo‘limni tanlang:",
        parse_mode=ParseMode.HTML,
        reply_markup=admin_keyboard(),
    )


# ============================================================
# ADMIN STATISTICS
# ============================================================

def admin_stats():

    with db_connection() as db:

        users = db.execute("""
            SELECT COUNT(*) AS total
            FROM users
        """).fetchone()

        mangas = db.execute("""
            SELECT COUNT(*) AS total
            FROM mangas
        """).fetchone()

        published = db.execute("""
            SELECT COUNT(*) AS total
            FROM mangas
            WHERE is_published = 1
        """).fetchone()

        chapters = db.execute("""
            SELECT COUNT(*) AS total
            FROM chapters
        """).fetchone()

        pages = db.execute("""
            SELECT COUNT(*) AS total
            FROM pages
        """).fetchone()

        translations = db.execute("""
            SELECT COUNT(*) AS total
            FROM history
        """).fetchone()

    return {
        "users": row_value(users, "total", 0),
        "mangas": row_value(mangas, "total", 0),
        "published": row_value(published, "total", 0),
        "chapters": row_value(chapters, "total", 0),
        "pages": row_value(pages, "total", 0),
        "translations": row_value(translations, "total", 0),
    }


# ============================================================
# ADMIN MANGA LIST
# ============================================================

def get_all_mangas():

    with db_connection() as db:
        return db.execute("""
            SELECT *
            FROM mangas
            ORDER BY id DESC
        """).fetchall()


async def admin_list_mangas(
    query,
    context,
):

    mangas = get_all_mangas()

    if not mangas:

        await query.message.reply_text(
            "📚 Hozircha manga mavjud emas."
        )

        return

    keyboard = []

    for manga in mangas:

        status = (
            "🟢"
            if row_value(manga, "is_published", 0)
            else "🟡"
        )

        title = row_value(
            manga,
            "title",
            "Nomsiz",
        )

        keyboard.append([
            InlineKeyboardButton(
                f"{status} {title}"[:60],
                callback_data=f"admin_manga:{manga['id']}",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Admin panel",
            callback_data="admin",
        )
    ])

    await query.message.reply_text(
        "📚 <b>BARCHA MANGALAR</b>\n\n"
        "🟢 Nashr qilingan\n"
        "🟡 Qoralama",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


# ============================================================
# CREATE MANGA
# ============================================================

def create_manga(
    title,
    description,
    cover_file_id,
    admin_id,
):

    with db_connection() as db:

        cursor = db.execute("""
            INSERT INTO mangas (
                title,
                description,
                cover_file_id,
                created_by,
                created_at,
                is_published,
                rights_confirmed
            )
            VALUES (?, ?, ?, ?, ?, 0, 1)
        """, (
            title,
            description,
            cover_file_id or "",
            admin_id,
            now_string(),
        ))

        return cursor.lastrowid


# ============================================================
# ADD MANGA CONVERSATION
# ============================================================

async def admin_add_manga_start(
    update,
    context,
):

    if not is_admin(
        update.effective_user.id
    ):
        return ConversationHandler.END

    context.user_data["new_manga"] = {
        "title": "",
        "description": "",
        "cover_file_id": "",
    }

    await update.effective_message.reply_text(
        "➕ <b>YANGI MANGA</b>\n\n"
        "Manga nomini yuboring:",
        parse_mode=ParseMode.HTML,
    )

    return ADMIN_MANGA_TITLE


async def admin_receive_manga_title(
    update,
    context,
):

    title = (
        update.effective_message.text or ""
    ).strip()

    if len(title) < 2:

        await update.effective_message.reply_text(
            "❌ Nom juda qisqa. Qayta yuboring."
        )

        return ADMIN_MANGA_TITLE

    context.user_data["new_manga"]["title"] = title

    await update.effective_message.reply_text(
        "📝 Manga haqida qisqacha tavsif yuboring.\n\n"
        "Tavsif kerak bo‘lmasa /skip yuboring."
    )

    return ADMIN_MANGA_DESCRIPTION


async def admin_receive_manga_description(
    update,
    context,
):

    description = (
        update.effective_message.text or ""
    ).strip()

    if description == "/skip":
        description = ""

    context.user_data["new_manga"]["description"] = (
        description
    )

    await update.effective_message.reply_text(
        "🖼 Manga muqovasini rasm sifatida yuboring.\n\n"
        "Muqova kerak bo‘lmasa /skip yuboring."
    )

    return ADMIN_MANGA_COVER


async def admin_receive_manga_cover(
    update,
    context,
):

    cover_file_id = ""

    message = update.effective_message

    if message.photo:

        cover_file_id = message.photo[-1].file_id

    elif (
        message.text
        and message.text.strip() == "/skip"
    ):

        cover_file_id = ""

    else:

        await message.reply_text(
            "❌ Rasm yuboring yoki /skip yozing."
        )

        return ADMIN_MANGA_COVER

    data = context.user_data.get(
        "new_manga",
        {},
    )

    manga_id = create_manga(
        title=data.get("title", "Nomsiz"),
        description=data.get("description", ""),
        cover_file_id=cover_file_id,
        admin_id=update.effective_user.id,
    )

    context.user_data.pop(
        "new_manga",
        None,
    )

    await message.reply_text(
        "✅ <b>Manga yaratildi!</b>\n\n"
        f"🆔 ID: <code>{manga_id}</code>\n"
        "📌 Holati: qoralama\n\n"
        "Endi bob qo‘shish uchun:\n"
        f"<code>/addchapter {manga_id} 1 1-bob</code>",
        parse_mode=ParseMode.HTML,
    )

    return ConversationHandler.END


async def admin_cancel_manga(
    update,
    context,
):

    context.user_data.pop(
        "new_manga",
        None,
    )

    await update.effective_message.reply_text(
        "❌ Manga yaratish bekor qilindi."
    )

    return ConversationHandler.END


# ============================================================
# ADD CHAPTER
# ============================================================

async def admin_add_chapter_command(
    update,
    context,
):

    user_id = update.effective_user.id

    if not is_admin(user_id):
        return

    if len(context.args) < 3:

        await update.message.reply_text(
            "Foydalanish:\n"
            "<code>/addchapter MANGA_ID BOB_RAQAMI BOB_NOMI</code>\n\n"
            "Masalan:\n"
            "<code>/addchapter 1 1 1-bob</code>",
            parse_mode=ParseMode.HTML,
        )

        return

    try:

        manga_id = int(context.args[0])
        chapter_number = float(context.args[1])

        title = " ".join(
            context.args[2:]
        )

    except ValueError:

        await update.message.reply_text(
            "❌ Manga ID yoki bob raqami noto‘g‘ri."
        )

        return

    manga = get_manga(manga_id)

    if not manga:

        await update.message.reply_text(
            "❌ Bunday manga topilmadi."
        )

        return

    with db_connection() as db:

        cursor = db.execute("""
            INSERT INTO chapters (
                manga_id,
                title,
                chapter_number,
                created_at,
                is_published
            )
            VALUES (?, ?, ?, ?, 0)
        """, (
            manga_id,
            title,
            chapter_number,
            now_string(),
        ))

        chapter_id = cursor.lastrowid

    context.user_data["upload_chapter_id"] = (
        chapter_id
    )

    context.user_data["upload_page_number"] = 1

    await update.message.reply_text(
        "✅ Bob yaratildi.\n\n"
        f"🆔 Bob ID: {chapter_id}\n"
        "Endi sahifalarni rasmlar ko‘rinishida yuboring.\n\n"
        "Yuklash tugagach /done yuboring."
    )


# ============================================================
# SAVE CHAPTER PAGE
# ============================================================

async def admin_receive_page(
    update,
    context,
):

    user_id = update.effective_user.id

    if not is_admin(user_id):
        return

    chapter_id = context.user_data.get(
        "upload_chapter_id"
    )

    if not chapter_id:
        return

    message = update.effective_message

    if not message.photo:

        await message.reply_text(
            "❌ Bob sahifasini rasm sifatida yuboring."
        )

        return

    file_id = message.photo[-1].file_id

    page_number = context.user_data.get(
        "upload_page_number",
        1,
    )

    try:

        with db_connection() as db:

            db.execute("""
                INSERT INTO pages (
                    chapter_id,
                    page_number,
                    telegram_file_id,
                    image_url,
                    created_at
                )
                VALUES (?, ?, ?, '', ?)
            """, (
                chapter_id,
                page_number,
                file_id,
                now_string(),
            ))

        context.user_data["upload_page_number"] = (
            page_number + 1
        )

        await message.reply_text(
            f"✅ {page_number}-sahifa saqlandi."
        )

    except sqlite3.IntegrityError:

        await message.reply_text(
            "❌ Bu sahifa raqami avval saqlangan."
        )

    except Exception:

        log.exception(
            "Admin page upload error"
        )

        await message.reply_text(
            "❌ Sahifani saqlashda xatolik."
        )


# ============================================================
# FINISH CHAPTER UPLOAD
# ============================================================

async def admin_done_command(
    update,
    context,
):

    if not is_admin(
        update.effective_user.id
    ):
        return

    chapter_id = context.user_data.get(
        "upload_chapter_id"
    )

    if not chapter_id:

        await update.message.reply_text(
            "Hozir yuklanayotgan bob yo‘q."
        )

        return

    pages = get_chapter_pages(
        chapter_id
    )

    if not pages:

        await update.message.reply_text(
            "❌ Bobda sahifa yo‘q. Avval rasmlar yuboring."
        )

        return

    context.user_data.pop(
        "upload_chapter_id",
        None,
    )

    context.user_data.pop(
        "upload_page_number",
        None,
    )

    await update.message.reply_text(
        f"✅ Bob saqlandi.\n"
        f"📄 Sahifalar: {len(pages)}\n\n"
        "Bobni nashr qilish uchun admin panelidan "
        "manga bo‘limini tanlang."
    )


# ============================================================
# PUBLISH MANGA
# ============================================================

def publish_manga(manga_id):

    with db_connection() as db:

        manga = db.execute("""
            SELECT *
            FROM mangas
            WHERE id = ?
        """, (manga_id,)).fetchone()

        if not manga:
            return False, "Manga topilmadi."

        chapters = db.execute("""
            SELECT *
            FROM chapters
            WHERE manga_id = ?
        """, (manga_id,)).fetchall()

        if not chapters:
            return False, "Avval bob qo‘shing."

        for chapter in chapters:

            count = db.execute("""
                SELECT COUNT(*) AS total
                FROM pages
                WHERE chapter_id = ?
            """, (
                chapter["id"],
            )).fetchone()

            if row_value(count, "total", 0) == 0:

                return (
                    False,
                    f"{chapter['title']} bobida sahifa yo‘q.",
                )

        db.execute("""
            UPDATE chapters
            SET is_published = 1
            WHERE manga_id = ?
        """, (manga_id,))

        db.execute("""
            UPDATE mangas
            SET is_published = 1
            WHERE id = ?
        """, (manga_id,))

    return True, "Manga nashr qilindi."


# ============================================================
# DELETE MANGA
# ============================================================

def delete_manga(manga_id):

    with db_connection() as db:

        cursor = db.execute("""
            DELETE FROM mangas
            WHERE id = ?
        """, (manga_id,))

        return cursor.rowcount > 0

# ============================================================
# ADMIN MANGA DETAILS
# ============================================================

async def admin_manga_details(
    query,
    context,
    manga_id,
):

    manga = get_manga(manga_id)

    if not manga:
        await query.message.reply_text(
            "❌ Manga topilmadi."
        )
        return

    chapters = []

    with db_connection() as db:
        chapters = db.execute("""
            SELECT *
            FROM chapters
            WHERE manga_id = ?
            ORDER BY chapter_number ASC
        """, (manga_id,)).fetchall()

    title = escape_html(
        row_value(manga, "title", "Nomsiz")
    )

    status = (
        "🟢 Nashr qilingan"
        if row_value(manga, "is_published", 0)
        else "🟡 Qoralama"
    )

    keyboard = []

    for chapter in chapters:

        count = len(
            get_chapter_pages(chapter["id"])
        )

        keyboard.append([
            InlineKeyboardButton(
                f"📖 {chapter['title']} — {count} sahifa",
                callback_data="admin_noop",
            )
        ])

    if row_value(manga, "is_published", 0):

        keyboard.append([
            InlineKeyboardButton(
                "📕 Nashrdan olish",
                callback_data=f"admin_unpublish:{manga_id}",
            )
        ])

    else:

        keyboard.append([
            InlineKeyboardButton(
                "🚀 Nashr qilish",
                callback_data=f"admin_publish:{manga_id}",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "🗑 Mangani o‘chirish",
            callback_data=f"admin_delete:{manga_id}",
        )
    ])

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Manga ro‘yxati",
            callback_data="admin_list",
        )
    ])

    await query.message.reply_text(
        f"📘 <b>{title}</b>\n\n"
        f"Holati: {status}\n"
        f"Boblar: {len(chapters)}",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


# ============================================================
# ADMIN CALLBACK ROUTER
# ============================================================

async def admin_callback(
    update,
    context,
):

    query = update.callback_query

    if not is_admin(query.from_user.id):
        return

    data = query.data or ""

    if data == "admin":

        await show_admin_panel(
            query,
            context,
        )

        return

    if data == "admin_add":

        await query.message.reply_text(
            "➕ Manga qo‘shish uchun:\n"
            "<code>/addmanga</code>\n\n"
            "Bob qo‘shish uchun:\n"
            "<code>/addchapter MANGA_ID BOB_RAQAMI NOMI</code>",
            parse_mode=ParseMode.HTML,
        )

        return

    if data == "admin_list":

        await admin_list_mangas(
            query,
            context,
        )

        return

    if data == "admin_stats":

        stats = admin_stats()

        text_value = (
            "📊 <b>BOT STATISTIKASI</b>\n\n"
            f"👥 Foydalanuvchilar: {stats['users']}\n"
            f"📚 Jami manga: {stats['mangas']}\n"
            f"🟢 Nashr qilingan: {stats['published']}\n"
            f"📖 Boblar: {stats['chapters']}\n"
            f"🖼 Sahifalar: {stats['pages']}\n"
            f"🌐 Tarjimalar: {stats['translations']}\n\n"
            "♾ Ichki kunlik limit: yo‘q."
        )

        await query.message.reply_text(
            text_value,
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )

        return

    if data == "admin_broadcast":

        await query.message.reply_text(
            "📢 Xabar yuborish uchun:\n\n"
            "<code>/broadcast Xabar matni</code>",
            parse_mode=ParseMode.HTML,
        )

        return

    if data == "admin_noop":

        await query.answer()
        return

    if data.startswith("admin_manga:"):

        try:
            manga_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        await admin_manga_details(
            query,
            context,
            manga_id,
        )

        return

    if data.startswith("admin_publish:"):

        try:
            manga_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        success, message = publish_manga(
            manga_id
        )

        await query.message.reply_text(
            ("✅ " if success else "❌ ") + message
        )

        return

    if data.startswith("admin_unpublish:"):

        try:
            manga_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        with db_connection() as db:

            db.execute("""
                UPDATE mangas
                SET is_published = 0
                WHERE id = ?
            """, (manga_id,))

            db.execute("""
                UPDATE chapters
                SET is_published = 0
                WHERE manga_id = ?
            """, (manga_id,))

        await query.message.reply_text(
            "✅ Manga nashrdan olindi."
        )

        return

    if data.startswith("admin_delete:"):

        try:
            manga_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "✅ Ha, o‘chirilsin",
                    callback_data=f"admin_confirm_delete:{manga_id}",
                ),
                InlineKeyboardButton(
                    "❌ Bekor qilish",
                    callback_data=f"admin_manga:{manga_id}",
                ),
            ]
        ])

        await query.message.reply_text(
            "⚠️ Ushbu manga va uning boblarini "
            "butunlay o‘chirishni tasdiqlaysizmi?",
            reply_markup=keyboard,
        )

        return

    if data.startswith("admin_confirm_delete:"):

        try:
            manga_id = int(
                data.split(":")[1]
            )
        except (ValueError, IndexError):
            return

        deleted = delete_manga(
            manga_id
        )

        await query.message.reply_text(
            "✅ Manga o‘chirildi."
            if deleted
            else "❌ Manga topilmadi."
        )

        return


# ============================================================
# ADMIN BROADCAST
# ============================================================

async def broadcast_command(
    update,
    context,
):

    if not is_admin(
        update.effective_user.id
    ):
        return

    if not context.args:

        await update.message.reply_text(
            "Foydalanish:\n"
            "/broadcast Xabar matni"
        )

        return

    text_value = " ".join(
        context.args
    )

    with db_connection() as db:

        users = db.execute("""
            SELECT user_id
            FROM users
        """).fetchall()

    sent = 0
    failed = 0

    status = await update.message.reply_text(
        "📢 Xabar yuborish boshlandi..."
    )

    for user in users:

        user_id = user["user_id"]

        try:

            await context.bot.send_message(
                chat_id=user_id,
                text=text_value,
            )

            sent += 1

        except Exception as error:

            failed += 1

            log.warning(
                "Broadcast failed for %s: %s",
                user_id,
                error,
            )

        await asyncio.sleep(0.05)

    await status.edit_text(
        "✅ <b>Xabar yuborish tugadi.</b>\n\n"
        f"📨 Yuborildi: {sent}\n"
        f"❌ Yuborilmadi: {failed}",
        parse_mode=ParseMode.HTML,
    )


# ============================================================
# ADMIN IMAGE HANDLER SAFETY
# ============================================================

_original_image_handler = handle_image_translation


async def safe_image_handler(
    update,
    context,
):

    # Admin bob sahifalarini yuklayotgan bo‘lsa,
    # rasm tarjima handleriga yuborilmaydi.
    if context.user_data.get(
        "upload_chapter_id"
    ):
        return

    await _original_image_handler(
        update,
        context,
    )


# ============================================================
# ADMIN COMMANDS
# ============================================================

async def admin_command(
    update,
    context,
):

    if not is_admin(
        update.effective_user.id
    ):
        return

    await update.message.reply_text(
        "🛠 <b>ADMIN PANEL</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=admin_keyboard(),
    )

# ============================================================
# ERROR HANDLER
# ============================================================

async def global_error_handler(
    update,
    context,
):

    log.exception(
        "Unhandled bot error",
        exc_info=context.error,
    )

    if update and update.effective_message:

        try:

            await update.effective_message.reply_text(
                "❌ Kutilmagan xatolik yuz berdi. "
                "Birozdan so‘ng qayta urinib ko‘ring."
            )

        except Exception:
            pass


# ============================================================
# TEXT HANDLER WRAPPER
# ============================================================

_original_text_handler = handle_text_message


async def safe_text_handler(
    update,
    context,
):

    if context.user_data.get("new_manga"):
        return

    if context.user_data.get("upload_chapter_id"):
        return

    await _original_text_handler(
        update,
        context,
    )


# ============================================================
# BOT INITIALIZATION
# ============================================================

def build_application():

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN .env faylida ko‘rsatilmagan."
        )

    if not GEMINI_API_KEY:
        raise RuntimeError(
            "GEMINI_API_KEY .env faylida ko‘rsatilmagan."
        )

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    # ----------------------------------------
    # Manga yaratish ConversationHandler
    # ----------------------------------------

    add_manga_conversation = ConversationHandler(

        entry_points=[
            CommandHandler(
                "addmanga",
                admin_add_manga_start,
            )
        ],

        states={

            ADMIN_MANGA_TITLE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_receive_manga_title,
                )
            ],

            ADMIN_MANGA_DESCRIPTION: [
                MessageHandler(
                    filters.TEXT,
                    admin_receive_manga_description,
                )
            ],

            ADMIN_MANGA_COVER: [
                MessageHandler(
                    filters.PHOTO,
                    admin_receive_manga_cover,
                ),
                CommandHandler(
                    "skip",
                    admin_receive_manga_cover,
                ),
            ],
        },

        fallbacks=[
            CommandHandler(
                "cancel",
                admin_cancel_manga,
            )
        ],

        allow_reentry=True,
        per_user=True,
        per_chat=True,
    )

    application.add_handler(
        add_manga_conversation,
        group=0,
    )

    # ----------------------------------------
    # Commands
    # ----------------------------------------

    application.add_handler(
        CommandHandler(
            "start",
            start_command,
        ),
        group=0,
    )

    application.add_handler(
        CommandHandler(
            "help",
            help_command,
        ),
        group=0,
    )

    application.add_handler(
        CommandHandler(
            "admin",
            admin_command,
        ),
        group=0,
    )

    application.add_handler(
        CommandHandler(
            "addchapter",
            admin_add_chapter_command,
        ),
        group=0,
    )

    application.add_handler(
        CommandHandler(
            "done",
            admin_done_command,
        ),
        group=0,
    )

    application.add_handler(
        CommandHandler(
            "broadcast",
            broadcast_command,
        ),
        group=0,
    )

    # ----------------------------------------
    # Callback router
    # ----------------------------------------

    application.add_handler(
        CallbackQueryHandler(
            menu_callback
        ),
        group=0,
    )

    # ----------------------------------------
    # Admin manga sahifalarini qabul qilish
    # ----------------------------------------

    application.add_handler(
        MessageHandler(
            filters.PHOTO,
            admin_receive_page,
        ),
        group=1,
    )

    # ----------------------------------------
    # Manga/manhwa rasm tarjimasi
    # ----------------------------------------

    application.add_handler(
        MessageHandler(
            filters.PHOTO | filters.Document.IMAGE,
            safe_image_handler,
        ),
        group=2,
    )

    # ----------------------------------------
    # Oddiy matn
    # ----------------------------------------

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            safe_text_handler,
        ),
        group=3,
    )

    # ----------------------------------------
    # Error handler
    # ----------------------------------------

    application.add_error_handler(
        global_error_handler
    )

    return application


# ============================================================
# MAIN
# ============================================================

def main():

    init_database()

    application = build_application()

    log.info(
        "MangaUz AI V3 starting..."
    )

    application.run_polling(
        drop_pending_updates=False,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":

    try:
        main()

    except KeyboardInterrupt:
        log.info("Bot stopped.")

    except Exception:
        log.exception(
            "Bot startup failed."
        )
        raise
