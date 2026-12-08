import os
import base64
import sqlite3
import logging
import subprocess
import sys
import threading
from datetime import date
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

for _pkg in ("httpx", "pymupdf", "PIL", "dotenv", "telegram"):
    try:
        __import__(_pkg if _pkg != "pymupdf" else "pymupdf")
    except ImportError:
        _pip_name = {
            "PIL": "Pillow",
            "dotenv": "python-dotenv",
            "telegram": "python-telegram-bot",
        }.get(_pkg, _pkg)
        subprocess.check_call([sys.executable, "-m", "pip", "install", _pip_name])

import httpx
import pymupdf
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "mangauz.sqlite3").strip()
DAILY_FREE = int(os.getenv("DAILY_FREE", "5"))
MAX_DOWNLOAD_MB = int(os.getenv("MAX_DOWNLOAD_MB", "20"))
LANGUAGES = ["O'zbekcha", "Русский", "English", "한국어", "日本語", "中文"]
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mangauz")


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"MangaUz AI is running")

    def log_message(self, format, *args):
        pass


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health server listening on port %s", port)


def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY, language TEXT DEFAULT 'O‘zbekcha',
        plan TEXT DEFAULT 'Free', credits INTEGER DEFAULT 0,
        used INTEGER DEFAULT 0, day TEXT DEFAULT ''
    )""")
    con.commit()
    return con


def ensure_user(uid):
    con = db()
    con.execute("INSERT OR IGNORE INTO users(user_id, day) VALUES(?,?)", (uid, date.today().isoformat()))
    con.commit()
    row = con.execute("SELECT language, plan, credits, used, day FROM users WHERE user_id=?", (uid,)).fetchone()
    if row[4] != date.today().isoformat():
        con.execute("UPDATE users SET used=0, day=? WHERE user_id=?", (date.today().isoformat(), uid))
        con.commit()
        row = (row[0], row[1], row[2], 0, date.today().isoformat())
    con.close()
    return row


def consume_credit(uid):
    lang, plan, credits, used, day = ensure_user(uid)
    if credits > 0:
        con = db()
        con.execute("UPDATE users SET credits=credits-1 WHERE user_id=?", (uid,))
        con.commit()
        con.close()
        return True, "hamyon"
    if plan == "Free" and used < DAILY_FREE:
        con = db()
        con.execute("UPDATE users SET used=used+1 WHERE user_id=?", (uid,))
        con.commit()
        con.close()
        return True, "kunlik bepul limit"
    return False, ""


async def gemini(parts, prompt):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY sozlanmagan.")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    contents = [{"role": "user", "parts": [{"text": prompt}, *parts]}]
    async with httpx.AsyncClient(timeout=180) as client:
        r = await client.post(url, json={"contents": contents, "generationConfig": {"temperature": 0.2}})
        r.raise_for_status()
        data = r.json()
    return data["candidates"][0]["content"]["parts"][0]["text"]


def target_language(uid):
    return ensure_user(uid)[0]


async def translate_image_bytes(data: bytes, mime: str, lang: str):
    encoded = base64.b64encode(data).decode()
    prompt = (
        f"Read all visible text in this image and translate it into {lang}. "
        "Preserve the order of speech bubbles/panels. Return only the translated text, "
        "grouped by panel or bubble. Do not describe the picture. If a phrase is unclear, mark [noaniq]."
    )
    return await gemini([{"inline_data": {"mime_type": mime, "data": encoded}}], prompt)


async def translate_text(text: str, lang: str):
    prompt = (
        f"Translate the following document into {lang}. Preserve headings, paragraphs, "
        "lists, names, numbers and meaning. Return only the translation:\n\n{text[:28000]}"
    )
    return await gemini([], prompt)


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Tarjima boshlash", callback_data="translate")],
        [InlineKeyboardButton("🌐 Tilni almashtirish", callback_data="language"),
         InlineKeyboardButton("⭐ Tariflar", callback_data="plans")],
        [InlineKeyboardButton("⚙️ Sozlamalar", callback_data="settings"),
         InlineKeyboardButton("📊 Hisobim", callback_data="account")]
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user.id)
    await update.message.reply_text(
        "🌟 MangaUz AI ga xush kelibsiz!\n\n"
        "Manga, manhwa, komiks rasmlari va PDF hujjatlarni tarjima qiling.\n"
        "Tarjima uchun rasm yoki PDF fayl yuboring.",
        reply_markup=main_keyboard()
    )


async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    lang, plan, credits, used, _ = ensure_user(uid)
    if q.data == "language":
        kb = [[InlineKeyboardButton(x, callback_data="lang:" + x)] for x in LANGUAGES]
        kb.append([InlineKeyboardButton("⬅️ Menyu", callback_data="home")])
        await q.edit_message_text("Tarjima natijasi qaysi tilda bo'lsin?", reply_markup=InlineKeyboardMarkup(kb))
    elif q.data.startswith("lang:"):
        selected = q.data.split(":", 1)[1]
        con = db()
        con.execute("UPDATE users SET language=? WHERE user_id=?", (selected, uid))
        con.commit()
        con.close()
        await q.edit_message_text(f"✅ Tarjima tili: {selected}", reply_markup=main_keyboard())
    elif q.data == "account":
        await q.edit_message_text(
            f"📊 Hisobingiz\nTarif: {plan}\nKunlik foydalanish: {used}/{DAILY_FREE}\n"
            f"Qo'shimcha kredit: {credits}\nTil: {lang}",
            reply_markup=main_keyboard()
        )
    elif q.data == "plans":
        await q.edit_message_text(
            "⭐ Tariflar\n\n🆓 Free — kuniga 5 kredit.\n"
            "💎 Pro va Max — keyingi bosqichda to'lov tizimi bilan ulanadi.\n\n"
            "Hozircha hech qanday to'lov olinmaydi.",
            reply_markup=main_keyboard()
        )
    elif q.data == "settings":
        await q.edit_message_text("⚙️ Sozlamalar\nTarjima tilini «Tilni almashtirish» orqali o'zgartiring.", reply_markup=main_keyboard())
    elif q.data in ("home", "translate"):
        await q.edit_message_text("📎 Tarjima qilish uchun manga rasmini yoki PDF hujjatni shu chatga yuboring.", reply_markup=main_keyboard())


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ok, source = consume_credit(uid)
    if not ok:
        await update.message.reply_text(f"⛔ Bepul limitingiz tugadi. Kunlik limit: {DAILY_FREE} kredit.")
        return
    msg = await update.message.reply_text("🔎 Rasm tahlil qilinmoqda va tarjima qilinmoqda...")
    try:
        photo = update.message.photo[-1]
        f = await context.bot.get_file(photo.file_id)
        bio = await f.download_as_bytearray()
        result = await translate_image_bytes(bytes(bio), "image/jpeg", target_language(uid))
        await msg.edit_text("✅ Tarjima tayyor!\n\n" + result[:3900])
    except Exception:
        log.exception("Image translation failed")
        await msg.edit_text("❌ Tarjima amalga oshmadi. API kaliti yoki rasm hajmini tekshiring.")


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    name = (doc.file_name or "").lower()
    if not name.endswith(".pdf"):
        await update.message.reply_text("Hozircha PDF yoki rasm yuboring. Boshqa hujjat formatlari keyingi versiyada qo'shiladi.")
        return
    if doc.file_size and doc.file_size > MAX_DOWNLOAD_MB * 1024 * 1024:
        await update.message.reply_text(f"PDF hajmi hozircha {MAX_DOWNLOAD_MB} MB dan oshmasligi kerak.")
        return
    ok, source = consume_credit(update.effective_user.id)
    if not ok:
        await update.message.reply_text(f"⛔ Bepul limitingiz tugadi. Kunlik limit: {DAILY_FREE} kredit.")
        return
    status = await update.message.reply_text("📄 PDF qabul qilindi. Matn ajratilmoqda...")
    temp_path = Path(f"/tmp/mangauz_{update.effective_user.id}.pdf")
    try:
        f = await context.bot.get_file(doc.file_id)
        await f.download_to_drive(custom_path=str(temp_path))
        pdf = pymupdf.open(temp_path)
        extracted = "\n\n".join(page.get_text() for page in pdf)
        if not extracted.strip():
            await status.edit_text("⚠️ Bu PDF skanerlangan rasm ko'rinishida. Hozirgi versiya matnli PDF bilan ishlaydi; skan tarjimasi keyingi bosqichda qo'shiladi.")
            return
        result = await translate_text(extracted, target_language(update.effective_user.id))
        output = pymupdf.open()
        page = output.new_page()
        box = page.rect
        page.insert_textbox(pymupdf.Rect(45, 45, box.width - 45, box.height - 45), result[:12000], fontsize=9, fontname="helv")
        out = f"/tmp/mangauz_result_{update.effective_user.id}.pdf"
        output.save(out)
        await update.message.reply_document(document=open(out, "rb"), filename="MangaUz_tarjima.pdf", caption="✅ PDF tarjimasi tayyor!")
        await status.delete()
        output.close()
        Path(out).unlink(missing_ok=True)
    except Exception:
        log.exception("PDF translation failed")
        await status.edit_text("❌ PDF tarjima qilinmadi. Faylni yoki API sozlamalarini tekshiring.")
    finally:
        temp_path.unlink(missing_ok=True)


async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid not in ADMIN_IDS:
        return
    if not context.args or context.args[0] != "stats":
        await update.message.reply_text("Foydalanish: /admin stats")
        return
    con = db()
    users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    con.close()
    await update.message.reply_text(f"👑 Admin statistika\nFoydalanuvchilar: {users}")


async def addcredits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    if len(context.args) != 2 or not all(x.isdigit() for x in context.args):
        await update.message.reply_text("Foydalanish: /addcredits USER_ID MIQDOR")
        return
    uid, amount = map(int, context.args)
    ensure_user(uid)
    con = db()
    con.execute("UPDATE users SET credits=credits+? WHERE user_id=?", (amount, uid))
    con.commit()
    con.close()
    await update.message.reply_text("✅ Kredit qo'shildi.")


def run():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN .env faylida ko'rsatilmagan.")
    start_health_server()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin))
    app.add_handler(CommandHandler("addcredits", addcredits))
    app.add_handler(CallbackQueryHandler(menu))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.run_polling()


if __name__ == "__main__":
    run()
