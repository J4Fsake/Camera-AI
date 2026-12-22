import sys
import os


sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


from app.utils.notification import Notification
from app.core.config import GMAIL, APP_PASSWORD, TELEGRAM_BOT_TOKEN

# Recipients come from .env so personal addresses/chat ids are not committed.
TEST_TELEGRAM_CHAT_ID = os.getenv("TEST_TELEGRAM_CHAT_ID")
TEST_EMAIL = os.getenv("TEST_EMAIL")


noti = Notification(
    gmail_user=GMAIL,
    gmail_app_password=APP_PASSWORD,
    telegram_token=TELEGRAM_BOT_TOKEN
)

if TEST_TELEGRAM_CHAT_ID:
    telegram_ids = [int(TEST_TELEGRAM_CHAT_ID)]
    noti.send_telegram_text(telegram_ids, "Hello")
    noti.send_telegram_image(telegram_ids, r"unit_test\test_images\test.png", "Hello")
else:
    print("TEST_TELEGRAM_CHAT_ID not set, skipping Telegram test")

if TEST_EMAIL:
    gmails = [TEST_EMAIL]
    noti.send_email_text(gmails, "Test", "Hello")
    noti.send_email_image(gmails, "Test", "Hello", r"unit_test\test_images\test.png")
else:
    print("TEST_EMAIL not set, skipping email test")
