import sys
import os
from pathlib import Path


# CameraServer/ — paths below do not depend on the current working directory.
BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.append(str(BASE_DIR))


from app.utils.notification import GmailSender, TelegramSender
from dotenv import load_dotenv
from app.core.config import ENV_FILE, GMAIL, APP_PASSWORD, TELEGRAM_BOT_TOKEN

# TEST_* keys are not server settings; load them from the same .env file the server reads.
if ENV_FILE is not None:
    load_dotenv(ENV_FILE)

# Recipients come from .env so personal addresses/chat ids are not committed.
TEST_TELEGRAM_CHAT_ID = os.getenv("TEST_TELEGRAM_CHAT_ID")
TEST_EMAIL = os.getenv("TEST_EMAIL")
TEST_IMAGE = str(BASE_DIR / "scripts" / "manual" / "test_images" / "test.png")

# Sends REAL messages (one attempt each, no retry). The server itself goes through
# app/services/notification_service.py, which adds retries and notify_status.
if TEST_TELEGRAM_CHAT_ID:
    telegram = TelegramSender(TELEGRAM_BOT_TOKEN)
    telegram.send(TEST_TELEGRAM_CHAT_ID, "Test", "Hello")
    telegram.send(TEST_TELEGRAM_CHAT_ID, "Test", "Hello", TEST_IMAGE)
else:
    print("TEST_TELEGRAM_CHAT_ID not set, skipping Telegram test")

if TEST_EMAIL:
    gmail = GmailSender(GMAIL, APP_PASSWORD)
    gmail.send(TEST_EMAIL, "Test", "Hello")
    gmail.send(TEST_EMAIL, "Test", "Hello", TEST_IMAGE)
    gmail.close()
else:
    print("TEST_EMAIL not set, skipping email test")
