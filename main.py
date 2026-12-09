# ============================================================
# MANGA UZ AI V4
# Manga / Manhwa tarjima Telegram bot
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
import shutil

from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import contextmanager

import httpx
import cv2
import numpy as np 
import fitz
  

from PIL import Image, ImageDraw, ImageFont

from dotenv import load_dotenv

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
)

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
).strip()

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

PDF_MAX_PAGES = int(
    os.getenv("PDF_MAX_PAGES", "30")
)

PDF_DPI = int(
    os.getenv("PDF_DPI", "130")
)

# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    format=(
        "%(asctime)s | %(levelname)s | "
        "%(name)s | %(message)s"
    ),
    level=logging.INFO,
)

log = logging.getLogger("MangaUzAI.V4")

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

(
    ADMIN_MANGA_TITLE,
    ADMIN_MANGA_DESCRIPTION,
    ADMIN_MANGA_COVER,
) = range(3)

DB_LOCK = threading.RLock()

# ============================================================
# DATABASE CONNECTION
# ============================================================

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
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")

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

        # Eski baza mavjud bo‘lsa, undan zaxira nusxa olish.
        if (
            os.path.exists(DB_PATH)
            and os.path.getsize(DB_PATH) > 0
            and not os.path.exists(DB_PATH + ".v4-backup")
        ):

            try:
                shutil.copy2(
                    DB_PATH,
                    DB_PATH + ".v4-backup",
                )

                log.info("Database backup created.")

            except Exception:
                log.exception("Database backup failed.")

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
                    UNIQUE(chapter_id, page_number),
                    FOREIGN KEY(chapter_id)
                        REFERENCES chapters(id)
                        ON DELETE CASCADE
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

            # Eski bazadagi jadvallar uchun xavfsiz migratsiya.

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

                "history": {
                    "original_name": "TEXT DEFAULT ''",
                    "translated_at": "TEXT DEFAULT ''",
                    "language": "TEXT DEFAULT 'uz'",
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

            db.executescript("""

                CREATE INDEX IF NOT EXISTS idx_manga_title
                ON mangas(title);

                CREATE INDEX IF NOT EXISTS idx_chapter_manga
                ON chapters(manga_id);

                CREATE INDEX IF NOT EXISTS idx_page_chapter
                ON pages(chapter_id);

                CREATE INDEX IF NOT EXISTS idx_history_user
                ON history(user_id);

            """)

    log.info("MANGA UZ AI V4 database initialized.")


# ============================================================
# GENERAL HELPERS
# ============================================================

def now_string():

    return datetime.now(
        TIMEZONE
    ).isoformat(timespec="seconds")


def today_string():

    return datetime.now(
        TIMEZONE
    ).strftime("%Y-%m-%d")


def is_admin(user_id):

    return user_id in ADMIN_IDS


def escape_html(value):

    return html.escape(
        str(value or "")
    )


def row_value(row, key, default=None):

    if row is None:
        return default

    try:
        value = row[key]

        return (
            default
            if value is None
            else value
        )

    except (KeyError, IndexError, TypeError):
        return default


def get_user_language(user_id):

    with db_connection() as db:

        row = db.execute(
            """
            SELECT language
            FROM users
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    return row_value(
        row,
        "language",
        DEFAULT_LANGUAGE,
    )


# ============================================================
# USER DATABASE FUNCTIONS
# ============================================================

def ensure_user(user):

    current_time = now_string()

    with DB_LOCK:

        with db_connection() as db:

            db.execute(
                """
                INSERT INTO users (
                    user_id,
                    username,
                    first_name,
                    language,
                    joined_at,
                    last_seen
                )
                VALUES (?, ?, ?, 'uz', ?, ?)

                ON CONFLICT(user_id)
                DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name,
                    last_seen = excluded.last_seen
                """,
                (
                    user.id,
                    user.username or "",
                    user.first_name or "",
                    current_time,
                    current_time,
                ),
            )


def set_user_language(user_id, language):

    if language not in LANGUAGES:
        return False

    with db_connection() as db:

        db.execute(
            """
            UPDATE users
            SET language = ?
            WHERE user_id = ?
            """,
            (language, user_id),
        )

    return True


def add_history(
    user_id,
    original_name,
    language,
):

    with db_connection() as db:

        db.execute(
            """
            INSERT INTO history (
                user_id,
                original_name,
                translated_at,
                language
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                user_id,
                original_name,
                now_string(),
                language,
            ),
        )


def get_user_history(user_id, limit=10):

    with db_connection() as db:

        return db.execute(
            """
            SELECT *
            FROM history
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()


def get_user_count():

    with db_connection() as db:

        row = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM users
            """
        ).fetchone()

    return row_value(row, "total", 0)


# ============================================================
# IMAGE HELPERS
# ============================================================

def detect_image_mime(image_data):

    if image_data.startswith(b"\x89PNG"):
        return "image/png"

    if image_data.startswith(b"\xff\xd8"):
        return "image/jpeg"

    if image_data.startswith(b"GIF8"):
        return "image/gif"

    if image_data.startswith(b"RIFF") and b"WEBP" in image_data[:20]:
        return "image/webp"

    return "image/jpeg"


def open_image(image_data):

    image = Image.open(
        io.BytesIO(image_data)
    )

    image.load()

    image = image.convert("RGB")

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

        raise RuntimeError(
            "GEMINI_API_KEY sozlanmagan."
        )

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

        payload["generationConfig"][
            "responseMimeType"
        ] = "application/json"

    headers = {

        "Content-Type": "application/json",

        "x-goog-api-key": GEMINI_API_KEY,

    }

    timeout = httpx.Timeout(
        GEMINI_TIMEOUT,
        connect=30,
    )

    async with httpx.AsyncClient(
        timeout=timeout
    ) as client:

        response = await client.post(
            url,
            headers=headers,
            json=payload,
        )

    if response.status_code != 200:

        try:

            error_data = response.json()

            error_message = (
                error_data
                .get("error", {})
                .get("message", response.text[:1000])
            )

        except Exception:

            error_message = response.text[:1000]

        raise RuntimeError(
            f"Gemini API HTTP {response.status_code}: "
            f"{error_message}"
        )

    data = response.json()

    candidates = data.get(
        "candidates",
        [],
    )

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
# JSON EXTRACTION
# ============================================================

def extract_json(text_value):

    if not text_value:
        raise ValueError("AI javobi bo‘sh.")

    cleaned = text_value.strip()

    cleaned = re.sub(
        r"^```(?:json)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    cleaned = re.sub(
        r"```$",
        "",
        cleaned,
    )

    cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)

    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")

    if start == -1 or end == -1 or end <= start:

        raise ValueError(
            "AI javobidan JSON topilmadi."
        )

    return json.loads(
        cleaned[start:end + 1]
    )


# ============================================================
# END OF PART 1
# ============================================================
# ============================================================
# IMAGE TRANSLATION — AI ANALYSIS
# ============================================================

IMAGE_ANALYSIS_PROMPT = """
You are an expert manga and manhwa translator and image-layout analyst.

Analyze the supplied manga page carefully.

Your tasks:
1. Detect every readable text region.
2. Include speech bubbles, thoughts, narration boxes,
   signs, labels and sound effects.
3. Translate the detected text into natural Uzbek.
4. Preserve character names and story meaning.
5. Keep each translation short enough to fit its original region.
6. Do not invent text that is not visible.
7. Do not combine separate speech bubbles.
8. Return bounding boxes using normalized coordinates
   from 0 to 1000.

Return ONLY valid JSON in this exact structure:

{
  "items": [
    {
      "original": "Original English text",
      "translated": "Uzbek translation",
      "type": "dialogue",
      "box": [100, 100, 400, 250],
      "polygon": [
        [110, 110],
        [390, 110],
        [390, 240],
        [110, 240]
      ],
      "confidence": 0.95
    }
  ]
}

Rules:
- box format: [x1, y1, x2, y2].
- polygon is optional.
- Coordinates must be between 0 and 1000.
- type must be one of:
  dialogue, narration, thought, sign, sound_effect, other.
- Include all readable text, even small text.
- If no text is visible, return {"items": []}.
- Do not return markdown or explanations.
"""


def encode_image_for_gemini(image_data):

    return {
        "inlineData": {
            "mimeType": detect_image_mime(image_data),
            "data": base64.b64encode(
                image_data
            ).decode("ascii"),
        }
    }


