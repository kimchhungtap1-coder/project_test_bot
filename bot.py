
import os
import re
import hmac
import logging
import threading
import requests

from flask import Flask, request, abort

# =========================================================
# 1. CONFIGURATION
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID_RAW = os.getenv("ADMIN_ID", "0").strip()
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

PORT = int(os.getenv("PORT", "10000"))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing!")

try:
    ADMIN_ID = int(ADMIN_ID_RAW)
except ValueError:
    raise RuntimeError("ADMIN_ID must be a numeric Telegram user ID!")

if ADMIN_ID <= 0:
    raise RuntimeError("ADMIN_ID is missing or invalid!")

if WEBHOOK_SECRET and not re.fullmatch(
    r"[A-Za-z0-9_-]{1,256}", WEBHOOK_SECRET
):
    raise RuntimeError("WEBHOOK_SECRET contains invalid characters!")

app = Flask(__name__)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

logger = logging.getLogger("telegram_bot")

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"


# =========================================================
# 2. RAM STORAGE ONLY
# =========================================================

# Customer information is not saved to a database or file.
CUSTOMERS = {}

# Selected customer for Admin message forwarding.
PENDING_RECIPIENT = None

STATE_LOCK = threading.RLock()


# =========================================================
# 3. TELEGRAM API HELPERS
# =========================================================

def telegram_request(method, payload):

    try:
        response = requests.post(
            f"{API_URL}/{method}",
            json=payload,
            timeout=15
        )

        try:
            result = response.json()
        except ValueError:
            logger.error(
                "Invalid Telegram response: %s",
                response.text[:1000]
            )
            return None

        if not response.ok or not result.get("ok"):
            logger.error(
                "Telegram API %s failed: HTTP %s, response: %s",
                method,
                response.status_code,
                result
            )
            return None

        return result.get("result")

    except requests.RequestException:
        logger.exception("Telegram request failed: %s", method)
        return None


def send_message(chat_id, text, reply_markup=None):

    payload = {
        "chat_id": chat_id,
        "text": text
    }

    if reply_markup:
        payload["reply_markup"] = reply_markup

    return telegram_request("sendMessage", payload)


def get_command(text):

    if not isinstance(text, str) or not text.strip():
        return ""

    first_word = text.strip().split(maxsplit=1)[0]

    return first_word.split("@", 1)[0].lower()


# =========================================================
# 4. PHONE NUMBER NORMALIZATION
# =========================================================

def normalize_phone(value):

    digits = re.sub(r"\D", "", str(value or ""))

    # Cambodia: +85512345678 -> 012345678
    if digits.startswith("855"):
        digits = "0" + digits[3:]

    return digits


# =========================================================
# 5. REMEMBER CUSTOMERS
# =========================================================

def remember_customer(message):

    user = message.get("from") or {}
    chat = message.get("chat") or {}

    if chat.get("type") != "private":
        return

    user_id = user.get("id")
    chat_id = chat.get("id")

    if not user_id or not chat_id:
        return

    if user_id == ADMIN_ID:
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

    logger.info("CUSTOMER SAVED: %s", user_id)


# =========================================================
# 6. FIND CUSTOMER
# =========================================================

def find_customer(target):

    target = target.strip()

    with STATE_LOCK:

        # Find by Telegram username.
        if target.startswith("@"):

            wanted = target[1:].lower()

            for customer in CUSTOMERS.values():

                if customer.get("username") == wanted:
                    return customer.get("chat_id")

            return None

        # Find by phone number.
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
# 7. ADMIN HELP
# =========================================================

def show_admin_help(chat_id):

    send_message(
        chat_id,

        "🇰🇭 សួស្តី Admin!\n\n"

        "សូមជ្រើសរើសអតិថិជន៖\n\n"

        "/send @username\n"
        "/send 0123456789\n\n"

        "បន្ទាប់មកផ្ញើសារដែលអ្នកចង់បញ្ជូន៖\n"
        "• Text\n"
        "• Photo\n"
        "• Video\n"
        "• Document\n"
        "• Audio\n"
        "• Voice\n\n"

        "/done — បញ្ចប់ការផ្ញើ\n"
        "/cancel — បោះបង់\n"
        "/customers — មើលចំនួនអតិថិជន"
    )


# =========================================================
# 8. ADMIN COMMAND HANDLER
# =========================================================

