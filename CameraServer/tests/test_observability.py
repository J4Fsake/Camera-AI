"""Health probes, request-id middleware and the JSON log format."""

import io
import json
import logging

from fastapi.testclient import TestClient

from app.core import health
from app.core.logging import JsonFormatter, _ContextFilter, log_context


def _client():
    from app.main import app

    return TestClient(app)


def test_healthz_ok():
    with _client() as client:
        r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_readyz_ready(monkeypatch):
    monkeypatch.setattr(health, "check_supabase", lambda: {"ok": True})
    monkeypatch.setattr(health, "check_model_file", lambda: {"ok": True})
    with _client() as client:
        r = client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready" and body["checks"]["recorders"]["count"] == 0


def test_readyz_not_ready_when_supabase_down(monkeypatch):
    monkeypatch.setattr(health, "check_supabase", lambda: {"ok": False, "error": "timeout"})
    monkeypatch.setattr(health, "check_model_file", lambda: {"ok": True})
    with _client() as client:
        r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["status"] == "not_ready"
    assert r.json()["checks"]["supabase"]["error"] == "timeout"


def test_request_id_generated_and_echoed():
    with _client() as client:
        generated = client.get("/healthz").headers["x-request-id"]
        echoed = client.get("/healthz", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"]
        replaced = client.get("/healthz", headers={"X-Request-ID": "has space"}).headers["x-request-id"]
    assert len(generated) == 32
    assert echoed == "abc-123"
    assert replaced != "has space"


def test_json_log_format_with_context():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(_ContextFilter())
    handler.setFormatter(JsonFormatter())
    log = logging.getLogger("test.json")
    log.propagate = False
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        with log_context(camera_id="cam-1", request_id="r-1"):
            log.info("hello %s", "world")
        log.info("no context")
    finally:
        log.removeHandler(handler)
    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert first["msg"] == "hello world" and first["level"] == "INFO" and first["logger"] == "test.json"
    assert first["camera_id"] == "cam-1" and first["request_id"] == "r-1" and "ts" in first
    assert "camera_id" not in second
