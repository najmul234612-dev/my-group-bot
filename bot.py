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
import asyncio
import logging
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from telegram import Update, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ChatMemberHandler,
    ChatJoinRequestHandler,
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
# গ্রুপ কেনার যোগাযোগ (ওয়েলকাম/অটো পোস্ট/buy উত্তরে দেখাবে)
SALES_CONTACT = "gurupsells"
# তোমার Telegram User ID (ঐচ্ছিক) — @userinfobot থেকে পাবে
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0") or 0)
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")  # যেমন: https://telegram-group-bot-xxxx.onrender.com
PORT = int(os.environ.get("PORT", "10000"))

# ব্রডকাস্টের জন্য গ্রুপের তালিকা।
# বট যেসব গ্রুপে আছে সেগুলো নিজে মনে রাখবে; তবে Render রিস্টার্ট হলে
# তালিকা মুছে যাবে। স্থায়ী করতে Render-এ GROUP_IDS হিসেবে কমা দিয়ে
# গ্রুপের ID বসিয়ে রাখতে পারো, যেমন: -1001234567890,-1009876543210
# গ্রুপের ID জানতে বটকে প্রাইভেটে /groups পাঠাও।
known_groups: set[int] = set()

# অটো পোস্ট: প্রতি ঘণ্টায় এই মেসেজগুলো ঘুরিয়ে ঘুরিয়ে সব পরিচিত
# গ্রুপে পোস্ট হবে। কোন ঘণ্টায় কোনটা যাবে তা ঘণ্টার হিসাবেই ঠিক
# হয়, তাই সার্ভার রিস্টার্ট হলেও ক্রম নষ্ট হয় না।
AUTO_POSTS = [
    "https://t.me/+En-El1axSaE4NDY1",
    "https://t.me/+Skf5Uczw3FtlOWJl",
    "https://t.me/+NSVmzTa7g_gzMWE9",
    (
        "🔥 কম দামে আমাদের নিজস্ব গ্রুপ কিনুন!\n\n"
        "💎 সরাসরি এডমিনের কাছ থেকে।\n"
        "🛡️ সাথে পাচ্ছেন লাইফটাইম সার্ভিস।\n\n"
        "📩 নিতে ইনবক্স করুন 👇\n"
        "✨ @gurupsells"
    ),
]
_last_post_hour: int | None = None
DHAKA = timezone(timedelta(hours=6))

# ফোর্স জয়েন: মেসেজ করতে হলে এই চ্যানেল/গ্রুপে জয়েন থাকতে হবে।
# Render-এ FORCE_JOIN হিসেবে কমা দিয়ে বসাবে, যেমন: @mychannel,@mygroup
# বটকে ওই চ্যানেল/গ্রুপে অ্যাডমিন বানাতে হবে, নাহলে যাচাই করা যাবে না।
FORCE_JOIN = [c.strip() for c in os.environ.get("FORCE_JOIN", "").split(",") if c.strip()]
# প্রাইভেট চ্যানেলের ইনভাইট লিংক (জয়েন বোতামের জন্য), Render-এ FORCE_JOIN_LINK
FORCE_JOIN_LINK = os.environ.get("FORCE_JOIN_LINK", "")
_join_cache: dict[tuple, tuple] = {}
# যারা জয়েন রিকোয়েস্ট দিয়েছে: (চ্যানেলের ID, user_id)।
# রিকোয়েস্ট দিলেই মেসেজ করতে পারবে, approve/add করার দরকার নেই।
join_requested: set[tuple] = set()
# গ্রুপে একবারে শুধু একটা ফোর্স-জয়েন নোটিশ থাকবে (ওয়েলকামের মতো):
# chat_id -> (নোটিশ মেসেজ, কার জন্য, কখন পাঠানো)
last_force_notice: dict[int, tuple] = {}


async def _is_member_of(context: ContextTypes.DEFAULT_TYPE, chat_ref: str, user_id: int) -> bool:
    """ইউজার ওই চ্যানেল/গ্রুপের মেম্বার কি না (৫ মিনিট ক্যাশে থাকে)।"""
    # জয়েন রিকোয়েস্ট দিয়ে থাকলেই চলবে, approve লাগবে না
    ref_id = int(chat_ref) if chat_ref.lstrip("-").isdigit() else None
    if ref_id is not None and (ref_id, user_id) in join_requested:
        return True
    # খেয়াল: প্রাইভেট চ্যানেলে রিকোয়েস্ট দিলে শুধু ওই চ্যানেলের শর্তই
    # পূরণ হবে — @username চ্যানেলেও আলাদা করে জয়েন থাকতে হবে
    key = (chat_ref, user_id)
    cached = _join_cache.get(key)
    now = time.time()
    if cached and cached[1] > now:
        return cached[0]
    try:
        member = await context.bot.get_chat_member(ref_id if ref_id is not None else chat_ref, user_id)
        ok = member.status in ("member", "administrator", "creator") or (
            member.status == "restricted" and getattr(member, "is_member", False)
        )
    except Exception as e:
        # বট ওই চ্যানেলে অ্যাডমিন না হলে যাচাই হবে না — তখন মেসেজ মুছবে না
        logger.warning("force join check failed for %s: %s", chat_ref, e)
        return True
    # জয়েন থাকলে ৫ মিনিট ক্যাশ; জয়েন না থাকলে ক্যাশ নয় — নাহলে জয়েন
    # করার পরও কিছুক্ষণ মেসেজ মুছে যেত, মনে হতো ফোর্স জয়েন কাজ করছে না
    if ok:
        _join_cache[key] = (ok, now + 300)
    return ok
for _gid in os.environ.get("GROUP_IDS", "").split(","):
    _gid = _gid.strip()
    if _gid:
        try:
            known_groups.add(int(_gid))
        except ValueError:
            pass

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
warnings: dict[tuple, int] = {}  # (chat_id, user_id) — প্রতিটা গ্রুপে আলাদা হিসাব

