"""Path-safety tests (P0-3): safe_join, the validators and the storage routes."""

import io
import os
import zipfile

import cv2
import numpy as np
import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import image_routes, video_routes
from auth_helpers import USER_A, bearer, fake_access, install_hs256_verifier
from app.core.storage import (
    InvalidPathError,
    safe_join,
    validate_album_name,
    validate_camera_id,
    validate_day,
    validate_image_name,
    validate_video_filename,
)

CAM = "3f2a1c4e-9b7d-4e2a-8c1f-0a1b2c3d4e5f"

TRAVERSAL = [
    "..",
    "../",
    "../etc",
    "..\\",
    "..\\Windows",
    "a/../../b",
    "C:\\Windows",
    "C:/Windows",
    "C:",
    "/etc/passwd",
    "\\\\server\\share",
    "%2e%2e",
    "%2e%2e%2f",
    "x\x00y",
    "",
]


# ---------------------------------------------------------------- safe_join

def test_safe_join_inside(tmp_path):
    assert safe_join(tmp_path, CAM, "2025-01-10") == (tmp_path / CAM / "2025-01-10").resolve()


@pytest.mark.parametrize(
    "part", ["..", "../", "../x", "..\\x", "a/../../x", "C:\\Windows", "C:/Windows", "C:x",
             "/etc/passwd", "\\etc", "\\\\server\\share", "", "a\x00b"],
)
def test_safe_join_rejects(tmp_path, part):
    with pytest.raises(InvalidPathError):
        safe_join(tmp_path / "root", part)


def test_safe_join_rejects_base_itself(tmp_path):
    with pytest.raises(InvalidPathError):
        safe_join(tmp_path, ".")
    with pytest.raises(InvalidPathError):
        safe_join(tmp_path, "a", "..")


def test_safe_join_allows_dotdot_that_stays_inside(tmp_path):
    assert safe_join(tmp_path, "a", "..", "b") == (tmp_path / "b").resolve()


