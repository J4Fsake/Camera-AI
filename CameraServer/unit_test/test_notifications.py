import sys
import os


sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


from app.utils.notification import Notification
from app.core.config import GMAIL, APP_PASSWORD, TELEGRAM_BOT_TOKEN


noti = Notification(
    gmail_user=GMAIL,
    gmail_app_password=APP_PASSWORD,
    telegram_token=TELEGRAM_BOT_TOKEN
)

telegram_ids = [8239158665]
noti.send_telegram_text(telegram_ids, "Hello")
noti.send_telegram_image(telegram_ids, r"unit_test\test_images\test.png", "Hello")

gmails = ["hht.work.2507@gmail.com"]
noti.send_email_text(gmails, "Test", "Hello")
noti.send_email_image(gmails, "Test", "Hello", r"unit_test\test_images\test.png")