# ফ্লাড কন্ট্রোল: ১০ সেকেন্ডে ৫টার বেশি মেসেজ হলে ওয়ার্নিং
# (মেমোরিতে থাকে — Render ঘুম থেকে উঠলে/রিস্টার্ট হলে গোনা নতুন করে শুরু হয়)
FLOOD_LIMIT = 5
FLOOD_WINDOW = 10
message_times: dict[tuple, deque] = defaultdict(deque)  # (chat_id, user_id)
flood_cooldown_until: dict[tuple, float] = {}  # (chat_id, user_id)

# লিংক নিয়ম: একজন মেম্বার ১০ মিনিটে মাত্র একবার লিংক দিতে পারবে।
# সাধারণ মেসেজে কোনো বাধা নেই — শুধু লিংকের জন্য এই অপেক্ষা।
# (মেমোরিতে থাকে — Render রিস্টার্ট হলে গোনা নতুন করে শুরু হয়)
LINK_COOLDOWN = 10 * 60  # ১০ মিনিট, সেকেন্ডে
# (গ্রুপের ID, user_id) -> শেষ লিংক দেওয়ার সময়।
# প্রতিটা গ্রুপের হিসাব আলাদা — এক গ্রুপে লিংক দিলে অন্য গ্রুপে অপেক্ষা করতে হবে না।
last_link_time: dict[tuple, float] = {}
link_notice_until: dict[tuple, float] = {}  # (chat_id, user_id)
forward_notice_until: dict[tuple, float] = {}  # (chat_id, user_id)
long_notice_until: dict[tuple, float] = {}  # (chat_id, user_id)

# মেসেজের সর্বোচ্চ দৈর্ঘ্য: ২০০ অক্ষরের বেশি লিখলে অটো ডিলিট
# (অ্যাডমিনদের জন্য এই নিয়ম নেই)
MAX_MESSAGE_LENGTH = 200

def _rules_lines() -> list[str]:
    """নিয়মের তালিকা — ফোর্স জয়েন চালু থাকলে সেই নিয়মটাও আসবে।"""
    lines = []
    if FORCE_JOIN:
        lines.append(
            "মেসেজ করতে হলে আগে জয়েন করতে হবে: " + ", ".join(FORCE_JOIN)
        )
    lines += [
        "লিংক ১০ মিনিটে একবারই দেওয়া যাবে",
        "ফরোয়ার্ড মেসেজ দেওয়া যাবে না (শুধু অ্যাডমিনরা পারবে)",
        "২০০ অক্ষরের বেশি লম্বা মেসেজ দেওয়া যাবে না",
        "একই টেক্সট ৫ বারের বেশি দিলে মিউট (লিংকে মিউট নেই)",
        "অ্যাডমিন ছাড়া গ্রুপে বট যোগ করা যাবে না",
        "গালি বা স্প্যাম করলে ৩ বার ওয়ার্নিং, তারপর ১ ঘণ্টা মিউট",
    ]
    return lines


def _numbered_rules() -> str:
    marks = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣"]
    return "\n".join(
        f"{marks[i]} {line}" for i, line in enumerate(_rules_lines())
    )


def _welcome_text(name: str) -> str:
    return (
        f"👋 স্বাগতম {name}!\n\n"
        "🔥 কম দামে আমাদের নিজস্ব গ্রুপ কিনুন!\n\n"
        "💎 সরাসরি এডমিনের কাছ থেকে।\n"
        "🛡️ সাথে পাচ্ছেন লাইফটাইম সার্ভিস।\n\n"
        "📩 নিতে ইনবক্স করুন 👇\n"
        f"✨ @{SALES_CONTACT}"
    )

BUY_TEXT = "🛒 গ্রুপ কিনতে মেসেজ করুন @{admin}"

# ওয়েলকাম মেসেজ কত সেকেন্ড পর নিজে মুছে যাবে (গ্রুপ পরিষ্কার রাখতে)
WELCOME_DELETE_AFTER = 120  # ২ মিনিট

# বটের ওয়ার্নিং/নোটিশ মেসেজও ২ মিনিট পর নিজে মুছে যাবে
NOTICE_DELETE_AFTER = 120

# একই টেক্সট বার বার: ১ ঘণ্টার মধ্যে একই লেখা ৫ বারের বেশি দিলে মিউট।
# লিংকের মেসেজ এই নিয়মে পড়বে না — লিংক দিলে মিউট হবে না।
DUPLICATE_WINDOW = 60 * 60  # ১ ঘণ্টা, সেকেন্ডে
text_history: dict[tuple, list] = defaultdict(list)

# প্রতিটা গ্রুপের শেষ ওয়েলকাম মেসেজ — নতুন জন এলে আগেরটা মুছে যাবে,
# যাতে গ্রুপে একসাথে একটার বেশি ওয়েলকাম মেসেজ না থাকে
last_welcome: dict[int, object] = {}

# ---------- হিসাব (stats) ----------
# প্রতিদিনের হিসাব মেমোরিতে থাকে; দিন বদলালে আগের দিনের রিপোর্ট
# মালিককে প্রাইভেটে পাঠিয়ে নতুন দিনের হিসাব শুরু হয়।
# Render রিস্টার্ট হলে হিসাব নতুন করে শুরু হবে — তাই প্রতিদিনের রিপোর্টই
# মাসের হিসাবের ভরসা। মালিক বটকে একবার /stats পাঠালেই বট তাকে চিনে রাখবে।
DHAKA = timezone(timedelta(hours=6))
# ADMIN_ID বসানো থাকলে রিস্টার্টের পরও রিপোর্ট মালিকের কাছেই যাবে
# (প্রাইভেট চ্যাটের ID আর ইউজারের ID একই)। না থাকলে মালিক /stats
# পাঠালে বট তাকে চিনে রাখবে, কিন্তু রিস্টার্টে সেই চেনা মুছে যাবে।
owner_chat_id: int = ADMIN_ID


def _today() -> str:
    return datetime.now(DHAKA).strftime("%Y-%m-%d")


