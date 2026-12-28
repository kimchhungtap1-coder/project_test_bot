
import os
import re
import hmac
import logging
import threading
import requests

from flask import Flask, request, abort

# =========================================================
# CONFIGURATION
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "0")
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN environment variable")

try:
    ADMIN_ID = int(ADMIN_ID_RAW)
except ValueError:
    raise RuntimeError("ADMIN_ID must be numeric")

if ADMIN_ID == 0:
    raise RuntimeError("Missing or invalid ADMIN_ID")

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("telegram_bot")

# =========================================================
# RAM STORAGE ONLY
# =========================================================

CUSTOMERS = {}
PENDING_RECIPIENT = None

STATE_LOCK = threading.RLock()


# =========================================================
# TELEGRAM API
# =========================================================

def telegram_request(method, payload):
    try:
        response = requests.post(
            f"{API_URL}/{method}",
            json=payload,
            timeout=25
        )

        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            logger.error("Telegram API error: %s", result)
            return None

        return result.get("result")

    except requests.RequestException:
        logger.exception("Telegram request failed")
        return None


def send_message(chat_id, text, reply_markup=None):
    payload = {
        "chat_id": chat_id,
        "text": text
    }

    if reply_markup:
        payload["reply_markup"] = reply_markup

    return telegram_request("sendMessage", payload)


def normalize_phone(value):
    digits = re.sub(r"\D", "", str(value or ""))

    if digits.startswith("855"):
        return "0" + digits[3:]

    return digits


# =========================================================
# CUSTOMER MANAGEMENT
# =========================================================

def remember_customer(message):
    user = message.get("from") or {}
    chat = message.get("chat") or {}

    if chat.get("type") != "private":
        return

    user_id = user.get("id")
    chat_id = chat.get("id")

    if not user_id or not chat_id or user_id == ADMIN_ID:
        return

    key = str(user_id)

    with STATE_LOCK:
        customer = CUSTOMERS.setdefault(
            key,
            {
                "chat_id": chat_id,
                "username": None,
                "phone": None
            }
        )

        customer["chat_id"] = chat_id

        if user.get("username"):
            customer["username"] = (
                user["username"].lstrip("@").lower()
            )

        contact = message.get("contact")

        if contact and contact.get("user_id") == user_id:
            customer["phone"] = contact.get("phone_number")

    logger.info("Customer saved: %s", user_id)


def find_customer(target):
    target = target.strip()

    with STATE_LOCK:

        if target.startswith("@"):
            wanted = target[1:].lower()

            for customer in CUSTOMERS.values():
                if customer.get("username") == wanted:
                    return customer.get("chat_id")

            return None

        wanted_phone = normalize_phone(target)

        if not wanted_phone:
            return None

        for customer in CUSTOMERS.values():
            saved_phone = customer.get("phone")

            if saved_phone:
                if normalize_phone(saved_phone) == wanted_phone:
                    return customer.get("chat_id")

    return None


# =========================================================
# ADMIN COMMANDS
# =========================================================

def show_admin_help(chat_id):
    send_message(
        chat_id,
        "🇰🇭 សួស្តី Admin!\n\n"
        "សូមជ្រើសរើសអតិថិជន៖\n"
        "/send @username\n"
        "/send 0123456789\n\n"
        "បន្ទាប់មកផ្ញើ Text, Photo, Video, Document ឬ Audio។\n\n"
        "/done — បញ្ចប់ការផ្ញើ\n"
        "/cancel — បោះបង់\n"
        "/customers — ចំនួនអតិថិជនក្នុង RAM"
    )


def handle_admin_command(chat_id, text):
    global PENDING_RECIPIENT

    parts = text.strip().split(maxsplit=1)
    command = parts[0].split("@")[0].lower()

    if command in ("/start", "/help"):

        with STATE_LOCK:
            PENDING_RECIPIENT = None

        show_admin_help(chat_id)
        return True

    if command == "/send":

        if len(parts) != 2 or not parts[1].strip():
            send_message(
                chat_id,
                "សូមប្រើ៖\n/send @username\nឬ\n/send 0123456789"
            )
            return True

        target = parts[1].strip()
        customer_chat_id = find_customer(target)

        if not customer_chat_id:

            if target.startswith("@"):
                reason = (
                    "មិនមាន Username នេះក្នុង RAM ទេ។ "
                    "សូមឱ្យអតិថិជនចុច /start ជាមុន។"
                )
            else:
                reason = (
                    "មិនមានលេខនេះក្នុង RAM ទេ។ "
                    "សូមឱ្យអតិថិជនចុច /start "
                    "និងចែករំលែក Contact ផ្ទាល់ខ្លួន។"
                )

            send_message(chat_id, "❌ " + reason)
            return True

        with STATE_LOCK:
            PENDING_RECIPIENT = customer_chat_id

        send_message(
            chat_id,
            "✅ បានជ្រើសរើសអតិថិជនរួចហើយ!\n\n"
            "ឥឡូវនេះ សូមផ្ញើ Text, Photo, Video, Document ឬ Audio។\n\n"
            "/done — បញ្ចប់\n"
            "/cancel — បោះបង់"
        )

        return True

    if command in ("/done", "/cancel"):

        with STATE_LOCK:
            had_recipient = PENDING_RECIPIENT is not None
            PENDING_RECIPIENT = None

        if had_recipient:
            send_message(
                chat_id,
                "✅ បានបញ្ចប់។"
                if command == "/done"
                else "ការផ្ញើត្រូវបានបោះបង់។"
            )
        else:
            send_message(
                chat_id,
                "មិនមានការផ្ញើដែលកំពុងដំណើរការទេ។"
            )

        return True

    if command == "/customers":

        with STATE_LOCK:
            count = len(CUSTOMERS)

        send_message(
            chat_id,
            f"👥 អតិថិជនក្នុង RAM បច្ចុប្បន្ន៖ {count}\n"
            "ទិន្នន័យនឹងបាត់នៅពេល Bot Restart។"
        )

        return True

    return False


