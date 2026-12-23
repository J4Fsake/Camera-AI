"""API smoke tests: the app must import and start without loading any model."""

from fastapi.testclient import TestClient


def test_app_starts_without_models():
    from app.main import app

    with TestClient(app) as client:
        assert app.state.camera_manager.all_camera_ids() == []
        assert client.get("/openapi.json").status_code == 200
    # Heavy detectors must not be instantiated at import/startup.
    from app.ai.recognizers.face_engine import get_face_engine

    assert app.state.face_embedding_service.engine is get_face_engine()
    assert not get_face_engine().loaded
