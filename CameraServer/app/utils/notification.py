import yagmail
from twilio.rest import Client
import requests
import os

class Notification:
    def __init__(self, verbose,
                 gmail_user=None, gmail_app_password=None,
                 twilio_sid=None, twilio_token=None, twilio_from=None,
                 telegram_token=None):
        
        self.verbose = verbose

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

            if self.verbose:
                print(f"[INFO] Email sent to {to}")

    def send_email_image(self, to_list, subject, body, image_path):
        if not self.yag:
            raise RuntimeError("Gmail not configured")
        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found: {image_path}")
        for to in to_list:
            self.yag.send(to=to, subject=subject, contents=[body, image_path])

            if self.verbose:
                print(f"[INFO] Email with image sent to {to}")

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

            if self.verbose:
                print(f"[INFO] SMS sent to {to}, SID: {message.sid}")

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

            if self.verbose:
                print(f"[INFO] SMS with image sent to {to}, SID: {message.sid}")

    # ================= Telegram =================
    def send_telegram_text(self, chat_id_list, body):
        if not self.telegram_token:
            raise RuntimeError("Telegram not configured")
        for chat_id in chat_id_list:
            url = f"{self.telegram_base}/sendMessage"
            payload = {"chat_id": chat_id, "text": body}
            r = requests.post(url, data=payload)

            if self.verbose:
                if r.status_code == 200:
                    print(f"[INFO] Telegram message sent to {chat_id}")
                else:
                    print(f"[ERROR] Telegram message failed to {chat_id}: {r.text}")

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

            if self.verbose:
                if r.status_code == 200:
                    print(f"[INFO] Telegram image sent to {chat_id}")
                else:
                    print(f"[ERROR] Telegram image failed to {chat_id}: {r.text}")