def handle_admin_command(chat_id, text):

    global PENDING_RECIPIENT

    parts = text.strip().split(maxsplit=1)

    command = get_command(text)

    # ADMIN START
    if command in ("/start", "/help"):

        with STATE_LOCK:
            PENDING_RECIPIENT = None

        show_admin_help(chat_id)

        return True

    # ADMIN SEND
    if command == "/send":

        if len(parts) != 2:

            send_message(
                chat_id,
                "សូមប្រើ៖\n\n"
                "/send @username\n"
                "ឬ\n"
                "/send 0123456789"
            )

            return True

        target = parts[1].strip()

        customer_chat_id = find_customer(target)

        if not customer_chat_id:

            send_message(
                chat_id,

                "❌ រកមិនឃើញអតិថិជនទេ!\n\n"

                "សូមឱ្យអតិថិជនចូល Bot ហើយចុច /start ជាមុន។\n"

                "ប្រសិនបើស្វែងរកតាមលេខទូរស័ព្ទ "
                "សូមឱ្យអតិថិជនចែករំលែក Contact ផ្ទាល់ខ្លួន។"
            )

            return True

        with STATE_LOCK:
            PENDING_RECIPIENT = customer_chat_id

        send_message(
            chat_id,

            "✅ បានជ្រើសរើសអតិថិជនរួចហើយ!\n\n"

            "ឥឡូវនេះ អ្នកអាចផ្ញើសារ ឬឯកសារបាន។\n\n"

            "/done — បញ្ចប់\n"
            "/cancel — បោះបង់"
        )

        return True

    # ADMIN DONE / CANCEL
    if command in ("/done", "/cancel"):

        with STATE_LOCK:

            had_recipient = PENDING_RECIPIENT is not None

            PENDING_RECIPIENT = None

        if had_recipient:

            if command == "/done":

                send_message(chat_id, "✅ បានបញ្ចប់ការផ្ញើរួចហើយ!")

            else:

                send_message(chat_id, "ការផ្ញើត្រូវបានបោះបង់។")

        else:

            send_message(
                chat_id,
                "មិនមានការផ្ញើដែលកំពុងដំណើរការទេ។"
            )

        return True

    # ADMIN CUSTOMERS
    if command == "/customers":

        with STATE_LOCK:
            count = len(CUSTOMERS)

        send_message(
            chat_id,

            f"👥 ចំនួនអតិថិជនបច្ចុប្បន្ន៖ {count}\n\n"

            "ទិន្នន័យរក្សាទុកក្នុង RAM ប៉ុណ្ណោះ។\n"
            "ពេល Restart Bot ទិន្នន័យនឹងបាត់។"
        )

        return True

    return False


# =========================================================
# 9. FORWARD ADMIN MESSAGE
# =========================================================

def forward_admin_message(admin_chat_id, message):

    with STATE_LOCK:
        recipient = PENDING_RECIPIENT

    if not recipient:
        return False

    if "message_id" not in message:

        send_message(
            admin_chat_id,
            "⚠️ មិនអាចបញ្ជូនសារប្រភេទនេះបានទេ។"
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

            "❌ បញ្ជូនមិនបានទេ!\n\n"

            "សូមពិនិត្យមើលថា អតិថិជនបាន Block Bot "
            "ឬអត់។"
        )

    return True


# =========================================================
# 10. CUSTOMER START
# =========================================================

def handle_customer_start(chat_id):

    contact_button = {

        "keyboard": [
            [
                {
                    "text": "📱 ចែករំលែកលេខទូរស័ព្ទ",
                    "request_contact": True
                }
            ]
        ],

        "resize_keyboard": True,
        "one_time_keyboard": True
    }

    send_message(
        chat_id,

        "🇰🇭 សួស្តី! សូមស្វាគមន៍មកកាន់ Bot។\n\n"

        "ដើម្បីឱ្យ Admin អាចស្វែងរកអ្នកតាមលេខទូរស័ព្ទ "
        "សូមចុចប៊ូតុងខាងក្រោម។\n\n"

        "អ្នកក៏អាចប្រើ Username របស់អ្នកបានដែរ។",

        reply_markup=contact_button
    )


# =========================================================
# 11. CUSTOMER CONTACT
# =========================================================

def handle_customer_contact(chat_id, user_id, message):

    contact = message.get("contact") or {}

    if contact.get("user_id") == user_id:

        send_message(
            chat_id,

            "✅ បានទទួលលេខទូរស័ព្ទរបស់អ្នកហើយ!\n\n"
            "អរគុណសម្រាប់ការចែករំលែក។",

            reply_markup={
                "remove_keyboard": True
            }
        )

    else:

        send_message(
            chat_id,

            "សូមចែករំលែក Contact ផ្ទាល់ខ្លួនរបស់អ្នក "
            "ដោយប្រើប៊ូតុងខាងលើ។"
        )


