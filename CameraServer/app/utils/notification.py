import logging
import os

import requests
import yagmail

logger = logging.getLogger(__name__)


class Notification:
    def __init__(self,
                 gmail_user=None, gmail_app_password=None,
                 twilio_sid=None, twilio_token=None, twilio_from=None,
                 telegram_token=None):

        # ---------------- Gmail ----------------
        self.gmail_user = gmail_user
        self.gmail_app_password = gmail_app_password
        if gmail_user and gmail_app_password:
            self.yag = yagmail.SMTP(gmail_user, gmail_app_password)
        else:
            self.yag = None

        # ---------------- Twilio ----------------
        self.twilio_sid = twilio_sid
        self.twilio_token = twilio_token
        self.twilio_from = twilio_from
        if twilio_sid and twilio_token:
            # Optional dependency (not in requirements.txt): only needed when SMS is configured.
            from twilio.rest import Client
            self.twilio_client = Client(twilio_sid, twilio_token)
        else:
            self.twilio_client = None

        # ---------------- Telegram ----------------
        self.telegram_token = telegram_token
        self.telegram_base = f"https://api.telegram.org/bot{telegram_token}" if telegram_token else None

    # ================= Gmail =================
    def send_email_text(self, to_list, subject, body):
        if not self.yag:
            raise RuntimeError("Gmail not configured")
        for to in to_list:
            self.yag.send(to=to, subject=subject, contents=body)
            logger.info("Email sent to %s", to)

    def send_email_image(self, to_list, subject, body, image_path):
        if not self.yag:
            raise RuntimeError("Gmail not configured")
        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found: {image_path}")
        for to in to_list:
            self.yag.send(to=to, subject=subject, contents=[body, image_path])
            logger.info("Email with image sent to %s", to)

    # ================= Twilio SMS =================
    def send_sms_text(self, to_list, body):
        if not self.twilio_client:
            raise RuntimeError("Twilio not configured")
        for to in to_list:
            message = self.twilio_client.messages.create(
                body=body,
                from_=self.twilio_from,
                to=to
            )
            logger.info("SMS sent to %s, SID: %s", to, message.sid)

    def send_sms_image(self, to_list, body, media_url):
        """
        Twilio chỉ gửi ảnh qua URL public
        """
        if not self.twilio_client:
            raise RuntimeError("Twilio not configured")
        for to in to_list:
            message = self.twilio_client.messages.create(
                body=body,
                from_=self.twilio_from,
                to=to,
                media_url=[media_url]
            )
            logger.info("SMS with image sent to %s, SID: %s", to, message.sid)

    # ================= Telegram =================
    def send_telegram_text(self, chat_id_list, body):
        if not self.telegram_token:
            raise RuntimeError("Telegram not configured")
        for chat_id in chat_id_list:
            url = f"{self.telegram_base}/sendMessage"
            payload = {"chat_id": chat_id, "text": body}
            r = requests.post(url, data=payload)
            if r.status_code == 200:
                logger.info("Telegram message sent to %s", chat_id)
            else:
                logger.error("Telegram message failed to %s: %s", chat_id, r.text)

    def send_telegram_image(self, chat_id_list, image_path, caption=None):
        if not self.telegram_token:
            raise RuntimeError("Telegram not configured")
        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found: {image_path}")
        for chat_id in chat_id_list:
            url = f"{self.telegram_base}/sendPhoto"
            files = {"photo": open(image_path, "rb")}
            data = {"chat_id": chat_id, "caption": caption or ""}
            r = requests.post(url, files=files, data=data)
            files["photo"].close()
            if r.status_code == 200:
                logger.info("Telegram image sent to %s", chat_id)
            else:
                logger.error("Telegram image failed to %s: %s", chat_id, r.text)

