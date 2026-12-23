"""Test setup: dummy settings so importing ``app.*`` never needs a real .env or network."""

import os

# Never read a developer's real .env (it may set PIPELINE_MODE, REDIS_URL, …); before any app import.
os.environ["CAMERA_AI_ENV_FILE"] = ""
os.environ.setdefault("SUPABASE_URL", "http://localhost:54321")
os.environ.setdefault("SUPABASE_KEY", "test-key")
os.environ.setdefault("LOG_LEVEL", "WARNING")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_jwt_verifier():
    """Tests install their own verifier (tests/auth_helpers.py); never leak it to the next test."""
    yield
    from app.core.auth import set_verifier

    set_verifier(None)


def pytest_collection_modifyitems(config, items):
    """Skip `models` / `integration` tests unless explicitly selected with -m."""
    import pytest

    if config.getoption("-m"):
        return
    skip = pytest.mark.skip(reason="needs models/services; run with -m models or -m integration")
    for item in items:
        if "models" in item.keywords or "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _recordings_table_offline(monkeypatch):
    """P1-6: the video routes / SegmentWriter query the optional ``recordings`` table. Without this the
    dummy SUPABASE_URL makes each query wait for a refused connection; tests that need the table
    install their own fake repo (monkeypatch ``recording_catalog._default_repo``)."""
    from app.services import recording_catalog

    class _Offline:
        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise ConnectionError("recordings table not available in tests")
            return fail

    monkeypatch.setattr(recording_catalog, "_default_repo", lambda: _Offline())
    monkeypatch.setattr(recording_catalog, "_submit_background", lambda fn: fn())