# =========================================================
# 12. FLASK ROUTES
# =========================================================

@app.get("/")
def home():

    return "PRIVATE TELEGRAM BOT IS RUNNING", 200


@app.get("/health")
def health():

    return {
        "status": "ok",
        "bot": "running"
    }, 200


@app.post("/webhook")
def webhook():

    # -----------------------------------------------------
    # VERIFY TELEGRAM SECRET
    # -----------------------------------------------------

    if WEBHOOK_SECRET:

        received_secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token",
            ""
        )

        if not hmac.compare_digest(
            received_secret,
            WEBHOOK_SECRET
        ):

            logger.error("WEBHOOK SECRET DOES NOT MATCH")

            abort(403)

    # -----------------------------------------------------
    # READ TELEGRAM UPDATE
    # -----------------------------------------------------

    update = request.get_json(silent=True)

    if not isinstance(update, dict):

        logger.warning("Invalid Telegram update")

        return "OK", 200

    logger.info(
        "WEBHOOK RECEIVED: update_id=%s",
        update.get("update_id")
    )

    message = update.get("message")

    if not isinstance(message, dict):

        logger.info("Update has no normal message")

        return "OK", 200

    sender = message.get("from") or {}
    chat = message.get("chat") or {}

    chat_id = chat.get("id")
    user_id = sender.get("id")

    text = message.get("text", "")

    if not chat_id or not user_id:

        logger.warning("Missing chat_id or user_id")

        return "OK", 200

    if chat.get("type") != "private":

        logger.info("Ignoring non-private chat")

        return "OK", 200

    logger.info(
        "MESSAGE FROM user_id=%s chat_id=%s text=%s",
        user_id,
        chat_id,
        text[:100] if text else "[NON-TEXT MESSAGE]"
    )

    # -----------------------------------------------------
    # ADMIN
    # -----------------------------------------------------

    if user_id == ADMIN_ID:

        logger.info("ADMIN MESSAGE RECEIVED")

        if text and handle_admin_command(chat_id, text):

            return "OK", 200

        if forward_admin_message(chat_id, message):

            return "OK", 200

        send_message(
            chat_id,
            "សូមប្រើ /start ដើម្បីមើលរបៀបប្រើ Bot។"
        )

        return "OK", 200

    # -----------------------------------------------------
    # CUSTOMER
    # -----------------------------------------------------

    logger.info("CUSTOMER MESSAGE RECEIVED")

    remember_customer(message)

    command = get_command(text)

    # CUSTOMER START
    if command == "/start":

        logger.info("CUSTOMER START COMMAND")

        handle_customer_start(chat_id)

        return "OK", 200

    # CUSTOMER CONTACT
    if "contact" in message:

        logger.info("CUSTOMER CONTACT RECEIVED")

        handle_customer_contact(
            chat_id,
            user_id,
            message
        )

        return "OK", 200

    return "OK", 200


# =========================================================
# 13. AUTOMATIC WEBHOOK REGISTRATION
# =========================================================

def register_webhook():

    if not WEBHOOK_URL:

        logger.warning(
            "WEBHOOK_URL is empty. Skipping webhook registration."
        )

        return

    # Accept either the base URL or complete webhook URL.
    if WEBHOOK_URL.endswith("/webhook"):

        webhook_endpoint = WEBHOOK_URL

    else:

        webhook_endpoint = WEBHOOK_URL + "/webhook"

    payload = {
        "url": webhook_endpoint,
        "allowed_updates": ["message"],
        "drop_pending_updates": False
    }

    if WEBHOOK_SECRET:

        payload["secret_token"] = WEBHOOK_SECRET

    logger.info(
        "Registering Telegram webhook: %s",
        webhook_endpoint
    )

    result = telegram_request(
        "setWebhook",
        payload
    )

    if result is not None:

        logger.info("WEBHOOK REGISTERED SUCCESSFULLY")

    else:

        logger.error("WEBHOOK REGISTRATION FAILED")


# =========================================================
# 14. REGISTER WHEN GUNICORN IMPORTS THIS FILE
# =========================================================

register_webhook()


# =========================================================
# 15. LOCAL DEVELOPMENT
# =========================================================

if __name__ == "__main__":

    logger.info("Starting Telegram Bot locally...")

    app.run(
        host="0.0.0.0",
        port=PORT,
        debug=False
    )
