import os
from dotenv import load_dotenv

load_dotenv()

# Supabase
SUPABASE_URL = os.getenv("VITE_SUPABASE_URL")
SUPABASE_KEY = os.getenv("VITE_SUPABASE_PUBLISHABLE_KEY")

# File paths
RECORDINGS_PATH = os.getenv("RECORDINGS_PATH")
SAVED_IMAGES_PATH = os.getenv("SAVED_IMAGES_PATH")
KNOWN_FACES_PATH = os.getenv("KNOWN_FACES_PATH")
KNOWN_FACE_EMBEDDINGS_PATH = os.getenv("KNOWN_FACE_EMBEDDINGS_PATH")

# Notification accounts
GMAIL = os.getenv("gmail")
APP_PASSWORD = os.getenv("app_password")
TELEGRAM_BOT_TOKEN = os.getenv("telegram_bot_token")