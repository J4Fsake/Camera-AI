import sys
import os
from pathlib import Path


# CameraServer/ — paths below do not depend on the current working directory.
BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.append(str(BASE_DIR))


from app.utils.notification import Notification
from dotenv import load_dotenv
from app.core.config import GMAIL, APP_PASSWORD, TELEGRAM_BOT_TOKEN

# TEST_* keys are not server settings; load them from CameraServer/.env explicitly.
load_dotenv(BASE_DIR / ".env")

# Recipients come from .env so personal addresses/chat ids are not committed.
TEST_TELEGRAM_CHAT_ID = os.getenv("TEST_TELEGRAM_CHAT_ID")
TEST_EMAIL = os.getenv("TEST_EMAIL")
TEST_IMAGE = str(BASE_DIR / "scripts" / "manual" / "test_images" / "test.png")


noti = Notification(
    gmail_user=GMAIL,
    gmail_app_password=APP_PASSWORD,
    telegram_token=TELEGRAM_BOT_TOKEN
)

if TEST_TELEGRAM_CHAT_ID:
    telegram_ids = [int(TEST_TELEGRAM_CHAT_ID)]
    noti.send_telegram_text(telegram_ids, "Hello")
    noti.send_telegram_image(telegram_ids, TEST_IMAGE, "Hello")
else:
    print("TEST_TELEGRAM_CHAT_ID not set, skipping Telegram test")

if TEST_EMAIL:
    gmails = [TEST_EMAIL]
    noti.send_email_text(gmails, "Test", "Hello")
    noti.send_email_image(gmails, "Test", "Hello", TEST_IMAGE)
else:
    print("TEST_EMAIL not set, skipping email test")
