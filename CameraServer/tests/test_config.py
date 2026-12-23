import pytest
from pydantic import ValidationError

from app.core.config import BASE_DIR, Settings


def make(monkeypatch, **env):
    for k in ("SUPABASE_URL", "SUPABASE_KEY", "VITE_SUPABASE_URL", "VITE_SUPABASE_PUBLISHABLE_KEY", "LOG_LEVEL", "CORS_ORIGINS", "RECORDINGS_PATH", "GMAIL_USER", "gmail",
              "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_JWT_SECRET", "STREAM_TOKEN_SECRET", "SUPABASE_JWT_ISSUER"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


def test_defaults_resolve_against_base_dir(monkeypatch):
    s = make(monkeypatch, SUPABASE_URL="http://x", SUPABASE_KEY="k")
    assert s.recordings_path == (BASE_DIR / "storage/recordings").resolve()
    assert s.cors_origins == ["http://localhost:8080"]
    assert s.log_level == "INFO"
    # Auth defaults derived from SUPABASE_URL; no service key → anon key fallback.
    assert s.jwt_issuer == "http://x/auth/v1"
    assert s.jwks_url == "http://x/auth/v1/.well-known/jwks.json"
    assert s.backend_supabase_key == "k"
    assert s.stream_token_ttl_seconds == 60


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


def test_service_role_key_and_secrets(monkeypatch):
    s = make(monkeypatch, SUPABASE_URL="http://x/", SUPABASE_KEY="anon", SUPABASE_SERVICE_ROLE_KEY="service",
             SUPABASE_JWT_SECRET=" ", STREAM_TOKEN_SECRET="s" * 32)
    assert s.backend_supabase_key == "service"
    assert s.supabase_jwt_secret is None
    assert s.jwt_issuer == "http://x/auth/v1"


def test_stream_token_secret_rules(monkeypatch):
    with pytest.raises(ValidationError):
        make(monkeypatch, SUPABASE_URL="http://x", SUPABASE_KEY="k", STREAM_TOKEN_SECRET="short")
    with pytest.raises(ValidationError):
        make(monkeypatch, SUPABASE_URL="http://x", SUPABASE_KEY="k",
             STREAM_TOKEN_SECRET="s" * 40, SUPABASE_JWT_SECRET="s" * 40)
