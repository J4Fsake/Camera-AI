"""Typed server settings, read from environment variables and ``CameraServer/.env``.

Relative paths are resolved against ``BASE_DIR`` (the ``CameraServer/`` folder), never against the
current working directory, so the server can be started from anywhere
(``uvicorn app.main:app --app-dir CameraServer``).

Legacy key names from the first ``.env`` layout (``VITE_SUPABASE_*``, ``gmail``, ``app_password``)
are still accepted so existing ``.env`` files keep working.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# CameraServer/ (this file is CameraServer/app/core/config.py)
BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # ---- Supabase (control plane) ----
    supabase_url: str = Field(
        validation_alias=AliasChoices("SUPABASE_URL", "VITE_SUPABASE_URL"),
    )
    # Anon key for now; P0-4 switches the backend to a service-role key.
    supabase_key: str = Field(
        validation_alias=AliasChoices("SUPABASE_KEY", "VITE_SUPABASE_PUBLISHABLE_KEY"),
    )

    # ---- Storage (data plane) ----
    recordings_path: Path = Field(
        default=Path("storage/recordings"),
        validation_alias=AliasChoices("RECORDINGS_PATH"),
    )
    saved_images_path: Path = Field(
        default=Path("storage/saved_images"),
        validation_alias=AliasChoices("SAVED_IMAGES_PATH"),
    )
    known_faces_path: Path = Field(
        default=Path("storage/known_faces"),
        validation_alias=AliasChoices("KNOWN_FACES_PATH"),
    )
    known_face_embeddings_path: Path = Field(
        default=Path("storage/known_face_embeddings"),
        validation_alias=AliasChoices("KNOWN_FACE_EMBEDDINGS_PATH"),
    )

    # ---- Models ----
    yolo_model_path: Path = Field(
        default=Path("app/models/Yolo/best.onnx"),
        validation_alias=AliasChoices("YOLO_MODEL_PATH"),
    )

    # ---- Notification sender accounts ----
    gmail_user: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("GMAIL_USER", "gmail"),
    )
    gmail_app_password: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("GMAIL_APP_PASSWORD", "app_password"),
    )
    telegram_bot_token: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_BOT_TOKEN"),
    )

    # ---- Observability ----
    # Bearer token required by GET /metrics. Empty = open (dev). Until P0-4 gives real auth, set it
    # or firewall the port when the server is reachable from outside.
    metrics_token: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("METRICS_TOKEN"),
    )

    # ---- HTTP / logging ----
    # Comma-separated list, e.g. "http://localhost:8080,https://dash.example.com".
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default=["*"],
        validation_alias=AliasChoices("CORS_ORIGINS"),
    )
    log_level: Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"] = Field(
        default="INFO",
        validation_alias=AliasChoices("LOG_LEVEL"),
    )

    @field_validator(
        "recordings_path",
        "saved_images_path",
        "known_faces_path",
        "known_face_embeddings_path",
        "yolo_model_path",
    )
    @classmethod
    def _resolve_against_base_dir(cls, value: Path) -> Path:
        value = value.expanduser()
        if not value.is_absolute():
            value = BASE_DIR / value
        return value.resolve()

    @field_validator("supabase_url", "supabase_key")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("gmail_user", "gmail_app_password", "telegram_bot_token", "metrics_token")
    @classmethod
    def _blank_to_none(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value):
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, value):
        return value.upper() if isinstance(value, str) else value


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

# ------------------------------------------------------------------
# Legacy module-level names (str), kept so existing imports keep working.
# New code should use `settings` instead.
# ------------------------------------------------------------------
SUPABASE_URL = settings.supabase_url
SUPABASE_KEY = settings.supabase_key

RECORDINGS_PATH = str(settings.recordings_path)
SAVED_IMAGES_PATH = str(settings.saved_images_path)
KNOWN_FACES_PATH = str(settings.known_faces_path)
KNOWN_FACE_EMBEDDINGS_PATH = str(settings.known_face_embeddings_path)

GMAIL = settings.gmail_user
APP_PASSWORD = settings.gmail_app_password
TELEGRAM_BOT_TOKEN = settings.telegram_bot_token
