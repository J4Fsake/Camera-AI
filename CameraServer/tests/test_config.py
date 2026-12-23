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


# ---- which .env file is read (one file for the whole repo) ----

def _layout(monkeypatch, tmp_path, *, root: bool, legacy: bool):
    import app.core.config as config

    root_file, legacy_file = tmp_path / "repo.env", tmp_path / "CameraServer.env"
    if root:
        root_file.write_text("VITE_SUPABASE_URL=http://root\nVITE_SUPABASE_PUBLISHABLE_KEY=k\n", encoding="utf-8")
    if legacy:
        legacy_file.write_text("SUPABASE_URL=http://legacy\nSUPABASE_KEY=k\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT_ENV_FILE", root_file)
    monkeypatch.setattr(config, "LEGACY_ENV_FILE", legacy_file)
    monkeypatch.delenv("CAMERA_AI_ENV_FILE", raising=False)
    return config, root_file, legacy_file


def test_env_file_prefers_repo_root_and_ignores_the_old_one(monkeypatch, tmp_path):
    config, root_file, legacy_file = _layout(monkeypatch, tmp_path, root=True, legacy=True)
    assert config.resolve_env_file() == root_file
    for k in ("SUPABASE_URL", "SUPABASE_KEY", "VITE_SUPABASE_URL", "VITE_SUPABASE_PUBLISHABLE_KEY"):
        monkeypatch.delenv(k, raising=False)
    s = Settings(_env_file=config.resolve_env_file())
    assert s.supabase_url == "http://root"   # the website's VITE_ keys are the server's too


def test_env_file_falls_back_to_the_old_location(monkeypatch, tmp_path):
    config, _, legacy_file = _layout(monkeypatch, tmp_path, root=False, legacy=True)
    assert config.resolve_env_file() == legacy_file


def test_env_file_none_when_missing_or_disabled(monkeypatch, tmp_path):
    config, root_file, _ = _layout(monkeypatch, tmp_path, root=False, legacy=False)
    assert config.resolve_env_file() is None
    _layout(monkeypatch, tmp_path, root=True, legacy=False)
    monkeypatch.setenv("CAMERA_AI_ENV_FILE", "")
    assert config.resolve_env_file() is None
    monkeypatch.setenv("CAMERA_AI_ENV_FILE", str(tmp_path / "other.env"))
    assert config.resolve_env_file() == tmp_path / "other.env"


def test_env_file_note_mentions_ignored_old_file(monkeypatch, tmp_path):
    config, root_file, legacy_file = _layout(monkeypatch, tmp_path, root=True, legacy=True)
    monkeypatch.setattr(config, "ENV_FILE", root_file)
    assert "IGNORED" in config.env_file_note()
    monkeypatch.setattr(config, "ENV_FILE", None)
    assert "no .env file" in config.env_file_note()