# =========================================================
# FORWARD ADMIN MESSAGE
# =========================================================

def forward_admin_message(admin_chat_id, message):

    with STATE_LOCK:
        recipient = PENDING_RECIPIENT

    if not recipient:
        return False

    if "message_id" not in message:
        send_message(
            admin_chat_id,
            "⚠️ មិនអាចបញ្ជូនមាតិកាប្រភេទនេះបានទេ។"
        )
        return True

    result = telegram_request(
        "copyMessage",
        {
            "chat_id": recipient,
            "from_chat_id": admin_chat_id,
            "message_id": message["message_id"]
        }
    )

    if result:
        send_message(
            admin_chat_id,
            "✅ បានបញ្ជូនទៅអតិថិជនរួចហើយ!"
        )
    else:
        send_message(
            admin_chat_id,
            "❌ បញ្ជូនមិនបានទេ។ "
            "អតិថិជនអាចបាន Block Bot "
            "ឬ Chat ID មិនអាចប្រើបាន។"
        )

    return True


# =========================================================
# FLASK ROUTES
# =========================================================

@app.get("/")
def home():
    return "PRIVATE BOT RUNNING", 200


@app.get("/health")
def health():
    return {"status": "ok"}, 200


    logger.info("========== WEBHOOK RECEIVED ==========")
    logger.info("Request headers received")
    global PENDING_RECIPIENT

    # Verify Telegram webhook secret if configured.
    if WEBHOOK_SECRET:
        received_secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )

        if not hmac.compare_digest(
            received_secret,
            WEBHOOK_SECRET
        ):
            abort(403)

    update = request.get_json(silent=True)

    if not isinstance(update, dict):
        return "OK", 200

    message = update.get("message")

    if not isinstance(message, dict):
        return "OK", 200

    sender = message.get("from") or {}
    chat = message.get("chat") or {}

    chat_id = chat.get("id")
    user_id = sender.get("id")
    text = message.get("text", "")

    if not chat_id or not user_id:
        return "OK", 200

    if chat.get("type") != "private":
        return "OK", 200

    # Remember customer information.
    remember_customer(message)

    # ADMIN
    if user_id == ADMIN_ID:

        if text and handle_admin_command(chat_id, text):
            return "OK", 200

        if forward_admin_message(chat_id, message):
            return "OK", 200

        send_message(
            chat_id,
            "សូមប្រើ /start ដើម្បីមើលរបៀបប្រើ Bot។"
        )

        return "OK", 200

    # CUSTOMER START
    if text and text.split()[0].split("@")[0] == "/start":

        contact_button = {
            "keyboard": [
                [{
                    "text": "📱 ចែករំលែកលេខទូរស័ព្ទ",
                    "request_contact": True
                }]
            ],
            "resize_keyboard": True,
            "one_time_keyboard": True
        }

        send_message(
            chat_id,
            "🇰🇭 សួស្តី! សូមស្វាគមន៍មកកាន់ Bot។\n\n"
            "សូមចុចប៊ូតុងខាងក្រោមដើម្បីចែករំលែក "
            "Contact ផ្ទាល់ខ្លួន។\n"
            "អ្នកក៏អាចប្រើ Username របស់អ្នកបានដែរ។",
            reply_markup=contact_button
        )

        return "OK", 200

    # CUSTOMER CONTACT
    if "contact" in message:

        contact = message["contact"]

        if contact.get("user_id") == user_id:

            send_message(
                chat_id,
                "✅ បានទទួលលេខទូរស័ព្ទហើយ។",
                reply_markup={"remove_keyboard": True}
            )

        else:

            send_message(
                chat_id,
                "សូមចែករំលែក Contact ផ្ទាល់ខ្លួនរបស់អ្នក។"
            )

        return "OK", 200

    return "OK", 200


# =========================================================
# REGISTER WEBHOOK AUTOMATICALLY
# =========================================================

def register_webhook():

    if not WEBHOOK_URL:
        logger.warning(
            "WEBHOOK_URL is missing. Webhook not registered."
        )
        return

    payload = {
        "url": f"{WEBHOOK_URL}/webhook"
    }

    if WEBHOOK_SECRET:
        payload["secret_token"] = WEBHOOK_SECRET

    result = telegram_request("setWebhook", payload)

    if result is not None:
        logger.info("Telegram webhook registered successfully.")
    else:
        logger.error("Telegram webhook registration failed.")


# IMPORTANT:
# This runs when Gunicorn imports bot.py.
# It does not depend on __main__.

register_webhook()


# =========================================================
# LOCAL DEVELOPMENT
# =========================================================

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
