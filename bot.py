"""
Telegram গ্রুপ চালানোর বট — ওয়েলকাম + স্প্যাম বন্ধ + গ্রুপ কেনার মেসেজ
ফ্রি হোস্টিং: Render (webhook)

সেটআপ দেখো: README.md
টোকেন কোডে লিখবে না — Render-এর Environment-এ BOT_TOKEN হিসেবে বসাবে।
"""

import os
import re
import html
import time
import logging
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from telegram import Update, ChatPermissions
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
# তোমার Telegram ইউজারনেম (@ ছাড়া) — Render-এ ADMIN_USERNAME হিসেবে বসাবে
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "YOUR_USERNAME")
# তোমার Telegram User ID (ঐচ্ছিক) — @userinfobot থেকে পাবে
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0") or 0)
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")  # যেমন: https://telegram-group-bot-xxxx.onrender.com
PORT = int(os.environ.get("PORT", "10000"))

# লিংক ধরার প্যাটার্ন
LINK_RE = re.compile(r"(https?://|www\.|t\.me/|telegram\.me/)", re.IGNORECASE)

# খারাপ শব্দের তালিকা — নিজের মতো বাড়াতে/কমাতে পারো
BAD_WORDS = [
    "fuck", "bitch", "shit", "bastard",
    "চুদ", "মাদারচোদ", "বোকাচোদা", "খানকি",
]

# গ্রুপ কিনতে চাইলে যে শব্দগুলো লিখলে বট উত্তর দেবে
BUY_WORDS = ["কিনতে", "কিনব", "কিনতে চাই", "buy", "price", "দাম", "কত টাকা"]

# ওয়ার্নিং গোনা (user_id -> সংখ্যা)
warnings: dict[int, int] = {}

# ফ্লাড কন্ট্রোল: ১০ সেকেন্ডে ৫টার বেশি মেসেজ হলে ওয়ার্নিং
# (মেমোরিতে থাকে — Render ঘুম থেকে উঠলে/রিস্টার্ট হলে গোনা নতুন করে শুরু হয়)
FLOOD_LIMIT = 5
FLOOD_WINDOW = 10
message_times: dict[int, deque] = defaultdict(deque)
flood_cooldown_until: dict[int, float] = {}

# লিংক নিয়ম: একজন মেম্বার ৩০ মিনিটে মাত্র একবার লিংক দিতে পারবে।
# সাধারণ মেসেজে কোনো বাধা নেই — শুধু লিংকের জন্য এই অপেক্ষা।
# (মেমোরিতে থাকে — Render রিস্টার্ট হলে গোনা নতুন করে শুরু হয়)
LINK_COOLDOWN = 30 * 60  # ৩০ মিনিট, সেকেন্ডে
last_link_time: dict[int, float] = {}
link_notice_until: dict[int, float] = {}

WELCOME_TEXT = """👋 স্বাগতম {name}!

📌 গ্রুপের নিয়ম:
1️⃣ লিংক ৩০ মিনিটে একবারই দেওয়া যাবে
2️⃣ গালি বা খারাপ ভাষা ব্যবহার করবে না
3️⃣ স্প্যাম করলে ৩ বার ওয়ার্নিং, তারপর মিউট

🛒 গ্রুপ কিনতে মেসেজ করুন @{admin}"""

BUY_TEXT = "🛒 গ্রুপ কিনতে মেসেজ করুন @{admin}"


async def is_admin(update: Update, user_id: int) -> bool:
    """ইউজার গ্রুপের অ্যাডমিন কি না দেখো।"""
    if ADMIN_ID and user_id == ADMIN_ID:
        return True
    try:
        member = await update.effective_chat.get_member(user_id)
        return member.status in ("administrator", "creator")
    except Exception:
        return False


async def give_warning(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int, reason: str):
    """ওয়ার্নিং দাও; ৩ বার হলে ১ ঘণ্টা মিউট করো।"""
    warnings[user_id] = warnings.get(user_id, 0) + 1
    count = warnings[user_id]
    name = update.effective_user.first_name or "বন্ধু"

    if count >= 3:
        try:
            await update.effective_chat.restrict_member(
                user_id,
                ChatPermissions(can_send_messages=False),
                until_date=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            warnings[user_id] = 0
            await update.effective_message.reply_text(
                f"⛔ {name}, ৩ বার ওয়ার্নিং পেয়েছো — ১ ঘণ্টার জন্য মিউট করা হলো।"
            )
        except Exception as e:
            logger.warning("mute failed: %s", e)
            await update.effective_message.reply_text(
                f"⚠️ {name}, ৩ বার ওয়ার্নিং! বটকে অ্যাডমিন বানাও, নাহলে মিউট করতে পারবে না।"
            )
    else:
        await update.effective_message.reply_text(
            f"⚠️ {name}, {reason} — ওয়ার্নিং {count}/3"
        )


# ---------- কমান্ড ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 আমি গ্রুপ ম্যানেজার বট।\n\n"
        "আমাকে গ্রুপে অ্যাডমিন বানালে আমি:\n"
        "✅ নতুন মেম্বারকে স্বাগতম জানাবো\n"
        "🔗 লিংক ৩০ মিনিটে একবার — বেশি দিলে মুছে দেবো\n"
        "🚫 স্প্যাম/গালির মেসেজ মুছে দেবো\n"
        "⚠️ ৩ বার ওয়ার্নিং দিলে মিউট করবো\n\n"
        f"🛒 গ্রুপ কিনতে মেসেজ করুন @{ADMIN_USERNAME}\n\n"
        "কমান্ড: /rules — নিয়ম | /buy — গ্রুপ কেনার তথ্য\n"
        "অ্যাডমিন কমান্ড (রিপ্লাই দিয়ে): /warn /mute /unmute /ban /unban"
    )


