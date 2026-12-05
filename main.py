import os
import html
import uuid
import sqlite3
import asyncio
import logging
import secrets
from contextlib import closing

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError, Forbidden
from aiohttp import web
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

# =========================================================
# CONFIGURATION
# =========================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8817321100"))
DB_PATH = os.getenv("DB_PATH", "bot.db")
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
PORT = int(os.getenv("PORT", "10000"))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip() or secrets.token_urlsafe(32)

DEFAULTS = {
    "how_to_get_file": "https://t.me/BIJOY_ELITE_ARENA_OFFICIAL",
    "contact_owner": "https://t.me/OWNER_BIJOY",
    "welcome_text": (
        "👑 <b>BIJOY PREMIUM FILE STORE</b>\n\n"
        "Welcome, {name}!\n\n📂 Get your files easily.\n"
        "Select an option below."
    ),
}

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger("bijoy_file_bot")

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA foreign_keys=ON")


def init_db():
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        first_name TEXT DEFAULT '',
        username TEXT DEFAULT '',
        joined_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS files (
        token TEXT PRIMARY KEY,
        file_id TEXT NOT NULL,
        file_type TEXT NOT NULL,
        file_name TEXT,
        caption TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS force_channels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id TEXT NOT NULL UNIQUE,
        invite_link TEXT NOT NULL,
        title TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """)
    # Migrate older databases without losing existing users/files.
    user_columns = {r["name"] for r in db.execute("PRAGMA table_info(users)")}
    for name, declaration in (
        ("first_name", "TEXT DEFAULT ''"),
        ("username", "TEXT DEFAULT ''"),
        ("joined_at", "TEXT"),
    ):
        if name not in user_columns:
            db.execute(f"ALTER TABLE users ADD COLUMN {name} {declaration}")
    for key, value in DEFAULTS.items():
        db.execute(
            "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
            (key, value)
        )
    db.commit()


def setting(key):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else DEFAULTS.get(key, "")


def set_setting(key, value):
    db.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value)
    )
    db.commit()


def add_user(user):
    db.execute(
        "INSERT INTO users(user_id,first_name,username) VALUES(?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET "
        "first_name=excluded.first_name, username=excluded.username",
        (user.id, user.first_name or "", user.username or "")
    )
    db.commit()


def save_file(file_id, file_type, file_name, caption):
    token = uuid.uuid4().hex
    db.execute(
        "INSERT INTO files(token,file_id,file_type,file_name,caption) "
        "VALUES(?,?,?,?,?)",
        (token, file_id, file_type, file_name, caption or "")
    )
    db.commit()
    return token


def get_file(token):
    return db.execute(
        "SELECT file_id,file_type,file_name,caption FROM files WHERE token=?",
        (token,)
    ).fetchone()


def get_channels():
    return db.execute(
        "SELECT id,chat_id,invite_link,title FROM force_channels ORDER BY id"
    ).fetchall()


def statistics():
    users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    files = db.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    channels = db.execute("SELECT COUNT(*) FROM force_channels").fetchone()[0]
    return users, files, channels


def is_admin(user_id):
    return bool(ADMIN_ID and user_id == ADMIN_ID)


def main_keyboard(uid):
    rows = [[
        KeyboardButton("📥 How to Get File"),
        KeyboardButton("👨‍💻 Contact Owner")
    ]]
    if is_admin(uid):
        rows.append([KeyboardButton("👑 Admin Panel")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def admin_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Upload Files", callback_data="upload"),
         InlineKeyboardButton("📢 Broadcast", callback_data="broadcast")],
        [InlineKeyboardButton("📊 Statistics", callback_data="stats"),
         InlineKeyboardButton("👥 User List", callback_data="users")],
        [InlineKeyboardButton("🔒 Force Join Channels", callback_data="fj_menu")],
        [InlineKeyboardButton("⚙️ Bot Settings", callback_data="settings")],
    ])


def back_button(target="admin"):
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back", callback_data=target)]])


def cancel_button():
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel")]])


async def show_admin_panel(message):
    await message.reply_text(
        "👑 <b>BIJOY ADMIN CONTROL CENTER</b>\n\n"
        "Choose a management section:",
        parse_mode=ParseMode.HTML,
        reply_markup=admin_keyboard()
    )


async def show_force_menu(message):
    channels = get_channels()
    lines = ["🔒 <b>FORCE JOIN MANAGER</b>", ""]
    if channels:
        lines.append(f"Configured channels: <b>{len(channels)}</b>")
        for i, ch in enumerate(channels, 1):
            lines.append(f"{i}. {html.escape(ch['title'])} — <code>{html.escape(ch['chat_id'])}</code>")
    else:
        lines.append("No force-join channels configured.")
    keyboard = [
        [InlineKeyboardButton("➕ Add Channel", callback_data="fj_add")],
        [InlineKeyboardButton("➖ Remove Channel", callback_data="fj_remove")],
        [InlineKeyboardButton("🔄 Refresh", callback_data="fj_menu")],
        [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin")]
    ]
    await message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def force_join_check(update, context):
    """Return True when the user has joined every configured channel."""
    uid = update.effective_user.id
    missing = []
    for channel in get_channels():
        try:
            member = await context.bot.get_chat_member(channel["chat_id"], uid)
            if member.status in ("left", "kicked"):
                missing.append(channel)
            elif member.status == "restricted" and not member.is_member:
                missing.append(channel)
        except TelegramError:
            logger.exception("Could not verify membership for %s", channel["chat_id"])
            # Fail closed: bot needs to be an admin/member able to inspect membership.
            missing.append(channel)

    if not missing:
        return True

    buttons = []
    for channel in missing:
        buttons.append([InlineKeyboardButton(
            f"📢 Join {channel['title'][:50]}",
            url=channel["invite_link"]
        )])
    buttons.append([InlineKeyboardButton("✅ VERIFY JOIN", callback_data="verify")])
    msg = (
        "🔒 <b>CHANNEL JOIN REQUIRED</b>\n\n"
        "Join the channel(s) below, then press VERIFY JOIN."
    )
    await update.effective_message.reply_text(
        msg, parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    return False


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    add_user(user)
    context.user_data.clear()

    if context.args and context.args[0].startswith("file_"):
        token = context.args[0][5:]
        if not get_file(token):
            await update.effective_message.reply_text("❌ File not found.")
            return
        context.user_data["pending_file"] = token

    if not await force_join_check(update, context):
        return

    token = context.user_data.get("pending_file")
    if token:
        await deliver_file(context, user.id, token)
        return

    text = setting("welcome_text").replace(
        "{name}", html.escape(user.first_name or "User")
    )
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML,
        reply_markup=main_keyboard(user.id)
    )


async def verify_join_callback(update, context):
    q = update.callback_query
    await q.answer()
    if not await force_join_check(update, context):
        return
    token = context.user_data.get("pending_file")
    if token:
        await deliver_file(context, q.from_user.id, token)
    else:
        await q.message.reply_text(
            "✅ Verification successful.",
            reply_markup=main_keyboard(q.from_user.id)
        )


async def deliver_file(context, uid, token):
    data = get_file(token)
    if not data:
        await context.bot.send_message(uid, "❌ File not found.")
        return
    fid, ftype, name, caption = data
    methods = {
        "document": context.bot.send_document,
        "photo": context.bot.send_photo,
        "video": context.bot.send_video,
        "audio": context.bot.send_audio,
        "animation": context.bot.send_animation,
    }
    method = methods.get(ftype)
    if not method:
        await context.bot.send_message(uid, "❌ Unsupported file type.")
        return
    try:
        await method(
            chat_id=uid, **{ftype: fid},
            caption=caption or f"📁 {name or 'File'}"
        )
        context.user_data.pop("pending_file", None)
    except TelegramError:
        logger.exception("File delivery failed")
        await context.bot.send_message(uid, "❌ Delivery failed. Please contact owner.")


def detect_media(message):
    if message.document:
        return message.document.file_id, "document", message.document.file_name or "document"
    if message.photo:
        return message.photo[-1].file_id, "photo", "photo.jpg"
    if message.video:
        return message.video.file_id, "video", message.video.file_name or "video.mp4"
    if message.audio:
        return message.audio.file_id, "audio", message.audio.file_name or "audio"
    if message.animation:
        return message.animation.file_id, "animation", "animation.gif"
    return None


async def upload_file(update, context):
    message = update.effective_message
    media = detect_media(message)
    if not media:
        await message.reply_text("⚠️ Send a document, photo, video, audio or GIF.")
        return
    fid, ftype, name = media
    token = save_file(fid, ftype, name, message.caption or "")
    bot = await context.bot.get_me()
    link = f"https://t.me/{bot.username}?start=file_{token}"
    context.user_data.pop("mode", None)
    await message.reply_text(
        "✅ <b>FILE UPLOADED</b>\n\n"
        f"📁 File: {html.escape(name)}\n\n"
        f'<a href="{link}">📥 CLICK HERE TO GET FILE</a>',
        parse_mode=ParseMode.HTML, disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔗 OPEN FILE LINK", url=link)],
            [InlineKeyboardButton("👑 ADMIN PANEL", callback_data="admin")]
        ])
    )


async def broadcast(update, context):
    message = update.effective_message
    users = db.execute("SELECT user_id FROM users").fetchall()
    status = await message.reply_text("⏳ Broadcast processing...")
    sent = failed = 0
    for row in users:
        try:
            await context.bot.copy_message(
                chat_id=row["user_id"],
                from_chat_id=message.chat_id,
                message_id=message.message_id
            )
            sent += 1
        except RetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 1)
            try:
                await context.bot.copy_message(
                    chat_id=row["user_id"],
                    from_chat_id=message.chat_id,
                    message_id=message.message_id
                )
                sent += 1
            except TelegramError:
                failed += 1
        except (Forbidden, TelegramError):
            failed += 1
        await asyncio.sleep(0.05)
    context.user_data.pop("mode", None)
    await status.edit_text(
        "✅ <b>BROADCAST FINISHED</b>\n\n"
        f"📨 Sent: {sent}\n❌ Failed: {failed}\n👥 Total: {len(users)}",
        parse_mode=ParseMode.HTML
    )


async def callbacks(update, context):
    q = update.callback_query
    uid = q.from_user.id

    if q.data == "verify":
        await verify_join_callback(update, context)
        return

    if not is_admin(uid):
        await q.answer("Not authorized.", show_alert=True)
        return

    await q.answer()
    data = q.data

    if data == "admin":
        await show_admin_panel(q.message)

    elif data == "upload":
        context.user_data["mode"] = "upload"
        await q.message.reply_text(
            "📤 Send a document, photo, video, audio or GIF.",
            reply_markup=cancel_button()
        )

    elif data == "broadcast":
        context.user_data["mode"] = "broadcast"
        await q.message.reply_text(
            "📢 Send the message/media you want to broadcast to registered users.",
            reply_markup=cancel_button()
        )

    elif data == "stats":
        users, files, channels = statistics()
        await q.message.reply_text(
            "📊 <b>BOT STATISTICS</b>\n\n"
            f"👥 Users: {users}\n📁 Stored files: {files}\n"
            f"🔒 Force-join channels: {channels}",
            parse_mode=ParseMode.HTML, reply_markup=back_button()
        )

    elif data == "users":
        rows = db.execute(
            "SELECT user_id,first_name,username FROM users ORDER BY joined_at DESC LIMIT 20"
        ).fetchall()
        lines = ["👥 <b>RECENT USERS (up to 20)</b>", ""]
        for row in rows:
            name = html.escape(row["first_name"] or "Unknown")
            uname = f"@{html.escape(row['username'])}" if row["username"] else "No username"
            lines.append(f"• <code>{row['user_id']}</code> — {name} ({uname})")
        if not rows:
            lines.append("No users yet.")
        await q.message.reply_text(
            "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=back_button()
        )

    elif data == "fj_menu":
        await show_force_menu(q.message)

    elif data == "fj_add":
        context.user_data["mode"] = "fj_add"
        await q.message.reply_text(
            "➕ <b>ADD FORCE-JOIN CHANNEL</b>\n\n"
            "Send one line in this format:\n"
            "<code>@channelusername | https://t.me/channelusername | Channel Title</code>\n\n"
            "The bot must be an administrator in the channel so it can verify membership.",
            parse_mode=ParseMode.HTML, reply_markup=cancel_button()
        )

    elif data == "fj_remove":
        channels = get_channels()
        if not channels:
            await q.message.reply_text("No channels to remove.", reply_markup=back_button("fj_menu"))
        else:
            rows = [[InlineKeyboardButton(
                f"❌ {ch['title'][:35]}",
                callback_data=f"fj_del:{ch['id']}"
            )] for ch in channels]
            rows.append([InlineKeyboardButton("⬅️ Back", callback_data="fj_menu")])
            await q.message.reply_text(
                "Choose the channel to remove:",
                reply_markup=InlineKeyboardMarkup(rows)
            )

    elif data.startswith("fj_del:"):
        channel_id = data.split(":", 1)[1]
        db.execute("DELETE FROM force_channels WHERE id=?", (channel_id,))
        db.commit()
        await q.message.reply_text("✅ Force-join channel removed.", reply_markup=back_button("fj_menu"))

    elif data == "settings":
        await q.message.reply_text(
            "⚙️ <b>BOT SETTINGS</b>\n\n"
            f"How-to link:\n{html.escape(setting('how_to_get_file'))}\n\n"
            f"Owner link:\n{html.escape(setting('contact_owner'))}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✏️ Change How-to Link", callback_data="set_howto")],
                [InlineKeyboardButton("✏️ Change Owner Link", callback_data="set_owner")],
                [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin")]
            ])
        )

    elif data in ("set_howto", "set_owner"):
        context.user_data["mode"] = data
        label = "How-to URL" if data == "set_howto" else "Owner contact URL"
        await q.message.reply_text(
            f"Send the new {label} (https://...):",
            reply_markup=cancel_button()
        )

    elif data == "cancel":
        context.user_data.pop("mode", None)
        await q.message.reply_text("❌ Cancelled.", reply_markup=main_keyboard(uid))


async def message_router(update, context):
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return

    if is_admin(user.id):
        mode = context.user_data.get("mode")
        if mode == "upload":
            await upload_file(update, context)
            return
        if mode == "broadcast":
            await broadcast(update, context)
            return
        if mode == "fj_add":
            if not message.text:
                await message.reply_text("Send the channel details as text.")
                return
            parts = [part.strip() for part in message.text.split("|", 2)]
            if len(parts) != 3 or not parts[0] or not parts[1].startswith("https://t.me/") or not parts[2]:
                await message.reply_text(
                    "❌ Invalid format.\nUse: @channel | https://t.me/channel | Title"
                )
                return
            try:
                db.execute(
                    "INSERT INTO force_channels(chat_id,invite_link,title) VALUES(?,?,?)",
                    (parts[0], parts[1], parts[2][:80])
                )
                db.commit()
            except sqlite3.IntegrityError:
                await message.reply_text("That channel is already configured.")
                return
            context.user_data.pop("mode", None)
            await message.reply_text(
                "✅ Channel added. Make the bot an administrator in that channel, "
                "then test VERIFY JOIN.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔒 Force Join Manager", callback_data="fj_menu")]
                ])
            )
            return
        if mode in ("set_howto", "set_owner"):
            value = (message.text or "").strip()
            if not value.startswith("https://"):
                await message.reply_text("❌ Please send a valid HTTPS URL.")
                return
            key = "how_to_get_file" if mode == "set_howto" else "contact_owner"
            set_setting(key, value)
            context.user_data.pop("mode", None)
            await message.reply_text("✅ Setting updated.", reply_markup=back_button("settings"))
            return

    if not message.text:
        return
    text = message.text.strip()

    if text == "👑 Admin Panel" and is_admin(user.id):
        await show_admin_panel(message)
    elif text == "📥 How to Get File":
        await message.reply_text(
            "📥 Click below:",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📥 HOW TO GET FILE", url=setting("how_to_get_file"))
            ]])
        )
    elif text == "👨‍💻 Contact Owner":
        await message.reply_text(
            "👨‍💻 Contact owner:",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("👨‍💻 CONTACT OWNER", url=setting("contact_owner"))
            ]])
        )


async def panel_command(update, context):
    if is_admin(update.effective_user.id):
        await show_admin_panel(update.effective_message)


def build_bot_application():
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("panel", panel_command))
    application.add_handler(CallbackQueryHandler(callbacks))
    application.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, message_router))
    return application


async def health(request):
    return web.json_response({"status": "ok", "service": "BIJOY FILE STORE BOT"})


async def telegram_webhook(request):
    if request.match_info.get("secret") != WEBHOOK_SECRET:
        raise web.HTTPNotFound()
    supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secrets.compare_digest(supplied_secret, WEBHOOK_SECRET):
        raise web.HTTPUnauthorized(text="Invalid webhook secret")
    try:
        payload = await request.json()
        update = Update.de_json(payload, bot_app.bot)
        await bot_app.process_update(update)
    except Exception:
        logger.exception("Failed to process Telegram webhook update")
        raise web.HTTPBadRequest(text="Invalid update")
    return web.Response(text="OK")


async def on_startup(_web_app):
    init_db()
    await bot_app.initialize()
    await bot_app.start()
    webhook_url = f"{RENDER_EXTERNAL_URL}/webhook/{WEBHOOK_SECRET}"
    await bot_app.bot.set_webhook(
        url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=True,
    )
    logger.info("BIJOY FILE STORE BOT STARTED in webhook mode")
    logger.info("Health endpoint: %s/health", RENDER_EXTERNAL_URL)


async def on_cleanup(_web_app):
    try:
        await bot_app.bot.delete_webhook(drop_pending_updates=False)
        await bot_app.stop()
        await bot_app.shutdown()
    except Exception:
        logger.exception("Error while shutting down bot")


def create_web_app():
    application = web.Application()
    application.router.add_get("/health", health)
    application.router.add_post("/webhook/{secret}", telegram_webhook)
    application.on_startup.append(on_startup)
    application.on_cleanup.append(on_cleanup)
    return application


if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing. Set it in Render Environment Variables.")
if not RENDER_EXTERNAL_URL:
    raise RuntimeError("RENDER_EXTERNAL_URL is missing. Deploy as a Render Web Service.")

init_db()
bot_app = build_bot_application()


if __name__ == "__main__":
    web.run_app(create_web_app(), host="0.0.0.0", port=PORT)
