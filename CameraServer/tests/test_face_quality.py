"""P3-2: face quality signals (size / sharpness / yaw) and their gate in FaceWorker (no real models)."""

import cv2
import numpy as np

from app.ai.recognizers import face_quality
from app.ai.recognizers.face_engine import DetectedFace
from app.ai.recognizers.face_gallery import FaceGallery
from app.services.face_worker import FaceJob, FaceWorker

FRONTAL = np.array([[30, 40], [70, 40], [50, 55], [35, 75], [65, 75]], np.float32)
TURNED = np.array([[30, 40], [70, 40], [66, 55], [35, 75], [65, 75]], np.float32)  # nose shifted 16 px = 0.4 eye distances


def _textured(side=100, seed=0):
    return np.random.default_rng(seed).integers(0, 256, (side, side, 3), dtype=np.uint8)


def test_sharpness_drops_with_blur_and_ignores_face_size():
    sharp = _textured()
    blurred = cv2.GaussianBlur(sharp, (0, 0), 3)
    box = (0.0, 0.0, 100.0, 100.0)
    assert face_quality.sharpness(sharp, box) > 10 * face_quality.sharpness(blurred, box)
    # A flat image has no edges at all.
    assert face_quality.sharpness(np.full((100, 100, 3), 128, np.uint8), box) == 0.0
    # The box is clipped to the image and a degenerate box does not raise.
    assert face_quality.sharpness(sharp, (-20.0, -20.0, 500.0, 500.0)) > 0
    assert face_quality.sharpness(sharp, (10.0, 10.0, 10.5, 10.5)) == 0.0


def test_yaw_ratio_frontal_vs_turned():
    assert face_quality.yaw_ratio(FRONTAL) == 0.0
    assert abs(face_quality.yaw_ratio(TURNED) - 0.4) < 1e-6
    assert face_quality.yaw_ratio(np.zeros((5, 2))) == float("inf")  # eyes on top of each other


def test_assess_collects_all_three_signals():
    q = face_quality.assess(_textured(), (10.0, 20.0, 90.0, 100.0), TURNED)
    assert q.size_px == 80.0 and q.sharpness > 0 and abs(q.yaw_ratio - 0.4) < 1e-6


class _Engine:
    def __init__(self, landmarks):
        self.landmarks = landmarks

    def detect_largest(self, image):
        return DetectedFace((0.0, 0.0, 100.0, 100.0), self.landmarks, 0.99)

    def embed(self, image, landmarks):
        v = np.zeros(8, np.float32)
        v[0] = 1.0
        return v


def _status(worker, image):
    gallery = FaceGallery.from_mapping({"a": [np.eye(8, dtype=np.float32)[0]]})
    return worker.process(FaceJob("cam", 1, image, 0.0, gallery, lambda j, r: None)).status


def test_worker_rejects_blurry_and_turned_faces_but_not_when_off():
    sharp = _textured()
    blurred = cv2.GaussianBlur(sharp, (0, 0), 3)
    gate = FaceWorker(_Engine(FRONTAL), min_sharpness=500.0)
    assert _status(gate, sharp) == "match"
    assert _status(gate, blurred) == "no_face"  # a rejected crop is a missing vote, never "unknown"
    assert _status(FaceWorker(_Engine(FRONTAL)), blurred) == "match"  # default: gates off

    pose = FaceWorker(_Engine(TURNED), max_yaw=0.3)
    assert _status(pose, sharp) == "no_face"
    assert _status(FaceWorker(_Engine(TURNED), max_yaw=0.5), sharp) == "match"
    assert _status(FaceWorker(_Engine(TURNED)), sharp) == "match"


# ---------------------------------------------------------------- gallery strategies
DIM = 16


def _unit(rng, n=None):
    v = rng.standard_normal((n, DIM) if n else DIM).astype(np.float32)
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _reference(person_embs, q, strategy):
    """Plain-python definition of the three strategies."""
    sims = np.array([float(np.dot(e, q)) for e in person_embs])
    if strategy == "max":
        return sims.max()
    if strategy == "top2":
        return np.sort(sims)[-2:].mean()
    c = np.mean(person_embs, axis=0)
    return float(np.dot(c / np.linalg.norm(c), q))


def test_gallery_strategies_match_reference_definition():
    rng = np.random.default_rng(3)
    people = {"a": list(_unit(rng, 3)), "b": list(_unit(rng, 1)), "c": list(_unit(rng, 4))}
    gallery = FaceGallery.from_mapping(people)
    q = _unit(rng)
    for strategy in ("max", "mean", "top2"):
        got = gallery.person_scores(q, strategy)
        for i, name in enumerate(gallery.names):
            assert abs(float(got[i]) - _reference(people[name], q, strategy)) < 1e-5, (strategy, name)
        best = gallery.match(q, strategy)
        assert best.name == gallery.names[int(np.argmax(got))] and abs(best.score - float(got.max())) < 1e-6


def test_gallery_default_strategy_is_max_and_unknown_strategy_raises():
    rng = np.random.default_rng(4)
    gallery = FaceGallery.from_mapping({"a": list(_unit(rng, 2)), "b": list(_unit(rng, 2))})
    q = _unit(rng)
    assert gallery.match(q) == gallery.match(q, "max")
    try:
        gallery.person_scores(q, "median")
    except ValueError as exc:
        assert "median" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_mean_strategy_can_change_the_winner():
    """A lookalike photo of someone else makes ``max`` pick them; the centroid of the real person wins."""
    e = np.eye(DIM, dtype=np.float32)
    lookalike = (0.9 * e[2] + 0.436 * e[6]).astype(np.float32)  # a's one odd photo, close to the query
    b_photos = [0.7 * e[2] + 0.7 * e[4], 0.7 * e[2] - 0.7 * e[4], 0.8 * e[2] + 0.6 * e[5]]
    gallery = FaceGallery.from_mapping({"a": [e[0], e[1], lookalike], "b": b_photos})
    q = e[2]
    assert gallery.match(q, "max").name == "a"  # 0.9 vs 0.8
    assert gallery.match(q, "mean").name == "b"


def test_worker_uses_configured_gallery_strategy():
    e = np.eye(8, dtype=np.float32)
    gallery = FaceGallery.from_mapping({"a": [e[0], e[1]]})
    img = _textured()
    # embed() returns e[0] -> max score 1.0, mean score cos(e0, (e0+e1)/sqrt2) = 0.707
    mean_worker = FaceWorker(_Engine(FRONTAL), threshold=0.9, gallery_strategy="mean")
    max_worker = FaceWorker(_Engine(FRONTAL), threshold=0.9)
    job = FaceJob("cam", 1, img, 0.0, gallery, lambda j, r: None)
    assert max_worker.process(job).status == "match"
    assert mean_worker.process(job).status == "unknown"