async def rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📌 গ্রুপের নিয়ম:\n"
        "1️⃣ লিংক ৩০ মিনিটে একবারই দেওয়া যাবে (সাধারণ মেসেজ যত খুশি)\n"
        "2️⃣ গালি বা খারাপ ভাষা ব্যবহার করবে না\n"
        "3️⃣ স্প্যাম করলে ৩ বার ওয়ার্নিং, তারপর ১ ঘণ্টা মিউট\n\n"
        f"🛒 গ্রুপ কিনতে মেসেজ করুন @{ADMIN_USERNAME}"
    )


async def buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(BUY_TEXT.format(admin=ADMIN_USERNAME))


async def warn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন রিপ্লাই দিয়ে /warn লিখলে ওই ইউজারকে ওয়ার্নিং দেবে।"""
    if not update.message.reply_to_message:
        await update.message.reply_text("কাউকে ওয়ার্নিং দিতে তার মেসেজে রিপ্লাই দিয়ে /warn লেখো।")
        return
    if not await is_admin(update, update.effective_user.id):
        await update.message.reply_text("শুধু অ্যাডমিন /warn ব্যবহার করতে পারবে।")
        return
    target = update.message.reply_to_message.from_user
    await give_warning(update, context, target.id, "অ্যাডমিন ওয়ার্নিং দিয়েছে")


async def _admin_target(update: Update, cmd: str):
    """অ্যাডমিন কমান্ডের টার্গেট বের করো; সমস্যা হলে None।"""
    if not update.message.reply_to_message:
        await update.message.reply_text(f"কারো মেসেজে রিপ্লাই দিয়ে /{cmd} লেখো।")
        return None
    if not await is_admin(update, update.effective_user.id):
        await update.message.reply_text(f"শুধু অ্যাডমিন /{cmd} ব্যবহার করতে পারবে।")
        return None
    return update.message.reply_to_message.from_user


async def mute_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন রিপ্লাই দিয়ে /mute লিখলে ১ ঘণ্টা মিউট।"""
    target = await _admin_target(update, "mute")
    if not target:
        return
    try:
        await update.effective_chat.restrict_member(
            target.id,
            ChatPermissions(can_send_messages=False),
            until_date=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        await update.message.reply_text(f"🔇 {target.first_name or 'ইউজার'} ১ ঘণ্টার জন্য মিউট।")
    except Exception as e:
        logger.warning("mute_cmd failed: %s", e)
        await update.message.reply_text("মিউট করা গেল না — বটের Ban Users পারমিশন আছে কিনা দেখো।")


async def unmute_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন রিপ্লাই দিয়ে /unmute লিখলে মিউট খুলবে।"""
    target = await _admin_target(update, "unmute")
    if not target:
        return
    try:
        await update.effective_chat.restrict_member(
            target.id,
            ChatPermissions(
                can_send_messages=True,
                can_send_audios=True,
                can_send_documents=True,
                can_send_photos=True,
                can_send_videos=True,
                can_send_video_notes=True,
                can_send_voice_notes=True,
                can_send_polls=True,
                can_send_other_messages=True,
                can_add_web_page_previews=True,
            ),
        )
        await update.message.reply_text(f"🔊 {target.first_name or 'ইউজার'} এখন আবার মেসেজ দিতে পারবে।")
    except Exception as e:
        logger.warning("unmute_cmd failed: %s", e)
        await update.message.reply_text("আনমিউট করা গেল না — বটের Ban Users পারমিশন আছে কিনা দেখো।")


async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন রিপ্লাই দিয়ে /ban লিখলে গ্রুপ থেকে বের করে দেবে।"""
    target = await _admin_target(update, "ban")
    if not target:
        return
    try:
        await update.effective_chat.ban_member(target.id)
        await update.message.reply_text(f"🚫 {target.first_name or 'ইউজার'} ব্যান করা হলো।")
    except Exception as e:
        logger.warning("ban_cmd failed: %s", e)
        await update.message.reply_text("ব্যান করা গেল না — বটের Ban Users পারমিশন আছে কিনা দেখো।")


async def unban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন রিপ্লাই দিয়ে /unban লিখলে আবার জয়েন করতে পারবে।"""
    target = await _admin_target(update, "unban")
    if not target:
        return
    try:
        await update.effective_chat.unban_member(target.id, only_if_banned=True)
        await update.message.reply_text(f"✅ {target.first_name or 'ইউজার'} আনব্যান — আবার জয়েন করতে পারবে।")
    except Exception as e:
        logger.warning("unban_cmd failed: %s", e)
        await update.message.reply_text("আনব্যান করা গেল না — বটের Ban Users পারমিশন আছে কিনা দেখো।")


# ---------- গ্রুপ মেসেজ ----------

async def welcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """নতুন মেম্বার জয়েন করলে মেনশন দিয়ে স্বাগতম মেসেজ।"""
    for member in update.message.new_chat_members:
        if member.is_bot:
            continue
        name = html.escape(member.first_name or "বন্ধু")
        # মেনশন: নামে চাপ দিলে ওই মেম্বারের প্রোফাইল খুলবে, নোটিফিকেশনও যাবে
        mention = f'<a href="tg://user?id={member.id}">{name}</a>'
        await update.message.reply_text(
            WELCOME_TEXT.format(name=mention, admin=ADMIN_USERNAME),
            parse_mode=ParseMode.HTML,
        )


async def check_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """গ্রুপের প্রতিটা মেসেজ দেখে স্প্যাম/গালি/কেনার কথা ধরো।"""
    msg = update.message
    if not msg or not (msg.text or msg.caption):
        return
    if msg.chat.type not in ("group", "supergroup"):
        return

    user = msg.from_user
    text = msg.text or msg.caption or ""

    # অ্যাডমিনদের মেসেজে হাত দেবে না
    if await is_admin(update, user.id):
        return

    # ০. ফ্লাড: ১০ সেকেন্ডে ৫টার বেশি মেসেজ
    now = time.monotonic()
    times = message_times[user.id]
    times.append(now)
    while times and now - times[0] > FLOOD_WINDOW:
        times.popleft()
    if len(times) > FLOOD_LIMIT and now >= flood_cooldown_until.get(user.id, 0):
        flood_cooldown_until[user.id] = now + 60
        times.clear()
        try:
            await msg.delete()
        except Exception as e:
            logger.warning("flood delete failed: %s", e)
        await give_warning(update, context, user.id, "পরপর অনেক মেসেজ (ফ্লাড) দেওয়া নিষেধ")
        return

    # ১. গ্রুপ কিনতে চাইলে উত্তর দাও
    low = text.lower()
    if any(w in text for w in BUY_WORDS) or any(w in low for w in ["buy", "price"]):
        await msg.reply_text(BUY_TEXT.format(admin=ADMIN_USERNAME))
        return

    # ২. খারাপ শব্দ থাকলে মুছে ওয়ার্নিং দাও
    if any(w in low for w in BAD_WORDS):
        try:
            await msg.delete()
        except Exception as e:
            logger.warning("delete failed: %s", e)
            return
        await give_warning(update, context, user.id, "খারাপ ভাষা ব্যবহার করা নিষেধ")
        return

    # ৩. লিংক: ৩০ মিনিটে একবার চলবে, তার আগে আবার দিলে মুছে জানিয়ে দাও
    #    (সাধারণ মেসেজে এই নিয়ম নেই)
    if LINK_RE.search(text):
        now_ts = time.time()
        last = last_link_time.get(user.id, 0)
        wait = LINK_COOLDOWN - (now_ts - last)
        if wait > 0:
            try:
                await msg.delete()
            except Exception as e:
                logger.warning("delete failed: %s", e)
                return
            # একই জনকে বারবার জানিয়ে গ্রুপ ভরাবে না — মিনিটে একবার নোটিশ
            if now_ts >= link_notice_until.get(user.id, 0):
                link_notice_until[user.id] = now_ts + 60
                mins = int(wait // 60) + 1
                name = user.first_name or "বন্ধু"
                await msg.reply_text(
                    f"⏳ {name}, ৩০ মিনিটে একবারই লিংক দেওয়া যাবে। "
                    f"আর প্রায় {mins} মিনিট পর আবার লিংক দিতে পারবে। "
                    f"সাধারণ মেসেজ যত খুশি দাও, তাতে বাধা নেই।"
                )
            return
        last_link_time[user.id] = now_ts
        return


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN দেওয়া হয়নি — Render-এর Environment-এ বসাও।")

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("rules", rules))
    app.add_handler(CommandHandler("buy", buy))
    app.add_handler(CommandHandler("warn", warn_cmd))
    app.add_handler(CommandHandler("mute", mute_cmd))
    app.add_handler(CommandHandler("unmute", unmute_cmd))
    app.add_handler(CommandHandler("ban", ban_cmd))
    app.add_handler(CommandHandler("unban", unban_cmd))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome))
    app.add_handler(MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, check_message))

    if WEBHOOK_URL:
        # Render ফ্রি প্ল্যানে webhook — ২৪ ঘণ্টা চলবে
        logger.info("Webhook mode: %s", WEBHOOK_URL)
        app.run_webhook(
            listen="0.0.0.0",
            port=PORT,
            url_path="webhook",
            webhook_url=WEBHOOK_URL.rstrip("/") + "/webhook",
        )
    else:
        # WEBHOOK_URL না থাকলে polling (নিজের কম্পিউটারে চালানোর জন্য)
        logger.info("Polling mode")
        app.run_polling()


if __name__ == "__main__":
    main()