stats = {
    "date": _today(),
    "joins": 0,
    "active_users": set(),
    "messages": 0,
    "links_deleted": 0,
    "forwards_deleted": 0,
    "long_deleted": 0,
    "force_join_deleted": 0,
    "warnings": 0,
}


def _stats_text(title: str) -> str:
    return (
        f"📊 {title} ({stats['date']})\n"
        f"👋 নতুন মেম্বার: {stats['joins']} জন\n"
        f"🙋 সক্রিয় ইউজার: {len(stats['active_users'])} জন\n"
        f"💬 মোট মেসেজ: {stats['messages']}টা\n"
        f"🔗 লিংক ডিলিট: {stats['links_deleted']}টা\n"
        f"↪️ ফরোয়ার্ড ডিলিট: {stats['forwards_deleted']}টা\n"
        f"📏 লম্বা মেসেজ ডিলিট: {stats['long_deleted']}টা\n"
        f"🔒 ফোর্স জয়েন ডিলিট: {stats['force_join_deleted']}টা\n"
        f"⚠️ ওয়ার্নিং: {stats['warnings']}টা"
    )


async def _rollover(context: ContextTypes.DEFAULT_TYPE):
    """দিন বদলে গেলে আগের দিনের রিপোর্ট মালিককে পাঠিয়ে হিসাব রিসেট করো।"""
    if stats["date"] == _today():
        return
    if owner_chat_id:
        try:
            await context.bot.send_message(
                chat_id=owner_chat_id,
                text=_stats_text("গতকালের হিসাব"),
            )
        except Exception as e:
            logger.warning("daily report failed: %s", e)
    stats.update(
        date=_today(), joins=0, active_users=set(),
        messages=0, links_deleted=0, forwards_deleted=0, long_deleted=0,
        force_join_deleted=0, warnings=0,
    )


async def is_admin(update: Update, user_id: int) -> bool:
    """ইউজার গ্রুপের অ্যাডমিন/ওনার কি না দেখো।

    ওনার/অ্যাডমিনের মেসেজে কোনো নিয়ম চলবে না — ফোর্স জয়েনও না।
    একভাবে যাচাই ব্যর্থ হলে অন্যভাবে চেষ্টা করো, যাতে ওনারের
    মেসেজ ভুলে মুছে না যায়।
    """
    if ADMIN_ID and user_id == ADMIN_ID:
        return True
    msg = update.effective_message
    user = msg.from_user if msg else None
    if user and user.username and ADMIN_USERNAME and (
        user.username.lower() == ADMIN_USERNAME.lower()
    ):
        return True
    chat = update.effective_chat
    try:
        member = await chat.get_member(user_id)
        if member.status in ("administrator", "creator"):
            return True
    except Exception:
        pass
    try:
        admins = await chat.get_administrators()
        return any(a.user.id == user_id for a in admins)
    except Exception:
        return False


# গ্রুপে একবারে শুধু একটা নোটিশ থাকবে (ওয়েলকাম মেসেজের মতো):
# নতুন নোটিশ এলে আগেরটা মুছে যাবে, আর নোটিশ ২ মিনিট পর নিজে মুছবে
last_notice: dict[int, object] = {}


async def _send_notice(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, parse_mode=None):
    """গ্রুপে নোটিশ পাঠাও — ওয়েলকামের মতো একবারে একটাই থাকবে।"""
    sent = await context.bot.send_message(
        chat_id=chat_id, text=text, parse_mode=parse_mode,
    )
    prev = last_notice.get(chat_id)
    if prev is not None:
        try:
            await prev.delete()
        except Exception:
            pass
    last_notice[chat_id] = sent
    asyncio.create_task(_delete_later(sent, NOTICE_DELETE_AFTER))
    return sent


async def give_warning(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int, reason: str, name: str = ""):
    """ওয়ার্নিং দাও; ৩ বার হলে ১ ঘণ্টা মিউট করো।"""
    stats["warnings"] += 1
    warn_key = (update.effective_chat.id, user_id)
    warnings[warn_key] = warnings.get(warn_key, 0) + 1
    count = warnings[warn_key]
    name = name or (update.effective_user.first_name if update.effective_user else None) or "বন্ধু"

    if count >= 3:
        try:
            await update.effective_chat.restrict_member(
                user_id,
                ChatPermissions(can_send_messages=False),
                until_date=datetime.now(timezone.utc) + timedelta(hours=1),
            )
            warnings[warn_key] = 0
            # reply নয়, সরাসরি মেসেজ — মূল মেসেজটা মুছে ফেলা হয়ে থাকতে পারে,
            # মুছে ফেলা মেসেজে reply দিলে Telegram পাঠাতে দেয় না
            await _send_notice(
                context,
                update.effective_chat.id,
                f"⛔ {name}, ৩ বার ওয়ার্নিং পেয়েছো — ১ ঘণ্টার জন্য মিউট করা হলো। "
                f"অ্যাডমিন চাইলে তার মেসেজে রিপ্লাই দিয়ে /unmute লিখে খুলতে পারবে।",
            )
        except Exception as e:
            logger.warning("mute failed: %s", e)
            await _send_notice(
                context,
                update.effective_chat.id,
                f"⚠️ {name}, ৩ বার ওয়ার্নিং! বটকে অ্যাডমিন বানাও, নাহলে মিউট করতে পারবে না।",
            )
    else:
        await _send_notice(
            context,
            update.effective_chat.id,
            f"⚠️ {name}, {reason} — ওয়ার্নিং {count}/3",
        )