def test_safe_join_rejects_symlink_escape(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    with pytest.raises(InvalidPathError):
        safe_join(root, "link", "x")


# ---------------------------------------------------------------- validators

def test_validate_camera_id():
    assert validate_camera_id(CAM) == CAM
    assert validate_camera_id(CAM.upper()) == CAM.upper()


@pytest.mark.parametrize(
    "value",
    TRAVERSAL + [
        "camera1",
        CAM[:-1],
        CAM + "0",
        CAM.replace("-", ""),
        "{" + CAM + "}",
        "urn:uuid:" + CAM,
        CAM + "\n",
        CAM + "/..",
        "../" + CAM,
    ],
)
def test_validate_camera_id_rejects(value):
    with pytest.raises(InvalidPathError):
        validate_camera_id(value)


def test_validate_day():
    assert validate_day("2025-01-10") == "2025-01-10"


@pytest.mark.parametrize(
    "value",
    TRAVERSAL + ["2025-1-10", "2025/01/10", "20250110", "2025-01-10\n", "2025-01-10/..",
                 "../2025-01-10", "２０２５-01-10", "2025-01-1a"],
)
def test_validate_day_rejects(value):
    with pytest.raises(InvalidPathError):
        validate_day(value)


def test_validate_video_filename():
    assert validate_video_filename("record_123456.mp4") == "record_123456.mp4"


@pytest.mark.parametrize(
    "value",
    TRAVERSAL + ["record_12345.mp4", "record_123456.avi", "meta.json", "record_123456.mp4\n",
                 "../record_123456.mp4", "2025-01-10/record_123456.mp4"],
)
def test_validate_video_filename_rejects(value):
    with pytest.raises(InvalidPathError):
        validate_video_filename(value)


@pytest.mark.parametrize("value", ["123456.jpg", "a b-c_d.JPEG", "IMG_01 (1).png", "ảnh.jpg"])
def test_validate_image_name(value):
    assert validate_image_name(value) == value


@pytest.mark.parametrize(
    "value",
    TRAVERSAL + ["a.gif", "a.jpg.exe", "../a.jpg", "..\\a.jpg", "a/b.jpg", "a\\b.jpg",
                 "C:\\a.jpg", "..jpg", ".hidden.jpg", "a.jpg\n", "x" * 300 + ".jpg"],
)
def test_validate_image_name_rejects(value):
    with pytest.raises(InvalidPathError):
        validate_image_name(value)


@pytest.mark.parametrize("value", ["Nguyễn Văn A", "bob", "a-b_c.d", "x" * 64, "李雷"])
def test_validate_album_name(value):
    assert validate_album_name(value) == value


@pytest.mark.parametrize(
    "value",
    TRAVERSAL + ["x" * 65, "a/b", "a\\b", "a..b", " bob", "bob ", "bob.", ".bob", "CON",
                 "nul.txt", "a:b", "a*b", "bob\n"],
)
def test_validate_album_name_rejects(value):
    with pytest.raises(InvalidPathError):
        validate_album_name(value)


# ---------------------------------------------------------------- routes

class _FakeEmbeddingService:
    def __init__(self):
        self.calls = []

    def embedding(self, camera_id, person_name):
        self.calls.append((camera_id, person_name))


class _FakeRecognitionService:
    def reload_one_person_embedding(self, camera_id, person_name):
        pass


class _FakeRecorder:
    def update_embeddings(self):
        pass


class _FakeCameraManager:
    def get_or_create(self, camera_id):
        return _FakeRecorder()


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root = tmp_path / "storage"
    paths = {
        "recordings": root / "recordings",
        "images": root / "saved_images",
        "faces": root / "known_faces",
    }
    for p in paths.values():
        p.mkdir(parents=True)
    sentinel = tmp_path / "sentinel"
    sentinel.mkdir()
    (sentinel / "keep.jpg").write_bytes(b"x")
    monkeypatch.setattr(video_routes, "RECORDINGS_PATH", str(paths["recordings"]))
    monkeypatch.setattr(image_routes, "SAVED_IMAGES_PATH", str(paths["images"]))
    monkeypatch.setattr(image_routes, "KNOWN_FACES_PATH", str(paths["faces"]))
    paths["sentinel"] = sentinel
    return paths


@pytest.fixture
def client(storage):
    app = FastAPI()
    app.include_router(video_routes.router)
    app.include_router(image_routes.router)
    app.state.face_embedding_service = _FakeEmbeddingService()
    app.state.face_recognition_service = _FakeRecognitionService()
    app.state.camera_manager = _FakeCameraManager()
    # Authenticated as the owner of CAM, so these tests exercise path safety, not auth.
    install_hs256_verifier()
    app.state.camera_access = fake_access(owners={CAM: USER_A})
    return TestClient(app, headers=bearer(USER_A))


def _jpeg_bytes():
    ok, buf = cv2.imencode(".jpg", np.zeros((8, 8, 3), np.uint8))
    assert ok
    return buf.tobytes()


def _sentinel_rel(storage, base_key):
    return os.path.relpath(storage["sentinel"], storage[base_key])


@pytest.mark.parametrize("payload", [
    lambda s: {"camera_id": CAM, "day": "../../../sentinel"},
    lambda s: {"camera_id": "../../sentinel", "day": "2025-01-10"},
    lambda s: {"camera_id": CAM, "day": str(s["sentinel"])},
    lambda s: {"camera_id": str(s["sentinel"]), "day": "2025-01-10"},
    lambda s: {"camera_id": None, "day": "../../sentinel"},
])
def test_videos_delete_traversal(client, storage, payload):
    r = client.post("/videos/delete", json=payload(storage))
    assert r.status_code == 400
    assert (storage["sentinel"] / "keep.jpg").exists()


def test_videos_flow(client, storage):
    day_dir = storage["recordings"] / CAM / "2025-01-10"
    day_dir.mkdir(parents=True)
    (day_dir / "record_101010.mp4").write_bytes(b"0123456789")
    (day_dir / "meta.json").write_text(
        '[{"start": "10:10:10", "end": "10:20:00", "file": "record_101010.mp4"},'
        ' {"start": "10:20:00", "end": null, "file": "record_102000.mp4"}]'
    )

    assert client.post("/video_days", json={"camera_id": CAM}).json() == {"days": ["2025-01-10"]}
    detail = client.post("/video_day_detail", json={"camera_id": CAM, "day": "2025-01-10"}).json()
    assert [s["file"] for s in detail["segments"]] == ["record_101010.mp4"]

    r = client.get("/play_video", params={"camera_id": CAM, "filename": "2025-01-10/record_101010.mp4"})
    assert r.status_code == 200 and r.content == b"0123456789"
    r = client.get(
        "/play_video",
        params={"camera_id": CAM, "filename": "2025-01-10/record_101010.mp4"},
        headers={"Range": "bytes=2-4"},
    )
    assert r.status_code == 206 and r.content == b"234"

    assert client.post("/videos/delete", json={"camera_id": CAM, "day": "2025-01-10"}).status_code == 200
    assert not day_dir.exists()
    assert client.post("/videos/delete", json={"camera_id": CAM, "day": "2025-01-10"}).status_code == 404


@pytest.mark.parametrize("filename", [
    "../../../sentinel/keep.jpg",
    "2025-01-10/../../../sentinel/keep.jpg",
    "2025-01-10\\..\\..\\meta.json",
    "2025-01-10/meta.json",
    "record_101010.mp4",
    "C:\\Windows\\win.ini",
    "/etc/passwd",
])
def test_play_video_traversal(client, filename):
    assert client.get("/play_video", params={"camera_id": CAM, "filename": filename}).status_code == 400


def test_video_list_endpoints_reject_bad_camera(client):
    assert client.post("/video_days", json={"camera_id": "../.."}).status_code == 400
    r = client.post("/video_day_detail", json={"camera_id": CAM, "day": "../../x"})
    assert r.status_code == 400


def test_images_flow(client, storage):
    day_dir = storage["images"] / CAM / "2025-01-10"
    day_dir.mkdir(parents=True)
    (day_dir / "101010.jpg").write_bytes(_jpeg_bytes())

    assert client.post("/image_days", json={"camera_id": CAM}).json() == {"days": ["2025-01-10"]}

    r = client.get(f"/get_images/{CAM}/2025-01-10")
    assert r.status_code == 200
    assert zipfile.ZipFile(io.BytesIO(r.content)).namelist() == ["101010.jpg"]
    # Zips are per-request temp files: nothing is cached next to the data.
    assert sorted(p.name for p in (storage["images"] / CAM).iterdir()) == ["2025-01-10"]

    assert client.get(f"/get_images/{CAM}/2025-01-11").status_code == 404
    assert client.get("/get_images/camera1/2025-01-10").status_code == 400
    assert client.get(f"/get_images/{CAM}/%2e%2e").status_code in (400, 404)

    body = {"camera_id": CAM, "day": "2025-01-10", "image_name": "101010.jpg"}
    assert client.post("/images/delete", json=body).status_code == 200
    assert not (day_dir / "101010.jpg").exists()


@pytest.mark.parametrize("body", [
    {"camera_id": CAM, "day": "2025-01-10", "image_name": "../../../../sentinel/keep.jpg"},
    {"camera_id": CAM, "day": "../../../sentinel", "image_name": "keep.jpg"},
    {"camera_id": "../../sentinel", "day": "2025-01-10", "image_name": "keep.jpg"},
])
def test_images_delete_traversal(client, storage, body):
    assert client.post("/images/delete", json=body).status_code == 400
    assert (storage["sentinel"] / "keep.jpg").exists()


def test_known_faces_flow(client, storage):
    files = [
        ("files", ("../../../evil.jpg", _jpeg_bytes(), "image/jpeg")),
        ("files", ("evil.jpg", _jpeg_bytes(), "text/plain")),
    ]
    r = client.post("/known_faces/upload", data={"camera_id": CAM, "album_name": "Nguyễn Văn A"},
                    files=files)
    assert r.status_code == 200, r.text
    album = storage["faces"] / CAM / "Nguyễn Văn A"
    names = sorted(p.name for p in album.iterdir())
    assert len(names) == 2 and names[0] == "evil.jpg" and names[1].startswith("evil_")
    assert not (storage["faces"].parent.parent / "evil.jpg").exists()

    assert client.post("/known_faces/albums", json={"camera_id": CAM}).json() == {"albums": ["Nguyễn Văn A"]}

    r = client.get(f"/known_faces/images/{CAM}/Nguyễn Văn A")
    assert r.status_code == 200
    assert sorted(zipfile.ZipFile(io.BytesIO(r.content)).namelist()) == names

    body = {"camera_id": CAM, "album_name": "Nguyễn Văn A", "image_name": names[0]}
    assert client.post("/known_faces/delete", json=body).status_code == 200
    assert not (album / names[0]).exists()


@pytest.mark.parametrize("album", ["../../../sentinel", "..", "a/b", "CON", "x" * 65])
def test_known_faces_upload_rejects_bad_album(client, storage, album):
    files = [("files", ("a.jpg", _jpeg_bytes(), "image/jpeg"))]
    r = client.post("/known_faces/upload", data={"camera_id": CAM, "album_name": album}, files=files)
    assert r.status_code == 400
    assert sorted(p.name for p in storage["sentinel"].iterdir()) == ["keep.jpg"]


def test_known_faces_upload_rejects_non_images_and_big_files(client, storage, monkeypatch):
    data = {"camera_id": CAM, "album_name": "bob"}
    fake = [("files", ("a.jpg", b"\xff\xd8\xffnot really a jpeg", "image/jpeg"))]
    assert client.post("/known_faces/upload", data=data, files=fake).status_code == 400

    monkeypatch.setattr(image_routes, "MAX_UPLOAD_BYTES", 10)
    big = [("files", ("a.jpg", _jpeg_bytes(), "image/jpeg"))]
    assert client.post("/known_faces/upload", data=data, files=big).status_code == 413

    monkeypatch.setattr(image_routes, "MAX_UPLOAD_FILES", 1)
    many = [("files", ("a.jpg", b"x", "image/jpeg")), ("files", ("b.jpg", b"x", "image/jpeg"))]
    assert client.post("/known_faces/upload", data=data, files=many).status_code == 400

    assert not (storage["faces"] / CAM / "bob").exists()


@pytest.mark.parametrize("body", [
    {"camera_id": CAM, "album_name": "bob", "image_name": "../../../../sentinel/keep.jpg"},
    {"camera_id": CAM, "album_name": "../../../sentinel", "image_name": "keep.jpg"},
    {"camera_id": CAM, "album_name": "..", "image_name": "keep.jpg"},
])
def test_known_faces_delete_traversal(client, storage, body):
    assert client.post("/known_faces/delete", json=body).status_code == 400
    assert (storage["sentinel"] / "keep.jpg").exists()


def test_known_faces_zip_traversal(client):
    assert client.get(f"/known_faces/images/{CAM}/..").status_code in (400, 404)
    assert client.get(f"/known_faces/images/{CAM}/a..b").status_code == 400
    assert client.get("/known_faces/images/not-a-uuid/bob").status_code == 400