async def analyze_manga_image(image_data):

    image = open_image(image_data)

    # AI ga yuboriladigan rasmni ixchamlashtirish.
    analysis_data = image_to_bytes(
        image,
        "JPEG",
    )

    image_part = encode_image_for_gemini(
        analysis_data
    )

    response = await gemini_request(
        parts=[image_part],
        prompt=IMAGE_ANALYSIS_PROMPT,
        response_json=True,
    )

    result = extract_json(response)

    items = result.get("items", [])

    if not isinstance(items, list):
        raise ValueError(
            "AI noto‘g‘ri matn ro‘yxatini qaytardi."
        )

    valid_items = []

    for item in items:

        if not isinstance(item, dict):
            continue

        original = str(
            item.get("original", "")
        ).strip()

        translated = str(
            item.get("translated", "")
        ).strip()

        box = item.get("box")

        if not original or not translated:
            continue

        if (
            not isinstance(box, list)
            or len(box) != 4
        ):
            continue

        try:

            x1, y1, x2, y2 = [
                max(0, min(1000, int(float(v))))
                for v in box
            ]

        except (ValueError, TypeError):
            continue

        if x2 <= x1 or y2 <= y1:
            continue

        item_type = str(
            item.get("type", "other")
        ).lower()

        allowed_types = {
            "dialogue",
            "narration",
            "thought",
            "sign",
            "sound_effect",
            "other",
        }

        if item_type not in allowed_types:
            item_type = "other"

        valid_items.append({
            "original": original,
            "translated": translated,
            "type": item_type,
            "box": [x1, y1, x2, y2],
            "polygon": item.get("polygon"),
            "confidence": item.get(
                "confidence",
                0.5,
            ),
        })

    return valid_items


# ============================================================
# IMAGE COORDINATES
# ============================================================

def normalized_box_to_pixels(box, width, height):

    x1, y1, x2, y2 = box

    return (
        int(x1 * width / 1000),
        int(y1 * height / 1000),
        int(x2 * width / 1000),
        int(y2 * height / 1000),
    )


def normalized_polygon_to_pixels(
    polygon,
    width,
    height,
):

    if not isinstance(polygon, list):
        return None

    points = []

    for point in polygon:

        if (
            not isinstance(point, list)
            or len(point) != 2
        ):
            continue

        try:

            x = max(
                0,
                min(1000, float(point[0])),
            )

            y = max(
                0,
                min(1000, float(point[1])),
            )

        except (ValueError, TypeError):
            continue

        points.append((
            int(x * width / 1000),
            int(y * height / 1000),
        ))

    if len(points) < 3:
        return None

    return points


# ============================================================
# TEXT CLEANUP
# ============================================================

def build_text_mask(image_size, items):

    width, height = image_size

    mask = np.zeros(
        (height, width),
        dtype=np.uint8,
    )

    for item in items:

        box = item["box"]

        x1, y1, x2, y2 = normalized_box_to_pixels(
            box,
            width,
            height,
        )

        # Matn chegarasidan ozgina kengroq hudud.
        padding = max(
            3,
            int(min(width, height) * 0.004),
        )

        x1 = max(0, x1 - padding)
        y1 = max(0, y1 - padding)
        x2 = min(width - 1, x2 + padding)
        y2 = min(height - 1, y2 + padding)

        polygon = normalized_polygon_to_pixels(
            item.get("polygon"),
            width,
            height,
        )

        if polygon:

            points = np.array(
                polygon,
                dtype=np.int32,
            )

            cv2.fillPoly(
                mask,
                [points],
                255,
            )

        else:

            cv2.rectangle(
                mask,
                (x1, y1),
                (x2, y2),
                255,
                thickness=-1,
            )

    return mask


def clean_original_text(image, items):

    if not items:
        return image.copy()

    rgb = np.array(
        image.convert("RGB")
    )

    bgr = cv2.cvtColor(
        rgb,
        cv2.COLOR_RGB2BGR,
    )

    mask = build_text_mask(
        image.size,
        items,
    )

    # Inpainting asl rasm fonini taxmin qilib tiklaydi.
    # Murakkab fonlarda natija mukammal bo‘lmasligi mumkin.
    cleaned = cv2.inpaint(
        bgr,
        mask,
        5,
        cv2.INPAINT_TELEA,
    )

    cleaned_rgb = cv2.cvtColor(
        cleaned,
        cv2.COLOR_BGR2RGB,
    )

    return Image.fromarray(
        cleaned_rgb
    )


# ============================================================
# FONT HELPERS
# ============================================================

def load_font(size):

    size = max(8, int(size))

    possible_paths = [
        FONT_PATH,
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ]

    for path in possible_paths:

        try:

            if path and os.path.exists(path):

                return ImageFont.truetype(
                    path,
                    size=size,
                )

        except Exception:
            continue

    return ImageFont.load_default()


def measure_text(draw, text, font):

    box = draw.textbbox(
        (0, 0),
        text,
        font=font,
    )

    return (
        box[2] - box[0],
        box[3] - box[1],
    )


def wrap_text(draw, text, font, max_width):

    words = str(text).split()

    if not words:
        return []

    lines = []
    current = ""

    for word in words:

        candidate = (
            word
            if not current
            else current + " " + word
        )

        text_width, _ = measure_text(
            draw,
            candidate,
            font,
        )

        if text_width <= max_width:

            current = candidate

        else:

            if current:
                lines.append(current)

            # Juda uzun bitta so‘z ham sig‘masa,
            # uni alohida qatorga chiqaramiz.
            current = word

    if current:
        lines.append(current)

    return lines


def fit_translation(
    draw,
    text,
    max_width,
    max_height,
    preferred_size,
):

    min_size = 9

    for size in range(
        preferred_size,
        min_size - 1,
        -1,
    ):

        font = load_font(size)

        lines = wrap_text(
            draw,
            text,
            font,
            max_width,
        )

        if not lines:
            continue

        line_heights = [
            measure_text(
                draw,
                line,
                font,
            )[1]
            for line in lines
        ]

        total_height = sum(line_heights)
        total_height += max(0, len(lines) - 1) * 2

        if total_height <= max_height:

            return font, lines

    font = load_font(min_size)

    return (
        font,
        wrap_text(
            draw,
            text,
            font,
            max_width,
        ),
    )


# ============================================================
# TRANSLATION TEXT DRAWING
# ============================================================

def draw_translation(
    image,
    item,
):

    draw = ImageDraw.Draw(image)

    width, height = image.size

    x1, y1, x2, y2 = normalized_box_to_pixels(
        item["box"],
        width,
        height,
    )

    box_width = x2 - x1
    box_height = y2 - y1

    if box_width < 5 or box_height < 5:
        return

    translated = item["translated"].strip()

    if not translated:
        return

    item_type = item.get(
        "type",
        "other",
    )

    padding = max(
        2,
        int(min(box_width, box_height) * 0.06),
    )

    max_width = max(
        5,
        box_width - padding * 2,
    )

    max_height = max(
        5,
        box_height - padding * 2,
    )

    preferred_size = int(
        min(
            box_height * 0.30,
            box_width * 0.13,
            32,
        )
    )

    preferred_size = max(
        10,
        preferred_size,
    )

    font, lines = fit_translation(
        draw,
        translated,
        max_width,
        max_height,
        preferred_size,
    )

    if not lines:
        return

    line_data = []

    total_height = 0

    for line in lines:

        line_width, line_height = measure_text(
            draw,
            line,
            font,
        )

        line_data.append((
            line,
            line_width,
            line_height,
        ))

        total_height += line_height

    line_spacing = max(
        1,
        int(font.size * 0.12),
    )

    total_height += (
        max(0, len(line_data) - 1)
        * line_spacing
    )

    current_y = y1 + (
        box_height - total_height
    ) // 2

    # Oddiy dialog matni qora rangda yoziladi.
    # Tovush effektlariga biroz qalin kontur qo‘shiladi.
    if item_type == "sound_effect":

        fill = (25, 25, 25)
        stroke_width = max(
            1,
            int(font.size * 0.04),
        )

        stroke_fill = (255, 255, 255)

    else:

        fill = (15, 15, 15)
        stroke_width = 0
        stroke_fill = None

    for line, line_width, line_height in line_data:

        current_x = x1 + (
            box_width - line_width
        ) // 2

        draw.text(
            (
                current_x,
                current_y,
            ),
            line,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill,
        )

        current_y += (
            line_height + line_spacing
        )


# ============================================================
# COMPLETE IMAGE TRANSLATION
# ============================================================

async def translate_image_bytes(image_data):

    if not image_data:

        raise ValueError(
            "Rasm ma’lumoti bo‘sh."
        )

    if len(image_data) > MAX_UPLOAD_BYTES:

        raise ValueError(
            f"Rasm hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
        )

    original_image = open_image(
        image_data
    )

    detected_items = await analyze_manga_image(
        image_data
    )

    if not detected_items:

        raise ValueError(
            "Rasmda tarjima qilinadigan matn topilmadi."
        )

    cleaned_image = clean_original_text(
        original_image,
        detected_items,
    )

    for item in detected_items:

        try:

            draw_translation(
                cleaned_image,
                item,
            )

        except Exception:

            log.exception(
                "Translation drawing failed."
            )

    output_data = image_to_bytes(
        cleaned_image,
        "PNG",
    )

    return {
        "image": output_data,
        "items": detected_items,
        "count": len(detected_items),
    }