# ---------- কমান্ড ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 আমি গ্রুপ ম্যানেজার বট।\n\n"
        "আমাকে গ্রুপে অ্যাডমিন বানালে আমি:\n"
        "✅ নতুন মেম্বারকে স্বাগতম জানাবো\n"
        "🔗 লিংক ১০ মিনিটে একবার — বেশি দিলে মুছে দেবো\n"
        "↪️ ফরোয়ার্ড মেসেজ মুছে দেবো (শুধু অ্যাডমিনরা পারবে)\n"
        "📏 ২০০ অক্ষরের বেশি লম্বা মেসেজ মুছে দেবো\n"
        "🔁 একই টেক্সট ৫ বারের বেশি দিলে মিউট, লিংক দিলে মিউট হবে না\n"
        + (
            "🔒 চ্যানেল/গ্রুপে জয়েন না থাকলে মেসেজ মুছে দেবো ("
            + ", ".join(FORCE_JOIN) + ")\n"
            if FORCE_JOIN else ""
        )
        + "🤖 অ্যাডমিন ছাড়া কেউ বট যোগ করলে সরিয়ে দেবো\n"
        "🚫 স্প্যাম/গালির মেসেজ মুছে দেবো\n"
        "⚠️ ৩ বার ওয়ার্নিং দিলে মিউট করবো\n\n"
        f"🛒 গ্রুপ কিনতে মেসেজ করুন @{SALES_CONTACT}\n\n"
        "কমান্ড: /rules — নিয়ম | /buy — গ্রুপ কেনার তথ্য\n"
        "অ্যাডমিন কমান্ড (রিপ্লাই দিয়ে): /warn /mute /unmute /ban /unban"
    )


async def rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"📌 গ্রুপের নিয়ম:\n{_numbered_rules()}\n\n"
        f"🛒 গ্রুপ কিনতে মেসেজ করুন @{SALES_CONTACT}"
    )


async def buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(BUY_TEXT.format(admin=SALES_CONTACT))


async def warn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন রিপ্লাই দিয়ে /warn লিখলে ওই ইউজারকে ওয়ার্নিং দেবে।"""
    if not update.message.reply_to_message:
        await update.message.reply_text("কাউকে ওয়ার্নিং দিতে তার মেসেজে রিপ্লাই দিয়ে /warn লেখো।")
        return
    if not await is_admin(update, update.effective_user.id):
        await update.message.reply_text("শুধু অ্যাডমিন /warn ব্যবহার করতে পারবে।")
        return
    target = update.message.reply_to_message.from_user
    await give_warning(update, context, target.id, "অ্যাডমিন ওয়ার্নিং দিয়েছে", name=target.first_name or "")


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


# ---------- ব্রডকাস্ট (শুধু বটের মালিক) ----------

def is_owner(update: Update) -> bool:
    """বটের মালিক কি না — ADMIN_ID অথবা ADMIN_USERNAME মিললেই হবে।"""
    user = update.effective_user
    if not user:
        return False
    if ADMIN_ID and user.id == ADMIN_ID:
        return True
    return bool(user.username) and user.username.lower() == ADMIN_USERNAME.lower()


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """মালিক প্রাইভেটে /broadcast লিখলে সব গ্রুপে মেসেজ যাবে।

    ব্যবহার:
    /broadcast তোমার লেখা        — লেখা সব গ্রুপে যাবে
    ছবি/ভিডিও/মেসেজে রিপ্লাই দিয়ে /broadcast — ওই মেসেজটাই সব গ্রুপে যাবে
    """
    if not is_owner(update):
        await update.message.reply_text("শুধু বটের মালিক /broadcast ব্যবহার করতে পারবে।")
        return
    global owner_chat_id
    if update.effective_chat.type == "private":
        owner_chat_id = update.effective_chat.id
    if not known_groups:
        await update.message.reply_text(
            "এখনো কোনো গ্রুপের তালিকা নেই। বটকে গ্রুপে অ্যাডমিন করে "
            "গ্রুপে একটা মেসেজ দাও, অথবা Render-এ GROUP_IDS বসাও।"
        )
        return

    reply = update.message.reply_to_message
    text = " ".join(context.args) if context.args else ""
    if not reply and not text:
        await update.message.reply_text(
            "ব্যবহার:\n"
            "/broadcast তোমার লেখা — লেখাটা সব গ্রুপে যাবে\n"
            "অথবা ছবি/ভিডিও/মেসেজে রিপ্লাই দিয়ে /broadcast লেখো"
        )
        return

    sent = failed = 0
    for gid in list(known_groups):
        try:
            if reply:
                await context.bot.copy_message(
                    chat_id=gid,
                    from_chat_id=reply.chat_id,
                    message_id=reply.message_id,
                )
            else:
                await context.bot.send_message(chat_id=gid, text=text)
            sent += 1
        except Exception as e:
            logger.warning("broadcast to %s failed: %s", gid, e)
            failed += 1
        await asyncio.sleep(0.1)  # Telegram-এর সীমা এড়াতে ধীরে পাঠাও

    await update.message.reply_text(
        f"📢 ব্রডকাস্ট শেষ: {sent}টা গ্রুপে গেছে"
        + (f", {failed}টা গ্রুপে যায়নি (বট হয়তো ওখানে নেই/অ্যাডমিন না)" if failed else "")
        + "।"
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """মালিক /stats পাঠালে আজকের হিসাব দেখাও; মালিককে চিনেও রাখো।"""
    global owner_chat_id
    if not is_owner(update):
        await update.message.reply_text("শুধু বটের মালিক /stats ব্যবহার করতে পারবে।")
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("হিসাব দেখতে বটকে প্রাইভেটে /stats পাঠাও।")
        return
    owner_chat_id = update.effective_chat.id
    await _rollover(context)
    text = (
        _stats_text("আজকের হিসাব")
        + "\n\n🔒 ফোর্স জয়েন: "
        + (", ".join(FORCE_JOIN) if FORCE_JOIN else "বন্ধ (FORCE_JOIN বসানো নেই)")
        + "\n\nপ্রতিদিনের হিসাব দিন বদলালে তোমাকে পাঠিয়ে দেবো — "
        "মাস শেষে যোগ করলেই মান্থলি হিসাব পেয়ে যাবে।"
    )
    if not ADMIN_ID:
        # রিস্টার্টের পরও রিপোর্ট পেতে একবার ADMIN_ID বসিয়ে রাখতে বলো
        text += (
            f"\n\n🔑 তোমার ID: {update.effective_user.id}\n"
            "Render-এর Environment-এ ADMIN_ID হিসেবে এই নম্বরটা বসিয়ে "
            "রাখলে বট রিস্টার্ট হলেও প্রতিদিনের রিপোর্ট তোমার কাছেই যাবে।"
        )
    await update.message.reply_text(text)


async def groups_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """মালিককে জানা গ্রুপগুলোর তালিকা দেখাও।"""
    if not is_owner(update):
        await update.message.reply_text("শুধু বটের মালিক /groups ব্যবহার করতে পারবে।")
        return
    global owner_chat_id
    if update.effective_chat.type == "private":
        owner_chat_id = update.effective_chat.id
    if not known_groups:
        await update.message.reply_text("এখনো কোনো গ্রুপ জানা নেই।")
        return
    lines = "\n".join(str(g) for g in sorted(known_groups))
    await update.message.reply_text(
        f"বট মোট {len(known_groups)}টা গ্রুপে আছে:\n{lines}\n\n"
        "স্থায়ী করতে Render-এ GROUP_IDS হিসেবে এই ID-গুলো কমা দিয়ে বসিয়ে রাখো।"
    )


async def track_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """বটকে গ্রুপে যোগ/অ্যাডমিন/বের করলে গ্রুপের তালিকা হালনাগাদ করো।"""
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup"):
        return
    status = update.my_chat_member.new_chat_member.status
    if status in ("member", "administrator", "creator"):
        known_groups.add(chat.id)
    elif status in ("left", "kicked"):
        known_groups.discard(chat.id)


# ---------- গ্রুপ মেসেজ ----------

async def _delete_later(message, delay: int):
    """কিছুক্ষণ অপেক্ষা করে মেসেজটা মুছে দাও।"""
    await asyncio.sleep(delay)
    try:
        await message.delete()
    except Exception:
        pass  # আগেই মুছে গেলে বা পারমিশন না থাকলে চুপ থাকো


async def welcome(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """নতুন মেম্বার জয়েন করলে মেনশন দিয়ে স্বাগতম মেসেজ।

    অ্যাডমিন ছাড়া কেউ বট যোগ করলে সেই বটটা সাথে সাথে সরিয়ে দেওয়া হবে।
    """
    await _rollover(context)
    adder = update.message.from_user
    for member in update.message.new_chat_members:
        if member.is_bot:
            # নিজেকে কখনো সরাবে না; অ্যাডমিন যোগ করলে থাকতে পারবে
            if member.id == context.bot.id:
                continue
            if adder and await is_admin(update, adder.id):
                continue
            try:
                await update.effective_chat.ban_member(member.id)
                await update.effective_chat.unban_member(
                    member.id, only_if_banned=True
                )
            except Exception as e:
                logger.warning("bot kick failed: %s", e)
                continue
            if adder:
                name = html.escape(adder.first_name or "বন্ধু")
                mention = f'<a href="tg://user?id={adder.id}">{name}</a>'
                await _send_notice(
                    context,
                    update.effective_chat.id,
                    f"🤖 {mention}, অ্যাডমিন ছাড়া গ্রুপে বট যোগ করা যাবে না। "
                    f"বটটা সরিয়ে দেওয়া হলো।",
                    parse_mode=ParseMode.HTML,
                )
            continue
        stats["joins"] += 1
        name = html.escape(member.first_name or "বন্ধু")
        # মেনশন: নামে চাপ দিলে ওই মেম্বারের প্রোফাইল খুলবে, নোটিফিকেশনও যাবে
        mention = f'<a href="tg://user?id={member.id}">{name}</a>'
        sent = await update.message.reply_text(
            _welcome_text(mention),
            parse_mode=ParseMode.HTML,
        )
        # আগের ওয়েলকাম মেসেজ থাকলে মুছে দাও — শুধু নতুন জনেরটাই থাকবে
        chat_id = update.effective_chat.id
        prev = last_welcome.get(chat_id)
        if prev is not None:
            try:
                await prev.delete()
            except Exception:
                pass
        last_welcome[chat_id] = sent
        # ২ মিনিট পর ওয়েলকাম মেসেজ নিজে মুছে যাবে
        asyncio.create_task(_delete_later(sent, WELCOME_DELETE_AFTER))
    # "অমুক জয়েন করেছে" সার্ভিস মেসেজটা লুকিয়ে দাও
    try:
        await update.message.delete()
    except Exception:
        pass


async def hide_left(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """\"অমুক গ্রুপ ছেড়েছে\" সার্ভিস মেসেজটা লুকিয়ে দাও।"""
    try:
        await update.message.delete()
    except Exception:
        pass


