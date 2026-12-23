"""API smoke tests: the app must import and start without loading any model."""

from fastapi.testclient import TestClient


def test_app_starts_without_models():
    from app.main import app

    with TestClient(app) as client:
        assert app.state.camera_manager.all_camera_ids() == []
        assert client.get("/openapi.json").status_code == 200
    # Heavy detectors must not be instantiated at import/startup.
    assert app.state.face_embedding_service._detector is None
    assert app.state.face_embedding_service._recognizer is None


def test_auth_video_unknown_camera(monkeypatch):
    from app.api import auth_routes
    from app.main import app

    class Resp:
        data = None

    monkeypatch.setattr(auth_routes.CameraRepository, "get_camera_by_id", staticmethod(lambda cid: Resp()))
    with TestClient(app) as client:
        r = client.post("/auth_video", json={"camera_id": "nope", "password": "x"})
    assert r.status_code == 404


def test_auth_video_wrong_and_right_password(monkeypatch):
    from app.api import auth_routes
    from app.main import app

    class Resp:
        data = {"password": "stored-hash"}

    monkeypatch.setattr(auth_routes.CameraRepository, "get_camera_by_id", staticmethod(lambda cid: Resp()))
    monkeypatch.setattr(auth_routes.Helper, "verify_password", staticmethod(lambda p, h: p == "secret"))
    with TestClient(app) as client:
        assert client.post("/auth_video", json={"camera_id": "c", "password": "bad"}).status_code == 401
        ok = client.post("/auth_video", json={"camera_id": "c", "password": "secret"})
    assert ok.status_code == 200
    assert ok.json()["stream_url"].startswith("/video_stream?token=")
