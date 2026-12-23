import pytest
from pydantic import ValidationError

from app.core.config import BASE_DIR, Settings


def make(monkeypatch, **env):
    for k in ("SUPABASE_URL", "SUPABASE_KEY", "VITE_SUPABASE_URL", "VITE_SUPABASE_PUBLISHABLE_KEY", "LOG_LEVEL", "CORS_ORIGINS", "RECORDINGS_PATH", "GMAIL_USER", "gmail"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


def test_defaults_resolve_against_base_dir(monkeypatch):
    s = make(monkeypatch, SUPABASE_URL="http://x", SUPABASE_KEY="k")
    assert s.recordings_path == (BASE_DIR / "storage/recordings").resolve()
    assert s.cors_origins == ["*"]
    assert s.log_level == "INFO"


def test_legacy_names_and_parsing(monkeypatch):
    s = make(
        monkeypatch,
        VITE_SUPABASE_URL="http://x",
        VITE_SUPABASE_PUBLISHABLE_KEY="k",
        CORS_ORIGINS="http://a, http://b ,",
        LOG_LEVEL="debug",
        GMAIL_USER="  ",
    )
    assert s.supabase_url == "http://x"
    assert s.cors_origins == ["http://a", "http://b"]
    assert s.log_level == "DEBUG"
    assert s.gmail_user is None


def test_missing_required_raises(monkeypatch):
    with pytest.raises(ValidationError):
        make(monkeypatch)