async def on_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """জয়েন রিকোয়েস্ট এলে মনে রাখো — রিকোয়েস্ট দিলেই সে মেসেজ করতে পারবে।"""
    req = update.chat_join_request
    if req:
        join_requested.add((req.chat.id, req.from_user.id))
        logger.info("join request recorded: chat=%s user=%s", req.chat.id, req.from_user.id)


_reported_channels: set[int] = set()


async def on_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """চ্যানেলে পোস্ট দেখলে চ্যানেলের ID মালিককে প্রাইভেটে জানাও (একবার)।"""
    post = update.channel_post
    if not post:
        return
    chat = post.chat
    if chat.id in _reported_channels:
        return
    _reported_channels.add(chat.id)
    logger.info("channel post seen: %s (%s)", chat.id, chat.title)
    if owner_chat_id:
        try:
            await context.bot.send_message(
                chat_id=owner_chat_id,
                text=(
                    f"📢 চ্যানেলের ID: {chat.id}\n"
                    f"Render-এর Environment-এ FORCE_JOIN হিসেবে এই ID বসালে "
                    f"প্রাইভেট চ্যানেল দিয়ে ফোর্স জয়েন চালু হবে।"
                ),
            )
        except Exception as e:
            logger.warning("channel id report failed: %s", e)


