"""Test setup: dummy settings so importing ``app.*`` never needs a real .env or network."""

import os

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