# ============================================================
# END OF PART 2
# ============================================================
 # ============================================================
# TELEGRAM INTERFACE — KEYBOARDS
# ============================================================

def main_menu_keyboard(user_id):

    keyboard = [
        [
            InlineKeyboardButton(
                "🌐 Rasm tarjimasi",
                callback_data="translate",
            ),
        ],
        [
            InlineKeyboardButton(
                "📚 Manga kutubxonasi",
                callback_data="library",
            ),
        ],
        [
            InlineKeyboardButton(
                "📜 Tarix",
                callback_data="history",
            ),
            InlineKeyboardButton(
                "⚙️ Sozlamalar",
                callback_data="settings",
            ),
        ],
        [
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
                "⬅️ Orqaga",
                callback_data="home",
            )
        ]
    ])


def language_keyboard():

    keyboard = []

    for code, name in LANGUAGES.items():

        keyboard.append([
            InlineKeyboardButton(
                name,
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

    text = (
        "👋 <b>MANGA UZ AI V4</b>\n\n"
        "Manga va manhwa sahifalarini "
        "o‘zbek tiliga tarjima qiluvchi bot.\n\n"
        "📖 Rasm yuboring — bot matnlarni "
        "aniqlaydi, tarjima qiladi va "
        "natijani rasm ko‘rinishida qaytaradi.\n\n"
        "👇 Kerakli bo‘limni tanlang:"
    )

    await update.effective_message.reply_text(
        text,
        reply_markup=main_menu_keyboard(
            user.id
        ),
        parse_mode=ParseMode.HTML,
    )


# ============================================================
# HELP COMMAND
# ============================================================

async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    text = (
        "📖 <b>BOTDAN FOYDALANISH</b>\n\n"
        "1. Rasm tarjimasini tanlang.\n"
        "2. Manga yoki manhwa sahifasini yuboring.\n"
        "3. Bot rasmni AI yordamida tahlil qiladi.\n"
        "4. Matnlarni o‘zbek tiliga tarjima qiladi.\n"
        "5. Tayyorlangan rasmni qaytaradi.\n\n"
        "📌 Rasm aniq va sifatli bo‘lsa, "
        "tarjima ham yaxshiroq chiqadi.\n\n"
        "PDF tarjimasi ham qo‘llab-quvvatlanadi."
    )

    await update.effective_message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=back_keyboard(),
    )


# ============================================================
# TRANSLATION MODE
# ============================================================

async def translate_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    user = update.effective_user

    ensure_user(user)

    context.user_data["awaiting_translation"] = True

    await update.effective_message.reply_text(
        "🌐 <b>RASM TARJIMASI</b>\n\n"
        "Endi manga yoki manhwa sahifasini yuboring.\n\n"
        "📌 Hozircha rasm yuborishingiz mumkin.\n"
        "PDF funksiyasi keyingi qismda ulanadi.",
        parse_mode=ParseMode.HTML,
        reply_markup=back_keyboard(),
    )


# ============================================================
# IMAGE DOWNLOAD
# ============================================================

async def download_telegram_image(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    message = update.effective_message

    if not message:
        raise ValueError("Xabar topilmadi.")

    telegram_file = None

    if message.photo:

        telegram_file = await context.bot.get_file(
            message.photo[-1].file_id
        )

    elif (
        message.document
        and message.document.mime_type
        and message.document.mime_type.startswith(
            "image/"
        )
    ):

        if message.document.file_size:

            if message.document.file_size > MAX_UPLOAD_BYTES:

                raise ValueError(
                    f"Rasm hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
                )

        telegram_file = await context.bot.get_file(
            message.document.file_id
        )

    else:

        raise ValueError(
            "Iltimos, rasm yuboring."
        )

    image_data = await telegram_file.download_as_bytearray()

    image_data = bytes(image_data)

    if len(image_data) > MAX_UPLOAD_BYTES:

        raise ValueError(
            f"Rasm hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
        )

    return image_data


# ============================================================
# TRANSLATION STATUS
# ============================================================

async def safe_edit_message(
    message,
    text,
    reply_markup=None,
):
    try:
        if hasattr(message, "edit_message_text"):
            await message.edit_message_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        else:
            await message.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )

    except Exception:
        log.exception(
            "Status message edit failed."
        )


# ============================================================
# TRANSLATION HANDLER
# ============================================================

async def image_translation_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    message = update.effective_message
    user = update.effective_user

    if not message or not user:
        return

    ensure_user(user)

    # Admin kutubxonaga sahifa yuklayotgan bo‘lsa,
    # tarjima handleri aralashmaydi.
    if context.user_data.get("admin_uploading_page"):
        return

    status_message = await message.reply_text(
        "⏳ <b>Rasm qabul qilindi...</b>\n\n"
        "Rasm tekshirilmoqda.",
        parse_mode=ParseMode.HTML,
    )

    try:

        await context.bot.send_chat_action(
            chat_id=user.id,
            action=ChatAction.TYPING,
        )

        image_data = await download_telegram_image(
            update,
            context,
        )

        await safe_edit_message(
            status_message,
            "🔍 <b>Matnlar aniqlanmoqda...</b>\n\n"
            "AI sahifadagi dialoglar va yozuvlarni tekshirmoqda.",
        )

        await context.bot.send_chat_action(
            chat_id=user.id,
            action=ChatAction.UPLOAD_PHOTO,
        )

        result = await translate_image_bytes(
            image_data
        )

        translated_image = result["image"]

        text_count = result["count"]

        await safe_edit_message(
            status_message,
            "🎨 <b>Tarjima tayyorlanmoqda...</b>\n\n"
            f"Topilgan matnlar: {text_count}",
        )

        output_file = io.BytesIO(
            translated_image
        )

        output_file.name = "mangauz_translation.png"

        await message.reply_document(
            document=output_file,
            filename="mangauz_translation.png",
            caption=(
                "🇺🇿 <b>Tarjima tayyor!</b>\n\n"
                f"📝 Aniqlangan matnlar: {text_count}\n"
                "🤖 MANGA UZ AI V4"
            ),
            parse_mode=ParseMode.HTML,
        )

        add_history(
            user.id,
            "Manga image",
            get_user_language(user.id),
        )

        await safe_edit_message(
            status_message,
            "✅ <b>Tarjima muvaffaqiyatli yakunlandi!</b>",
        )

    except ValueError as error:

        await safe_edit_message(
            status_message,
            "⚠️ <b>Rasm bilan bog‘liq muammo:</b>\n\n"
            + escape_html(error),
        )

    except Exception as error:

        log.exception(
            "Image translation failed for user %s",
            user.id,
        )

        await safe_edit_message(
            status_message,
            "❌ <b>Tarjima vaqtida xatolik yuz berdi.</b>\n\n"
            "Birozdan keyin qayta urinib ko‘ring.\n\n"
            "Xatolik administrator jurnaliga yozildi.",
        )


# ============================================================
# TEXT HANDLER
# ============================================================

async def text_message_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    message = update.effective_message
    user = update.effective_user

    if not message or not user:
        return

    ensure_user(user)

    if context.user_data.get("admin_uploading_page"):
        return

    if context.user_data.get("awaiting_translation"):

        await message.reply_text(
            "📷 Iltimos, matn emas, manga sahifasining rasmini yuboring."
        )

        return

    await message.reply_text(
        "👋 Botdan foydalanish uchun menyudan bo‘lim tanlang.",
        reply_markup=main_menu_keyboard(user.id),
    )



# ============================================================
# V4 — CALLBACK ROUTER
# ============================================================

async def callback_router(update, context):
    query = update.callback_query
    if not query:
        return

    data = query.data or ""
    user_id = query.from_user.id

    if data == "noop":
        await query.answer()
        return

    if data == "home":
        await query.answer()
        await safe_edit_message(
            query,
            "🏠 <b>MANGA UZ AI V4</b>\\n\\nKerakli bo‘limni tanlang:",
            reply_markup=main_menu_keyboard(user_id),
        )
        return

    if data == "translate":
        await query.answer()
        context.user_data["awaiting_translation"] = True
        await safe_edit_message(
            query,
            "🖼 Manga sahifasini yoki PDF faylni yuboring.\\n\\n"
            "Men uni o‘zbek tiliga tarjima qilib beraman.",
            reply_markup=back_keyboard(),
        )
        return

    if data == "settings":
        await query.answer()
        await safe_edit_message(
            query,
            "⚙️ <b>SOZLAMALAR</b>\\n\\nTarjima tilini tanlang:",
            reply_markup=language_keyboard(),
        )
        return

    if data.startswith("lang:"):
        language = data.split(":", 1)[1]
        if language not in LANGUAGES:
            await query.answer("Noto‘g‘ri til.", show_alert=True)
            return
        ensure_user(query.from_user)
        set_user_language(user_id, language)
        await query.answer("Til saqlandi.")
        await safe_edit_message(
            query,
            "✅ Tarjima tili o‘zgartirildi.",
            reply_markup=main_menu_keyboard(user_id),
        )
        return

    if data == "history":
        await query.answer()
        history = get_user_history(user_id)
        if not history:
            text = "📜 Tarjima tarixingiz hozircha bo‘sh."
        else:
            lines = ["📜 <b>TARJIMA TARIXI</b>\\n"]
            for item in history[:10]:
                created = row_value(item, "translated_at", "")
                name = row_value(item, "original_name", "Tarjima")
                lines.append(
                    f"• {escape_html(str(name))} — "
                    f"{escape_html(str(created))}"
                )
            text = "\\n".join(lines)
        await safe_edit_message(query, text, reply_markup=back_keyboard())
        return

    if data == "library":
        await query.answer()
        await show_library(query, page=0)
        return

    if data.startswith("library_page:"):
        await query.answer()
        try:
            page = max(0, int(data.split(":", 1)[1]))
        except ValueError:
            await query.answer("Sahifa raqami noto‘g‘ri.", show_alert=True)
            return
        await show_library(query, page=page)
        return

    if data.startswith("manga:"):
        await query.answer()
        try:
            manga_id = int(data.split(":", 1)[1])
        except ValueError:
            await query.answer("Manga ID noto‘g‘ri.", show_alert=True)
            return
        await show_manga_detail(query, manga_id, user_id)
        return

    if data.startswith("chapters:"):
        await query.answer()
        try:
            manga_id = int(data.split(":", 1)[1])
        except ValueError:
            await query.answer("Manga ID noto‘g‘ri.", show_alert=True)
            return
        await show_chapters(query, manga_id, user_id)
        return

    if data.startswith("chapter:"):
        await query.answer()
        try:
            chapter_id = int(data.split(":", 1)[1])
        except ValueError:
            await query.answer("Bob ID noto‘g‘ri.", show_alert=True)
            return
        await show_chapter(query, chapter_id, user_id)
        return

    if data.startswith("read:"):
        parts = data.split(":")
        if len(parts) != 3:
            await query.answer("Sahifa ma’lumoti noto‘g‘ri.", show_alert=True)
            return
        try:
            chapter_id = int(parts[1])
            page_number = int(parts[2])
        except ValueError:
            await query.answer("Sahifa raqami noto‘g‘ri.", show_alert=True)
            return

        chapter = get_chapter(chapter_id)
        if not chapter:
            await query.answer("Bob topilmadi.", show_alert=True)
            return
        if not chapter["is_published"] and not is_admin(user_id):
            await query.answer("Bu bob hali nashr qilinmagan.", show_alert=True)
            return

        pages = get_chapter_pages(chapter_id)
        await query.answer()
        await send_manga_page(query, chapter, pages, page_number)

        manga_id = row_value(chapter, "manga_id")
        if manga_id:
            save_reading_progress(user_id, manga_id, chapter_id, page_number)
        return

    if data == "admin":
        await show_admin_panel(update, context)
        return
    if data == "admin_stats":
        await show_admin_stats(update, context)
        return
    if data == "admin_users":
        await show_admin_users(update, context)
        return
    if data == "admin_mangas":
        await show_admin_mangas(update, context)
        return

    if data == "admin_add_manga":
        if not is_admin(user_id):
            await query.answer("Ruxsat yo‘q.", show_alert=True)
            return
        await query.answer()
        await safe_edit_message(
            query,
            "➕ Manga qo‘shish uchun /addmanga buyrug‘ini yuboring.",
            reply_markup=admin_keyboard(),
        )
        return

    if data.startswith("admin_add_chapter:"):
        if not is_admin(user_id):
            await query.answer("Ruxsat yo‘q.", show_alert=True)
            return
        manga_id = data.split(":", 1)[1]
        await query.answer()
        await safe_edit_message(
            query,
            "📖 Bob qo‘shish uchun buyruq namunasi:\\n"
            f"<code>/addchapter {manga_id} 1 Birinchi bob</code>",
            reply_markup=admin_keyboard(),
        )
        return

    if data.startswith("admin_delete_manga:"):
        if not is_admin(user_id):
            await query.answer("Ruxsat yo‘q.", show_alert=True)
            return
        await query.answer(
            "Manga o‘chirish hozircha faollashtirilmagan.",
            show_alert=True,
        )
        return

    if data == "help":
        await query.answer()
        await safe_edit_message(
            query,
            "ℹ️ <b>YORDAM</b>\\n\\n"
            "• Rasm yuboring — manga tarjima qilinadi.\\n"
            "• PDF yuboring — sahifalar tarjima qilinadi.\\n"
            "• Kutubxonadan manga o‘qishingiz mumkin.\\n"
            "• Sozlamalardan tarjima tilini tanlashingiz mumkin.",
            reply_markup=back_keyboard(),
        )
        return

    await query.answer(
        "Bu tugma hozircha ishlamaydi.",
        show_alert=True,
    )


# MANGA LIBRARY - DATABASE FUNCTIONS
# ============================================================

def create_manga(
    title,
    description="",
    cover_file_id="",
    created_by=0,
):

    with db_connection() as db:

        cursor = db.execute(
            """
            INSERT INTO mangas (
                title,
                description,
                cover_file_id,
                created_by,
                created_at,
                is_published
            )
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (
                title.strip(),
                description.strip(),
                cover_file_id,
                created_by,
                now_string(),
            ),
        )

        return cursor.lastrowid


def get_manga(manga_id):

    with db_connection() as db:

        return db.execute(
            """
            SELECT *
            FROM mangas
            WHERE id = ?
            """,
            (manga_id,),
        ).fetchone()


def get_mangas(
    published_only=True,
    limit=10,
    offset=0,
):

    with db_connection() as db:

        if published_only:

            return db.execute(
                """
                SELECT *
                FROM mangas
                WHERE is_published = 1
                ORDER BY id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()

        return db.execute(
            """
            SELECT *
            FROM mangas
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()


def delete_manga(manga_id):

    with db_connection() as db:

        db.execute(
            "DELETE FROM mangas WHERE id = ?",
            (manga_id,),
        )


def update_manga_cover(
    manga_id,
    file_id,
):

    with db_connection() as db:

        db.execute(
            """
            UPDATE mangas
            SET cover_file_id = ?
            WHERE id = ?
            """,
            (file_id, manga_id),
        )


# ============================================================
# CHAPTER DATABASE FUNCTIONS
# ============================================================

def create_chapter(
    manga_id,
    title,
    chapter_number,
):

    with db_connection() as db:

        cursor = db.execute(
            """
            INSERT INTO chapters (
                manga_id,
                title,
                chapter_number,
                created_at,
                is_published
            )
            VALUES (?, ?, ?, ?, 0)
            """,
            (
                manga_id,
                title.strip(),
                float(chapter_number),
                now_string(),
            ),
        )

        return cursor.lastrowid


def get_chapters(
    manga_id,
    published_only=False,
):

    with db_connection() as db:

        if published_only:

            return db.execute(
                """
                SELECT *
                FROM chapters
                WHERE manga_id = ?
                  AND is_published = 1
                ORDER BY chapter_number ASC, id ASC
                """,
                (manga_id,),
            ).fetchall()

        return db.execute(
            """
            SELECT *
            FROM chapters
            WHERE manga_id = ?
            ORDER BY chapter_number ASC, id ASC
            """,
            (manga_id,),
        ).fetchall()


def get_chapter(chapter_id):

    with db_connection() as db:

        return db.execute(
            """
            SELECT *
            FROM chapters
            WHERE id = ?
            """,
            (chapter_id,),
        ).fetchone()


def publish_chapter(chapter_id):

    with db_connection() as db:

        count = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM pages
            WHERE chapter_id = ?
            """,
            (chapter_id,),
        ).fetchone()["total"]

        if count == 0:
            return False

        db.execute(
            """
            UPDATE chapters
            SET is_published = 1
            WHERE id = ?
            """,
            (chapter_id,),
        )

    return True


# ============================================================
# PAGE DATABASE FUNCTIONS
# ============================================================

def add_chapter_page(
    chapter_id,
    page_number,
    telegram_file_id,
):

    with db_connection() as db:

        db.execute(
            """
            INSERT INTO pages (
                chapter_id,
                page_number,
                telegram_file_id,
                created_at
            )
            VALUES (?, ?, ?, ?)

            ON CONFLICT(chapter_id, page_number)
            DO UPDATE SET
                telegram_file_id = excluded.telegram_file_id,
                created_at = excluded.created_at
            """,
            (
                chapter_id,
                page_number,
                telegram_file_id,
                now_string(),
            ),
        )


def get_chapter_pages(chapter_id):

    with db_connection() as db:

        return db.execute(
            """
            SELECT *
            FROM pages
            WHERE chapter_id = ?
            ORDER BY page_number ASC
            """,
            (chapter_id,),
        ).fetchall()


def get_page_count(chapter_id):

    with db_connection() as db:

        row = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM pages
            WHERE chapter_id = ?
            """,
            (chapter_id,),
        ).fetchone()

    return row["total"]


# ============================================================
# LIBRARY KEYBOARDS
# ============================================================

def library_keyboard(
    mangas,
    page=0,
    admin=False,
):

    keyboard = []

    for manga in mangas:

        keyboard.append([
            InlineKeyboardButton(
                manga["title"][:60],
                callback_data=f"manga:{manga['id']}",
            )
        ])

    navigation = []

    if page > 0:

        navigation.append(
            InlineKeyboardButton(
                "⬅️ Oldingi",
                callback_data=f"library_page:{page - 1}",
            )
        )

    if len(mangas) == 10:

        navigation.append(
            InlineKeyboardButton(
                "Keyingi ➡️",
                callback_data=f"library_page:{page + 1}",
            )
        )

    if navigation:
        keyboard.append(navigation)

    if admin:

        keyboard.append([
            InlineKeyboardButton(
                "➕ Manga qo‘shish",
                callback_data="admin_add_manga",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "🏠 Bosh menyu",
            callback_data="home",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


def manga_detail_keyboard(
    manga_id,
    admin=False,
):

    keyboard = [
        [
            InlineKeyboardButton(
                "📖 Boblar",
                callback_data=f"chapters:{manga_id}",
            )
        ]
    ]

    if admin:

        keyboard.extend([
            [
                InlineKeyboardButton(
                    "➕ Bob qo‘shish",
                    callback_data=f"admin_add_chapter:{manga_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    "🗑 Manga o‘chirish",
                    callback_data=f"admin_delete_manga:{manga_id}",
                )
            ],
        ])

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Kutubxona",
            callback_data="library",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


def chapter_list_keyboard(
    manga_id,
    chapters,
):

    keyboard = []

    for chapter in chapters:

        keyboard.append([
            InlineKeyboardButton(
                chapter["title"][:50],
                callback_data=f"chapter:{chapter['id']}",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "⬅️ Manga",
            callback_data=f"manga:{manga_id}",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


def chapter_reader_keyboard(
    chapter_id,
    page_number,
    total_pages,
):

    keyboard = []

    navigation = []

    if page_number > 1:

        navigation.append(
            InlineKeyboardButton(
                "⬅️",
                callback_data=(
                    f"read:{chapter_id}:{page_number - 1}"
                ),
            )
        )

    navigation.append(
        InlineKeyboardButton(
            f"{page_number}/{total_pages}",
            callback_data="noop",
        )
    )

    if page_number < total_pages:

        navigation.append(
            InlineKeyboardButton(
                "➡️",
                callback_data=(
                    f"read:{chapter_id}:{page_number + 1}"
                ),
            )
        )

    keyboard.append(navigation)

    keyboard.append([
        InlineKeyboardButton(
            "📚 Boblar",
            callback_data=f"chapter:{chapter_id}",
        )
    ])

    return InlineKeyboardMarkup(keyboard)


# ============================================================
# LIBRARY DISPLAY
# ============================================================

async def show_library(
    query,
    page=0,
):

    offset = page * 10

    mangas = get_mangas(
        published_only=True,
        limit=10,
        offset=offset,
    )

    if not mangas:

        await query.edit_message_text(
            "📚 <b>KUTUBXONA</b>\n\n"
            "Hozircha nashr qilingan manga yo‘q.",
            parse_mode=ParseMode.HTML,
            reply_markup=back_keyboard(),
        )

        return

    await query.edit_message_text(
        "📚 <b>MANGA KUTUBXONASI</b>\n\n"
        "O‘qimoqchi bo‘lgan mangangizni tanlang:",
        parse_mode=ParseMode.HTML,
        reply_markup=library_keyboard(
            mangas,
            page,
        ),
    )


async def show_manga_detail(
    query,
    manga_id,
    user_id,
):

    manga = get_manga(manga_id)

    if not manga:

        await query.answer(
            "Manga topilmadi.",
            show_alert=True,
        )

        return

    if (
        not manga["is_published"]
        and not is_admin(user_id)
    ):

        await query.answer(
            "Bu manga hali nashr qilinmagan.",
            show_alert=True,
        )

        return

    text = (
        f"📖 <b>{escape_html(manga['title'])}</b>\n\n"
        f"{escape_html(manga['description'])}\n\n"
        f"🆔 ID: {manga['id']}"
    )

    keyboard = manga_detail_keyboard(
        manga_id,
        admin=is_admin(user_id),
    )

    cover = manga["cover_file_id"]

    if cover:

        try:

            await query.message.reply_photo(
                photo=cover,
                caption=text,
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )

            await query.delete_message()

            return

        except Exception:

            log.exception(
                "Manga cover sending failed."
            )

    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


# ============================================================
# CHAPTER DISPLAY
# ============================================================

async def show_chapters(
    query,
    manga_id,
    user_id,
):

    manga = get_manga(manga_id)

    if not manga:

        await query.answer(
            "Manga topilmadi.",
            show_alert=True,
        )

        return

    chapters = get_chapters(
        manga_id,
        published_only=not is_admin(user_id),
    )

    if not chapters:

        await query.edit_message_text(
            "📖 <b>BOBLAR</b>\n\n"
            "Bu manga uchun hozircha bob mavjud emas.",
            parse_mode=ParseMode.HTML,
            reply_markup=manga_detail_keyboard(
                manga_id,
                admin=is_admin(user_id),
            ),
        )

        return

    await query.edit_message_text(
        f"📖 <b>{escape_html(manga['title'])}</b>\n\n"
        "O‘qish uchun bobni tanlang:",
        parse_mode=ParseMode.HTML,
        reply_markup=chapter_list_keyboard(
            manga_id,
            chapters,
        ),
    )


async def show_chapter(
    query,
    chapter_id,
    user_id,
):

    chapter = get_chapter(chapter_id)

    if not chapter:

        await query.answer(
            "Bob topilmadi.",
            show_alert=True,
        )

        return

    if (
        not chapter["is_published"]
        and not is_admin(user_id)
    ):

        await query.answer(
            "Bu bob hali nashr qilinmagan.",
            show_alert=True,
        )

        return

    pages = get_chapter_pages(
        chapter_id
    )

    if not pages:

        await query.edit_message_text(
            "Bu bobda hali sahifalar yo‘q.",
            reply_markup=back_keyboard(),
        )

        return

    await send_manga_page(
        query,
        chapter,
        pages,
        1,
    )
    manga_id = row_value(chapter, "manga_id")
    if manga_id:
        save_reading_progress(
            query.from_user.id,
            manga_id,
            chapter_id,
            1,
        )


async def send_manga_page(
    query,
    chapter,
    pages,
    page_number,
):

    total_pages = len(pages)

    if (
        page_number < 1
        or page_number > total_pages
    ):

        await query.answer(
            "Sahifa topilmadi.",
            show_alert=True,
        )

        return

    page = pages[page_number - 1]

    file_id = page["telegram_file_id"]

    keyboard = chapter_reader_keyboard(
        chapter["id"],
        page_number,
        total_pages,
    )

    caption = (
        f"📖 <b>{escape_html(chapter['title'])}</b>\n"
        f"📄 Sahifa: {page_number}/{total_pages}"
    )

    try:

        await query.message.reply_photo(
            photo=file_id,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )

        await query.delete_message()

    except Exception:

        log.exception(
            "Chapter page sending failed."
        )

        await query.answer(
            "Sahifani yuborishda xatolik.",
            show_alert=True,
        )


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

        db.execute(
            """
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
            """,
            (
                user_id,
                manga_id,
                chapter_id,
                page_number,
                now_string(),
            ),
        )


# ============================================================
# ADMIN — ADD MANGA CONVERSATION
# ============================================================

ADD_MANGA_TITLE = 100
ADD_MANGA_DESCRIPTION = 101
ADD_MANGA_COVER = 102


async def admin_add_manga_start(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):

        await update.effective_message.reply_text(
            "⛔ Bu buyruq faqat administrator uchun."
        )

        return ConversationHandler.END

    context.user_data["new_manga"] = {}

    await update.effective_message.reply_text(
        "➕ <b>YANGI MANGA</b>\n\n"
        "Manga nomini yuboring:",
        parse_mode=ParseMode.HTML,
    )

    return ADD_MANGA_TITLE


async def admin_manga_title(
    update,
    context,
):

    title = update.effective_message.text.strip()

    if len(title) < 2 or len(title) > 150:

        await update.effective_message.reply_text(
            "Nom 2–150 belgi oralig‘ida bo‘lishi kerak."
        )

        return ADD_MANGA_TITLE

    context.user_data["new_manga"]["title"] = title

    await update.effective_message.reply_text(
        "📝 Manga tavsifini yuboring.\n\n"
        "Tavsif bo‘lmasa, /skip yuboring."
    )

    return ADD_MANGA_DESCRIPTION


async def admin_manga_description(
    update,
    context,
):

    description = update.effective_message.text.strip()

    if description == "/skip":
        description = ""

    if len(description) > 3000:

        await update.effective_message.reply_text(
            "Tavsif juda uzun. 3000 belgidan oshirmang."
        )

        return ADD_MANGA_DESCRIPTION

    context.user_data["new_manga"][
        "description"
    ] = description

    await update.effective_message.reply_text(
        "🖼 Manga muqovasini yuboring.\n\n"
        "Muqova bo‘lmasa, /skip yuboring."
    )

    return ADD_MANGA_COVER


async def admin_manga_cover(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return ConversationHandler.END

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
            "Muqova rasmini yuboring yoki /skip yozing."
        )

        return ADD_MANGA_COVER

    data = context.user_data.get(
        "new_manga",
        {},
    )

    try:

        manga_id = create_manga(
            title=data["title"],
            description=data.get(
                "description",
                "",
            ),
            cover_file_id=cover_file_id,
            created_by=user.id,
        )

        context.user_data.pop(
            "new_manga",
            None,
        )

        await message.reply_text(
            "✅ <b>MANGA YARATILDI!</b>\n\n"
            f"🆔 ID: {manga_id}\n"
            f"📖 Nom: {escape_html(data['title'])}\n\n"
            "Endi /addchapter buyrug‘i orqali bob qo‘shishingiz mumkin.",
            parse_mode=ParseMode.HTML,
        )

    except Exception:

        log.exception(
            "Creating manga failed."
        )

        await message.reply_text(
            "❌ Manga yaratishda xatolik yuz berdi."
        )

        return ConversationHandler.END

    return ConversationHandler.END


async def admin_cancel(
    update,
    context,
):

    context.user_data.pop(
        "new_manga",
        None,
    )

    await update.effective_message.reply_text(
        "❌ Amal bekor qilindi."
    )

    return ConversationHandler.END


# ============================================================
# ADMIN — ADD CHAPTER
# ============================================================

async def admin_add_chapter_command(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    if len(context.args) < 3:

        await update.effective_message.reply_text(
            "Foydalanish:\n"
            "/addchapter MANGA_ID BOB_RAQAMI BOB_NOMI\n\n"
            "Misol:\n"
            "/addchapter 1 1 Birinchi bob"
        )

        return

    try:

        manga_id = int(context.args[0])

        chapter_number = float(
            context.args[1]
        )

        title = " ".join(
            context.args[2:]
        )

        manga = get_manga(manga_id)

        if not manga:

            await update.effective_message.reply_text(
                "Bunday manga topilmadi."
            )

            return

        chapter_id = create_chapter(
            manga_id,
            title,
            chapter_number,
        )

        await update.effective_message.reply_text(
            "✅ Bob yaratildi.\n\n"
            f"Manga ID: {manga_id}\n"
            f"Bob ID: {chapter_id}\n"
            f"Bob: {escape_html(title)}\n\n"
            "Sahifa yuklash uchun:\n"
            f"/uploadpages {chapter_id}",
            parse_mode=ParseMode.HTML,
        )

    except (ValueError, TypeError):

        await update.effective_message.reply_text(
            "ID va bob raqamini to‘g‘ri kiriting."
        )

    except Exception:

        log.exception(
            "Creating chapter failed."
        )

        await update.effective_message.reply_text(
            "Bob yaratishda xatolik yuz berdi."
        )


# ============================================================
# ADMIN — UPLOAD CHAPTER PAGES
# ============================================================

async def admin_upload_pages_command(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    if not context.args:

        await update.effective_message.reply_text(
            "Foydalanish:\n"
            "/uploadpages BOB_ID"
        )

        return

    try:

        chapter_id = int(
            context.args[0]
        )

    except ValueError:

        await update.effective_message.reply_text(
            "Bob ID raqam bo‘lishi kerak."
        )

        return

    chapter = get_chapter(
        chapter_id
    )

    if not chapter:

        await update.effective_message.reply_text(
            "Bob topilmadi."
        )

        return

    context.user_data[
        "admin_uploading_page"
    ] = True

    context.user_data[
        "upload_chapter_id"
    ] = chapter_id

    context.user_data[
        "upload_page_number"
    ] = get_page_count(chapter_id) + 1

    await update.effective_message.reply_text(
        "📤 <b>SAHIFA YUKLASH</b>\n\n"
        f"Bob: {escape_html(chapter['title'])}\n"
        f"Keyingi sahifa: {context.user_data['upload_page_number']}\n\n"
        "Endi rasmlarni ketma-ket yuboring.\n"
        "Har bir rasm alohida sahifa bo‘ladi.\n\n"
        "Tugatish uchun /donepages yuboring.",
        parse_mode=ParseMode.HTML,
    )


async def admin_receive_page(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    if not context.user_data.get(
        "admin_uploading_page"
    ):
        return

    message = update.effective_message

    if not message:
        return

    if not message.photo:

        await message.reply_text(
            "Sahifa sifatida rasm yuboring."
        )

        return

    chapter_id = context.user_data.get(
        "upload_chapter_id"
    )

    page_number = context.user_data.get(
        "upload_page_number"
    )

    if not chapter_id or not page_number:

        context.user_data.pop(
            "admin_uploading_page",
            None,
        )

        await message.reply_text(
            "Yuklash sessiyasi topilmadi. Qaytadan boshlang."
        )

        return

    try:

        file_id = message.photo[-1].file_id

        add_chapter_page(
            chapter_id,
            page_number,
            file_id,
        )

        context.user_data[
            "upload_page_number"
        ] = page_number + 1

        await message.reply_text(
            f"✅ {page_number}-sahifa saqlandi."
        )

    except Exception:

        log.exception(
            "Saving manga page failed."
        )

        await message.reply_text(
            "❌ Sahifani saqlashda xatolik."
        )


async def admin_done_pages(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    context.user_data.pop(
        "admin_uploading_page",
        None,
    )

    chapter_id = context.user_data.pop(
        "upload_chapter_id",
        None,
    )

    context.user_data.pop(
        "upload_page_number",
        None,
    )

    if not chapter_id:

        await update.effective_message.reply_text(
            "Faol yuklash sessiyasi topilmadi."
        )

        return

    total = get_page_count(
        chapter_id
    )

    await update.effective_message.reply_text(
        "📚 <b>YUKLASH YAKUNLANDI</b>\n\n"
        f"Bob ID: {chapter_id}\n"
        f"Jami sahifalar: {total}\n\n"
        "Nashr qilish uchun:\n"
        f"/publishchapter {chapter_id}",
        parse_mode=ParseMode.HTML,
    )


# ============================================================
# ADMIN — PUBLISH CHAPTER AND MANGA
# ============================================================

async def admin_publish_chapter(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    if not context.args:

        await update.effective_message.reply_text(
            "Foydalanish: /publishchapter BOB_ID"
        )

        return

    try:

        chapter_id = int(
            context.args[0]
        )

        success = publish_chapter(
            chapter_id
        )

        if success:

            await update.effective_message.reply_text(
                "✅ Bob nashr qilindi."
            )

        else:

            await update.effective_message.reply_text(
                "Bobda sahifalar yo‘q. Avval sahifalarni yuklang."
            )

    except ValueError:

        await update.effective_message.reply_text(
            "Bob ID noto‘g‘ri."
        )


async def admin_publish_manga(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    if not context.args:

        await update.effective_message.reply_text(
            "Foydalanish: /publishmanga MANGA_ID"
        )

        return

    try:

        manga_id = int(
            context.args[0]
        )

        manga = get_manga(
            manga_id
        )

        if not manga:

            await update.effective_message.reply_text(
                "Manga topilmadi."
            )

            return

        chapters = get_chapters(
            manga_id,
            published_only=True,
        )

        if not chapters:

            await update.effective_message.reply_text(
                "Avval kamida bitta bob yarating va nashr qiling."
            )

            return

        with db_connection() as db:

            db.execute(
                """
                UPDATE mangas
                SET is_published = 1
                WHERE id = ?
                """,
                (manga_id,),
            )

        await update.effective_message.reply_text(
            "✅ Manga kutubxonada nashr qilindi."
        )

    except ValueError:

        await update.effective_message.reply_text(
            "Manga ID noto‘g‘ri."
        )


# ============================================================
# ADMIN — MANGA LIST
# ============================================================

async def admin_manga_list(
    update,
    context,
):

    user = update.effective_user

    if not user or not is_admin(user.id):
        return

    mangas = get_mangas(
        published_only=False,
        limit=50,
    )

    if not mangas:

        await update.effective_message.reply_text(
            "Hozircha manga mavjud emas."
        )

        return

    lines = [
        "🛠 <b>MANGA RO‘YXATI</b>\n"
    ]

    for manga in mangas:

        status = (
            "🟢 Nashr qilingan"
            if manga["is_published"]
            else "🟡 Qoralama"
        )

        lines.append(
            f"ID: {manga['id']}\n"
            f"📖 {escape_html(manga['title'])}\n"
            f"{status}\n"
        )

    await update.effective_message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
    )


# ============================================================
# END OF PART 4
# ============================================================
  # ============================================================
# PDF SETTINGS
# ============================================================

PDF_OUTPUT_DPI = max(
    72,
    min(PDF_DPI, 200),
)

PDF_RENDER_ZOOM = PDF_OUTPUT_DPI / 72

PDF_PAGE_DELAY = 0.5


# ============================================================
# PDF VALIDATION
# ============================================================

def validate_pdf(pdf_data):

    if not pdf_data:
        raise ValueError("PDF fayl bo‘sh.")

    if len(pdf_data) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"PDF hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
        )

    if not pdf_data.startswith(b"%PDF"):
        raise ValueError(
            "Yuborilgan fayl haqiqiy PDF emas."
        )

    try:

        document = fitz.open(
            stream=pdf_data,
            filetype="pdf",
        )

    except Exception as error:

        raise ValueError(
            "PDF faylni ochib bo‘lmadi."
        ) from error

    if document.is_encrypted:

        document.close()

        raise ValueError(
            "Parol bilan himoyalangan PDF qo‘llab-quvvatlanmaydi."
        )

    page_count = document.page_count

    if page_count < 1:

        document.close()

        raise ValueError(
            "PDF ichida sahifalar topilmadi."
        )

    if page_count > PDF_MAX_PAGES:

        document.close()

        raise ValueError(
            f"PDF ko‘pi bilan {PDF_MAX_PAGES} sahifali bo‘lishi kerak."
        )

    return document


# ============================================================
# PDF PAGE TO IMAGE
# ============================================================

def pdf_page_to_image(
    page,
    zoom=PDF_RENDER_ZOOM,
):

    matrix = fitz.Matrix(
        zoom,
        zoom,
    )

    pixmap = page.get_pixmap(
        matrix=matrix,
        colorspace=fitz.csRGB,
        alpha=False,
    )

    image_data = pixmap.tobytes(
        "png"
    )

    image = Image.open(
        io.BytesIO(image_data)
    ).convert("RGB")

    image.thumbnail(
        (MAX_IMAGE_SIDE, MAX_IMAGE_SIDE),
        Image.Resampling.LANCZOS,
    )

    return image


# ============================================================
# TRANSLATED IMAGE TO PDF PAGE
# ============================================================

def insert_image_into_pdf(
    output_document,
    image_data,
    original_width,
    original_height,
):

    page = output_document.new_page(
        width=original_width,
        height=original_height,
    )

    page.insert_image(
        page.rect,
        stream=image_data,
        keep_proportion=False,
    )

    return page


# ============================================================
# PDF TRANSLATION ENGINE
# ============================================================

async def translate_pdf_bytes(
    pdf_data,
    progress_callback=None,
):

    source_document = validate_pdf(
        pdf_data
    )

    output_document = fitz.open()

    translated_count = 0
    skipped_count = 0
    total_pages = source_document.page_count

    try:

        for index in range(total_pages):

            page_number = index + 1

            original_page = source_document.load_page(
                index
            )

            original_width = original_page.rect.width
            original_height = original_page.rect.height

            if progress_callback:

                await progress_callback(
                    page_number,
                    total_pages,
                    "Sahifa tayyorlanmoqda",
                )

            page_image = pdf_page_to_image(
                original_page
            )

            page_image_data = image_to_bytes(
                page_image,
                "PNG",
            )

            try:

                result = await translate_image_bytes(
                    page_image_data
                )

                translated_image = result["image"]

                insert_image_into_pdf(
                    output_document,
                    translated_image,
                    original_width,
                    original_height,
                )

                translated_count += 1

            except ValueError as error:

                # Matn topilmagan sahifani ham
                # asl ko‘rinishida PDF ga qo‘shamiz.
                if "matn topilmadi" in str(error).lower():

                    insert_image_into_pdf(
                        output_document,
                        page_image_data,
                        original_width,
                        original_height,
                    )

                    skipped_count += 1

                else:

                    raise

            if progress_callback:

                await progress_callback(
                    page_number,
                    total_pages,
                    "Sahifa tarjima qilindi",
                )

            await asyncio.sleep(
                PDF_PAGE_DELAY
            )

        result_data = output_document.tobytes(
            garbage=4,
            deflate=True,
        )

        if not result_data:

            raise RuntimeError(
                "Natijaviy PDF yaratilmadi."
            )

        return {
            "pdf": result_data,
            "total_pages": total_pages,
            "translated_pages": translated_count,
            "skipped_pages": skipped_count,
        }

    finally:

        source_document.close()
        output_document.close()


# ============================================================
# TELEGRAM PDF DOWNLOAD
# ============================================================

async def download_telegram_pdf(
    update,
    context,
):

    message = update.effective_message

    if not message or not message.document:

        raise ValueError(
            "PDF hujjati topilmadi."
        )

    document = message.document

    mime_type = (
        document.mime_type or ""
    ).lower()

    file_name = (
        document.file_name or ""
    ).lower()

    if (
        mime_type != "application/pdf"
        and not file_name.endswith(".pdf")
    ):

        raise ValueError(
            "Iltimos, PDF formatidagi fayl yuboring."
        )

    if document.file_size:

        if document.file_size > MAX_UPLOAD_BYTES:

            raise ValueError(
                f"PDF hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
            )

    telegram_file = await context.bot.get_file(
        document.file_id
    )

    pdf_data = await telegram_file.download_as_bytearray()

    pdf_data = bytes(pdf_data)

    if len(pdf_data) > MAX_UPLOAD_BYTES:

        raise ValueError(
            f"PDF hajmi {MAX_UPLOAD_MB} MB dan oshmasligi kerak."
        )

    return pdf_data


# ============================================================
# PDF PROGRESS CALLBACK
# ============================================================

def create_pdf_progress_callback(status_message):

    last_update = {
        "time": 0,
        "page": 0,
    }

    async def callback(
        page_number,
        total_pages,
        status,
    ):

        current_time = time.monotonic()

        # Telegramga ortiqcha status xabarlari yubormaslik.
        if (
            current_time - last_update["time"] < 2
            and page_number != total_pages
        ):

            return

        last_update["time"] = current_time
        last_update["page"] = page_number

        percentage = int(
            page_number / total_pages * 100
        )

        text = (
            "📄 <b>PDF TARJIMA JARAYONI</b>\n\n"
            f"📖 Sahifa: {page_number}/{total_pages}\n"
            f"📊 Jarayon: {percentage}%\n\n"
            f"⏳ {escape_html(status)}..."
        )

        await safe_edit_message(
            status_message,
            text,
        )

    return callback


# ============================================================
# PDF TRANSLATION HANDLER
# ============================================================

async def pdf_translation_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    message = update.effective_message
    user = update.effective_user

    if not message or not user:
        return

    ensure_user(user)

    if context.user_data.get(
        "admin_uploading_page"
    ):

        return

    status_message = await message.reply_text(
        "📄 <b>PDF qabul qilindi.</b>\n\n"
        "Fayl tekshirilmoqda...",
        parse_mode=ParseMode.HTML,
    )

    try:

        await context.bot.send_chat_action(
            chat_id=user.id,
            action=ChatAction.TYPING,
        )

        pdf_data = await download_telegram_pdf(
            update,
            context,
        )

        # PDF sahifalari sonini oldindan tekshirish.
        document = validate_pdf(
            pdf_data
        )

        total_pages = document.page_count

        document.close()

        await safe_edit_message(
            status_message,
            "🔍 <b>PDF tahlil qilinmoqda...</b>\n\n"
            f"Jami sahifalar: {total_pages}",
        )

        progress_callback = create_pdf_progress_callback(
            status_message
        )

        result = await translate_pdf_bytes(
            pdf_data,
            progress_callback=progress_callback,
        )

        output_data = result["pdf"]

        await safe_edit_message(
            status_message,
            "📦 <b>Yakuniy PDF tayyorlanmoqda...</b>",
        )

        output_file = io.BytesIO(
            output_data
        )

        output_file.name = (
            "mangauz_translated.pdf"
        )

        caption = (
            "🇺🇿 <b>PDF TARJIMASI TAYYOR!</b>\n\n"
            f"📄 Jami sahifalar: {result['total_pages']}\n"
            f"✅ Tarjima qilingan: {result['translated_pages']}\n"
            f"⏭ Matn topilmagan: {result['skipped_pages']}\n\n"
            "🤖 MANGA UZ AI V4"
        )

        await message.reply_document(
            document=output_file,
            filename="mangauz_translated.pdf",
            caption=caption,
            parse_mode=ParseMode.HTML,
        )

        add_history(
            user.id,
            "PDF translation",
            get_user_language(user.id),
        )

        await safe_edit_message(
            status_message,
            "✅ <b>PDF tarjimasi yakunlandi!</b>",
        )

    except ValueError as error:

        await safe_edit_message(
            status_message,
            "⚠️ <b>PDF xatosi:</b>\n\n"
            + escape_html(error),
        )

    except Exception:

        log.exception(
            "PDF translation failed for user %s",
            user.id,
        )

        await safe_edit_message(
            status_message,
            "❌ <b>PDF tarjimasida xatolik yuz berdi.</b>\n\n"
            "Keyinroq qayta urinib ko‘ring.",
        )


# ============================================================
# END OF PART 5
# ============================================================
  # ============================================================
# V4 — ADMIN PANEL
# ============================================================

def admin_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "👥 Foydalanuvchilar",
                callback_data="admin_users"
            )
        ],
        [
            InlineKeyboardButton(
                "📚 Manga ro‘yxati",
                callback_data="admin_mangas"
            )
        ],
        [
            InlineKeyboardButton(
                "➕ Manga qo‘shish",
                callback_data="admin_add_manga"
            )
        ],
        [
            InlineKeyboardButton(
                "📊 Statistika",
                callback_data="admin_stats"
            )
        ],
        [
            InlineKeyboardButton(
                "⬅️ Bosh menyu",
                callback_data="home"
            )
        ]
    ])


async def show_admin_panel(update, context):
    query = update.callback_query

    if not is_admin(query.from_user.id):
        await query.answer(
            "Sizda admin huquqi yo‘q.",
            show_alert=True
        )
        return

    await query.answer()

    await safe_edit_message(
        query,
        "🛠 <b>ADMIN PANEL</b>\n\n"
        "Kerakli bo‘limni tanlang:",
        reply_markup=admin_keyboard()
    )


async def show_admin_stats(update, context):
    query = update.callback_query

    if not is_admin(query.from_user.id):
        await query.answer(
            "Ruxsat yo‘q.",
            show_alert=True
        )
        return

    await query.answer()

    with db_connection() as conn:
        users = conn.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        mangas = conn.execute(
            "SELECT COUNT(*) FROM mangas"
        ).fetchone()[0]

        chapters = conn.execute(
            "SELECT COUNT(*) FROM chapters"
        ).fetchone()[0]

        pages = conn.execute(
            "SELECT COUNT(*) FROM pages"
        ).fetchone()[0]

        published = conn.execute(
            "SELECT COUNT(*) FROM chapters WHERE is_published=1"
        ).fetchone()[0]

    text = (
        "📊 <b>BOT STATISTIKASI</b>\n\n"
        f"👥 Foydalanuvchilar: <b>{users}</b>\n"
        f"📚 Manga: <b>{mangas}</b>\n"
        f"📖 Jami boblar: <b>{chapters}</b>\n"
        f"✅ Nashr qilingan boblar: <b>{published}</b>\n"
        f"🖼 Sahifalar: <b>{pages}</b>"
    )

    await safe_edit_message(
        query,
        text,
        reply_markup=admin_keyboard()
    )


async def show_admin_users(update, context):
    query = update.callback_query

    if not is_admin(query.from_user.id):
        await query.answer(
            "Ruxsat yo‘q.",
            show_alert=True
        )
        return

    await query.answer()

    with db_connection() as conn:
        rows = conn.execute(
            """
            SELECT user_id, username, first_name, joined_at
            FROM users
            ORDER BY user_id DESC
            LIMIT 15
            """
        ).fetchall()

    if not rows:
        text = "Hozircha foydalanuvchilar mavjud emas."
    else:
        lines = ["👥 <b>OXIRGI FOYDALANUVCHILAR</b>\n"]

        for row in rows:
            name = (
                row_value(row, "first_name", "")
                or row_value(row, "username", "")
                or "Noma'lum"
            )

            user_id = row_value(row, "user_id", "?")

            lines.append(
                f"• {escape_html(str(name))} — "
                f"<code>{user_id}</code>"
            )

        text = "\n".join(lines)

    await safe_edit_message(
        query,
        text,
        reply_markup=admin_keyboard()
    )


async def show_admin_mangas(update, context):
    query = update.callback_query

    if not is_admin(query.from_user.id):
        await query.answer(
            "Ruxsat yo‘q.",
            show_alert=True
        )
        return

    await query.answer()

    mangas = get_mangas(published_only=False, limit=30)

    if not mangas:
        text = "📚 Kutubxonada hali manga yo‘q."
    else:
        lines = ["📚 <b>MANGA RO‘YXATI</b>\n"]

        for manga in mangas:
            manga_id = row_value(manga, "id", "?")
            title = row_value(manga, "title", "Nomsiz")

            lines.append(
                f"• <b>{escape_html(str(title))}</b> "
                f"(ID: <code>{manga_id}</code>)"
            )

        text = "\n".join(lines)

    await safe_edit_message(
        query,
        text,
        reply_markup=admin_keyboard()
    )

   # ============================================================
# MANGA UZ AI V4 — APPLICATION HANDLERS
# ============================================================

async def global_error_handler(update, context):
    log.error(
        "Kutilmagan xatolik:",
        exc_info=context.error
    )

    if update and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "❌ Xatolik yuz berdi. Birozdan so‘ng qayta urinib ko‘ring."
            )
        except Exception:
            pass


def build_application():

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN topilmadi!")

    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY topilmadi!")

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    # --------------------------------------------------------
    # ODDIY BUYRUQLAR
    # --------------------------------------------------------

    application.add_handler(
        CommandHandler("start", start_command)
    )

    application.add_handler(
        CommandHandler("help", help_command)
    )

    application.add_handler(
        CommandHandler("translate", translate_command)
    )

    # --------------------------------------------------------
    # MANGA QO‘SHISH CONVERSATION
    # --------------------------------------------------------

    add_manga_conversation = ConversationHandler(

        entry_points=[
            CommandHandler(
                "addmanga",
                admin_add_manga_start
            )
        ],

        states={
            ADD_MANGA_TITLE: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_manga_title
                )
            ],

            ADD_MANGA_DESCRIPTION: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    admin_manga_description
                ),
                CommandHandler("skip", admin_manga_description),
            ],

            ADD_MANGA_COVER: [
                MessageHandler(
                    filters.PHOTO,
                    admin_manga_cover
                ),
                CommandHandler("skip", admin_manga_cover),
            ],
        },

        fallbacks=[
            CommandHandler(
                "cancel",
                admin_cancel
            )
        ],

        allow_reentry=True
    )

    application.add_handler(
        add_manga_conversation
    )

    # --------------------------------------------------------
    # ADMIN BUYRUQLARI
    # --------------------------------------------------------

    application.add_handler(
        CommandHandler(
            "addchapter",
            admin_add_chapter_command
        )
    )

    application.add_handler(
        CommandHandler(
            "uploadpages",
            admin_upload_pages_command
        )
    )

    application.add_handler(
        CommandHandler(
            "donepages",
            admin_done_pages
        )
    )

    application.add_handler(
        CommandHandler(
            "publishchapter",
            admin_publish_chapter
        )
    )

    application.add_handler(
        CommandHandler(
            "publishmanga",
            admin_publish_manga
        )
    )

    application.add_handler(
        CommandHandler(
            "mangalist",
            admin_manga_list
        )
    )

    # --------------------------------------------------------
    # CALLBACK TUGMALARI
    # --------------------------------------------------------

    application.add_handler(
        CallbackQueryHandler(callback_router)
    )

    # --------------------------------------------------------
    # ADMIN UCHUN SAHIFA YUKLASH
    # --------------------------------------------------------

    application.add_handler(
        MessageHandler(
            filters.PHOTO,
            admin_receive_page
        ),
        group=1
    )

    # --------------------------------------------------------
    # PDF TARJIMASI
    # --------------------------------------------------------

    application.add_handler(
        MessageHandler(
            filters.Document.PDF,
            pdf_translation_handler
        ),
        group=2
    )

    # --------------------------------------------------------
    # RASM TARJIMASI
    # --------------------------------------------------------

    application.add_handler(
        MessageHandler(
            filters.PHOTO | filters.Document.IMAGE,
            image_translation_handler
        ),
        group=2
    )

    # --------------------------------------------------------
    # ODDIY MATNLAR
    # --------------------------------------------------------

    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            text_message_handler
        ),
        group=3
    )

    # --------------------------------------------------------
    # XATOLIKLARNI USHLASH
    # --------------------------------------------------------

    application.add_error_handler(
        global_error_handler
    )

    return application


# ============================================================
# MANGA UZ AI V4 — MAIN
# ============================================================

def main():

    init_database()

    application = build_application()

    log.info("MANGA UZ AI V4 ishga tushmoqda...")

    application.run_polling(
        drop_pending_updates=False,
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