async def on_private_forward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """প্রাইভেটে চ্যানেলের মেসেজ ফরোয়ার্ড করলে চ্যানেলের ID জানিয়ে দাও।"""
    msg = update.message
    if not msg or msg.chat.type != "private":
        return
    origin = msg.forward_origin
    chat = getattr(origin, "chat", None)
    if chat:
        await msg.reply_text(
            f"📢 চ্যানেলের ID: {chat.id}\n"
            f"Render-এর Environment-এ FORCE_JOIN হিসেবে এই ID বসাও।"
        )


async def check_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """গ্রুপের প্রতিটা মেসেজ দেখে স্প্যাম/গালি/কেনার কথা ধরো।"""
    msg = update.message
    if not msg:
        return
    if msg.chat.type not in ("group", "supergroup"):
        return
    if not msg.from_user:
        return  # অ্যানোনিমাস অ্যাডমিন/চ্যানেল পোস্ট — হিসাবের বাইরে রাখো
    # অ্যানোনিমাস অ্যাডমিন হিসেবে পোস্ট করলে মেসেজটা গ্রুপের নামে আসে —
    # ওনার/অ্যাডমিনই লিখছেন, তাই ফোর্স জয়েনসহ কোনো নিয়ম চলবে না
    if msg.sender_chat and msg.sender_chat.id == msg.chat.id:
        known_groups.add(msg.chat.id)
        return
    if msg.from_user.id == 1087968824:  # GroupAnonymousBot
        known_groups.add(msg.chat.id)
        return
    known_groups.add(msg.chat.id)  # ব্রডকাস্টের তালিকার জন্য মনে রাখো
    await _rollover(context)
    stats["messages"] += 1
    stats["active_users"].add(msg.from_user.id)

    user = msg.from_user
    text = msg.text or msg.caption or ""

    # অ্যাডমিনদের মেসেজে হাত দেবে না
    if await is_admin(update, user.id):
        return

    # ফোর্স জয়েন: চ্যানেল/গ্রুপে জয়েন না থাকলে মেসেজ ডিলিট।
    # তবে যে গ্রুপে জয়েন করতে বলা হচ্ছে, সেই গ্রুপের ভেতরে এই নিয়ম
    # চলবে না — নাহলে ওই গ্রুপে মেসেজ দিতেও চ্যানেলে জয়েন লাগত।
    _chat_username = (msg.chat.username or "").lower()
    _is_force_join_target = bool(_chat_username) and any(
        ref.lstrip("@").lower() == _chat_username for ref in FORCE_JOIN
    )
    if FORCE_JOIN and not _is_force_join_target:
        missing = []
        for ref in FORCE_JOIN:
            if not await _is_member_of(context, ref, user.id):
                missing.append(ref)
        if missing:
            try:
                await msg.delete()
                stats["force_join_deleted"] += 1
            except Exception as e:
                logger.warning("force join delete failed: %s", e)
                return
            # ওয়েলকামের মতো: গ্রুপে একবারে শুধু একটা নোটিশ থাকবে।
            # নতুন কেউ মেসেজ দিলে আগের নোটিশ মুছে তারটা দেখাবে,
            # আর নোটিশটা ২ মিনিট পর নিজে মুছে যাবে।
            now_ts = time.time()
            prev = last_force_notice.get(msg.chat.id)
            if prev and prev[1] == user.id and now_ts - prev[2] < 60:
                return  # তার নোটিশটাই এখনো দেখাচ্ছে, আবার পাঠানোর দরকার নেই
            name = html.escape(user.first_name or "বন্ধু")
            mention = f'<a href="tg://user?id={user.id}">{name}</a>'
            buttons = []
            for ref in missing:
                if ref.startswith("@"):
                    buttons.append([InlineKeyboardButton(
                        f"👉 {ref} এ জয়েন করুন",
                        url=f"https://t.me/{ref.lstrip('@')}",
                    )])
                elif FORCE_JOIN_LINK:
                    buttons.append([InlineKeyboardButton(
                        "👉 চ্যানেলে জয়েন রিকোয়েস্ট দিন",
                        url=FORCE_JOIN_LINK,
                    )])
            _need_join = any(r.startswith("@") for r in missing)
            _need_req = any(not r.startswith("@") for r in missing)
            if _need_join and _need_req:
                _fj_text = (
                    f"🔒 {mention}, মেসেজ করতে হলে দুটোতেই জয়েন করতে হবে — "
                    f"একটাতে জয়েন করুন, আরেকটাতে জয়েন রিকোয়েস্ট দিন। "
                    f"রিকোয়েস্ট দিলেই হবে, approve লাগবে না।"
                )
            elif _need_req:
                _fj_text = (
                    f"🔒 {mention}, মেসেজ করতে হলে চ্যানেলে জয়েন "
                    f"রিকোয়েস্ট দিন। রিকোয়েস্ট দিলেই মেসেজ করতে পারবেন।"
                )
            else:
                _fj_text = (
                    f"🔒 {mention}, মেসেজ করতে হলে আগে চ্যানেলে জয়েন করুন।"
                )
            sent = await context.bot.send_message(
                chat_id=msg.chat.id,
                text=_fj_text,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(buttons) if buttons else None,
            )
            if prev:
                try:
                    await prev[0].delete()
                except Exception:
                    pass
            last_force_notice[msg.chat.id] = (sent, user.id, now_ts)
            asyncio.create_task(_delete_later(sent, NOTICE_DELETE_AFTER))
            return

    # ফরোয়ার্ড মেসেজ: শুধু অ্যাডমিনরা ফরোয়ার্ড করতে পারবে,
    # সাধারণ মেম্বারের ফরোয়ার্ড করা মেসেজ মুছে যাবে
    if msg.forward_origin is not None:
        try:
            await msg.delete()
            stats["forwards_deleted"] += 1
        except Exception as e:
            logger.warning("forward delete failed: %s", e)
            return
        now_ts = time.time()
        if now_ts >= forward_notice_until.get((msg.chat.id, user.id), 0):
            forward_notice_until[(msg.chat.id, user.id)] = now_ts + 60
            name = html.escape(user.first_name or "বন্ধু")
            mention = f'<a href="tg://user?id={user.id}">{name}</a>'
            await _send_notice(
                context,
                msg.chat.id,
                f"🚫 {mention}, গ্রুপে ফরোয়ার্ড মেসেজ দেওয়া যাবে না। "
                f"শুধু অ্যাডমিনরা ফরোয়ার্ড করতে পারবে।",
                parse_mode=ParseMode.HTML,
            )
        return

    # লম্বা মেসেজ: ২০০ অক্ষরের বেশি লিখলে অটো ডিলিট
    if text and len(text) > MAX_MESSAGE_LENGTH:
        try:
            await msg.delete()
            stats["long_deleted"] += 1
        except Exception as e:
            logger.warning("long delete failed: %s", e)
            return
        now_ts = time.time()
        if now_ts >= long_notice_until.get((msg.chat.id, user.id), 0):
            long_notice_until[(msg.chat.id, user.id)] = now_ts + 60
            name = html.escape(user.first_name or "বন্ধু")
            mention = f'<a href="tg://user?id={user.id}">{name}</a>'
            await _send_notice(
                context,
                msg.chat.id,
                f"📏 {mention}, ২০০ অক্ষরের বেশি লম্বা মেসেজ দেওয়া যাবে না। "
                f"ছোট করে লেখো।",
                parse_mode=ParseMode.HTML,
            )
        return

    # ০. ফ্লাড: ১০ সেকেন্ডে ৫টার বেশি মেসেজ
    now = time.monotonic()
    times = message_times[(msg.chat.id, user.id)]
    times.append(now)
    while times and now - times[0] > FLOOD_WINDOW:
        times.popleft()
    if len(times) > FLOOD_LIMIT and now >= flood_cooldown_until.get((msg.chat.id, user.id), 0):
        flood_cooldown_until[(msg.chat.id, user.id)] = now + 60
        times.clear()
        try:
            await msg.delete()
        except Exception as e:
            logger.warning("flood delete failed: %s", e)
        await give_warning(update, context, user.id, "পরপর অনেক মেসেজ (ফ্লাড) দেওয়া নিষেধ")
        return

    # একই টেক্সট বার বার: ১ ঘণ্টার মধ্যে একই লেখা ৫ বারের বেশি দিলে
    # মিউট। লিংকের মেসেজ এই নিয়মে পড়বে না — লিংক দিলে মিউট হবে না,
    # লিংকের জন্য শুধু ১০ মিনিটে একবারের নিয়মটা চলবে।
    if text:
        entities_all = list(msg.entities or []) + list(msg.caption_entities or [])
        is_link_msg = bool(LINK_RE.search(text)) or any(
            e.type in ("url", "text_link") for e in entities_all
        )
        norm = " ".join(text.lower().split())
        if not is_link_msg and len(norm) >= 4:
            key = (msg.chat.id, user.id, norm)
            history = [t for t in text_history[key] if now - t < DUPLICATE_WINDOW]
            history.append(now)
            text_history[key] = history
            if len(history) > 5:
                text_history[key] = []
                try:
                    await msg.delete()
                except Exception as e:
                    logger.warning("duplicate delete failed: %s", e)
                until = datetime.now(timezone.utc) + timedelta(minutes=30)
                try:
                    await msg.chat.restrict_member(
                        user.id,
                        permissions=ChatPermissions(can_send_messages=False),
                        until_date=until,
                    )
                except Exception as e:
                    logger.warning("duplicate mute failed: %s", e)
                    return
                name = html.escape(user.first_name or "বন্ধু")
                mention = f'<a href="tg://user?id={user.id}">{name}</a>'
                await _send_notice(
                    context,
                    msg.chat.id,
                    f"🔇 {mention}, একই টেক্সট বারবার দেওয়ায় "
                    f"৩০ মিনিটের জন্য মিউট করা হলো।",
                    parse_mode=ParseMode.HTML,
                )
                return
            # পুরনো এন্ট্রি জমে গেলে মেয়াদ শেষগুলো ফেলে দাও
            if len(text_history) > 5000:
                expired = [k for k, ts_list in text_history.items()
                           if not ts_list or now - ts_list[-1] >= DUPLICATE_WINDOW]
                for k in expired:
                    del text_history[k]

    # লেখা না থাকলে (শুধু ছবি/স্টিকার) বাকি চেকগুলো লাগবে না
    if not text:
        return

    low = text.lower()

    # ২. খারাপ শব্দ থাকলে মুছে ওয়ার্নিং দাও
    if any(w in low for w in BAD_WORDS):
        try:
            await msg.delete()
        except Exception as e:
            logger.warning("delete failed: %s", e)
            return
        await give_warning(update, context, user.id, "খারাপ ভাষা ব্যবহার করা নিষেধ")
        return

    # ৩. লিংক: ১০ মিনিটে একবার চলবে, তার আগে আবার দিলে মুছে জানিয়ে দাও
    #    (সাধারণ মেসেজে এই নিয়ম নেই)
    entities = list(msg.entities or []) + list(msg.caption_entities or [])
    has_link = bool(LINK_RE.search(text)) or any(
        e.type in ("url", "text_link") for e in entities
    )
    if has_link:
        # এক মেসেজে শুধু একটা লিংক — একসাথে অনেকগুলো দিলে মুছে দাও
        url_entities = [e for e in entities if e.type in ("url", "text_link")]
        link_count = len(url_entities) if url_entities else len(LINK_RE.findall(text))
        if link_count > 1:
            try:
                await msg.delete()
                stats["links_deleted"] += 1
            except Exception as e:
                logger.warning("delete failed: %s", e)
                return
            name = html.escape(user.first_name or "বন্ধু")
            mention = f'<a href="tg://user?id={user.id}">{name}</a>'
            await _send_notice(
                context,
                msg.chat.id,
                f"🔗 {mention}, শুধুমাত্র একটি লিংক শেয়ার করুন।",
                parse_mode=ParseMode.HTML,
            )
            return
        # লিংক দিলে শুধু লিংকই থাকবে, সাথে কোনো লেখা নয়।
        # লেখা লিখলে শুধু লেখা — লিংক আর লেখা একসাথে চলবে না।
        rest = LINK_RE.sub(" ", text)
        rest = re.sub(r"\S*\.\S+", " ", rest)  # ডোমেইন জাতীয় বাকি অংশ
        if any(ch.isalpha() for ch in rest):
            try:
                await msg.delete()
                stats["links_deleted"] += 1
            except Exception as e:
                logger.warning("delete failed: %s", e)
                return
            name = html.escape(user.first_name or "বন্ধু")
            mention = f'<a href="tg://user?id={user.id}">{name}</a>'
            await _send_notice(
                context,
                msg.chat.id,
                f"🔗 {mention}, লিংক দিলে শুধু লিংক দিন, সাথে লেখা নয়। "
                f"লেখা লিখলে শুধু লেখা দিন।",
                parse_mode=ParseMode.HTML,
            )
            return
        now_ts = time.time()
        last = last_link_time.get((msg.chat.id, user.id), 0)
        wait = LINK_COOLDOWN - (now_ts - last)
        if wait > 0:
            try:
                await msg.delete()
                stats["links_deleted"] += 1
            except Exception as e:
                logger.warning("delete failed: %s", e)
                return
            # একই জনকে বারবার জানিয়ে গ্রুপ ভরাবে না — মিনিটে একবার নোটিশ
            if now_ts >= link_notice_until.get((msg.chat.id, user.id), 0):
                link_notice_until[(msg.chat.id, user.id)] = now_ts + 60
                mins = int(wait // 60) + 1
                name = html.escape(user.first_name or "বন্ধু")
                mention = f'<a href="tg://user?id={user.id}">{name}</a>'
                # reply নয়, সরাসরি মেসেজ — লিংকের মেসেজটা মুছে ফেলা হয়েছে,
                # মুছে ফেলা মেসেজে reply দিলে Telegram পাঠাতে দেয় না
                await _send_notice(
                    context,
                    msg.chat.id,
                    f"⏳ {mention}, ১০ মিনিটে একবারই লিংক দেওয়া যাবে। "
                    f"আর প্রায় {mins} মিনিট পর আবার লিংক দিতে পারবে। "
                    f"সাধারণ মেসেজ যত খুশি দাও, তাতে বাধা নেই।",
                    parse_mode=ParseMode.HTML,
                )
            return
        last_link_time[(msg.chat.id, user.id)] = now_ts
        return

    # গ্রুপ কিনতে চাইলে উত্তর দাও — সবার শেষে, যাতে "buy/price" লিখে
    # কেউ লিংক বা গালির নিয়ম এড়াতে না পারে
    if any(w in text for w in BUY_WORDS) or any(w in low for w in ["buy", "price"]):
        await msg.reply_text(BUY_TEXT.format(admin=SALES_CONTACT))
        return


async def _send_auto_post(context: ContextTypes.DEFAULT_TYPE):
    """এই ঘণ্টার মেসেজটা সব পরিচিত গ্রুপে পোস্ট করো।"""
    hour = datetime.now(DHAKA).hour
    text = AUTO_POSTS[hour % len(AUTO_POSTS)]
    for chat_id in list(known_groups):
        try:
            await context.bot.send_message(chat_id=chat_id, text=text)
        except Exception as e:
            logger.warning("auto post failed for %s: %s", chat_id, e)


async def auto_post_job(context: ContextTypes.DEFAULT_TYPE):
    """প্রতি ঘণ্টায় একবার অটো পোস্ট (৫ মিনিট পর পর যাচাই করে)।"""
    global _last_post_hour
    now = datetime.now(DHAKA)
    hour = now.hour
    if _last_post_hour is None:
        # সার্ভার ঘুম থেকে উঠলেই এই যাচাই চলে। ঘণ্টার শুরুর দিকে
        # (প্রথম ১০ মিনিটে) উঠলে এই ঘণ্টার পোস্টটা এখনই পাঠাও,
        # নাহলে ঘুমের কারণে পোস্ট মিস হয়ে যাবে।
        _last_post_hour = hour
        if now.minute <= 10 and known_groups:
            await _send_auto_post(context)
        return
    if hour != _last_post_hour:
        _last_post_hour = hour
        if known_groups:
            await _send_auto_post(context)


async def autopost_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন চাইলে এখনই একটা অটো পোস্ট পাঠাও (টেস্টের জন্য)।"""
    chat = update.effective_chat
    if chat.type not in ("group", "supergroup"):
        return
    if not await is_admin(update, update.effective_user.id):
        return
    known_groups.add(chat.id)
    hour = datetime.now(DHAKA).hour
    await context.bot.send_message(
        chat_id=chat.id, text=AUTO_POSTS[hour % len(AUTO_POSTS)]
    )



async def delete_command_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """গ্রুপে কমান্ড লেখা মেসেজ মুছে দাও, যাতে পরিবেশ নষ্ট না হয়।

    কমান্ডের কাজ আগে হয়ে যায় (আলাদা হ্যান্ডলার গ্রুপে চলে),
    তারপর লেখাটা মুছে যায়। প্রাইভেট চ্যাটে হাত দেবে না।
    """
    msg = update.message
    if not msg or msg.chat.type not in ("group", "supergroup"):
        return
    try:
        await msg.delete()
    except Exception:
        pass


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
    app.add_handler(CommandHandler("broadcast", broadcast_cmd))
    app.add_handler(CommandHandler("groups", groups_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("autopost", autopost_cmd))
    app.add_handler(ChatMemberHandler(track_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(on_join_request))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, on_channel_post))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.FORWARDED, on_private_forward))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome))
    app.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, hide_left))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND & ~filters.StatusUpdate.ALL, check_message))
    app.add_handler(
        MessageHandler(filters.COMMAND, delete_command_message), group=1
    )

    # অটো পোস্টের যাচাই: ৫ মিনিট পর পর দেখবে নতুন ঘণ্টা শুরু হলো কিনা
    if app.job_queue:
        app.job_queue.run_repeating(auto_post_job, interval=300, first=30)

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
