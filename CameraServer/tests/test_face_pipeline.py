"""P1-4: shared FaceEngine, matrix FaceGallery, async FaceWorker and per-track voting (no real models)."""

import threading
import time

import numpy as np
import pytest
from prometheus_client import REGISTRY

from app.ai.recognizers.face_engine import DetectedFace, FaceEngine, get_face_engine, set_face_engine
from app.ai.recognizers.face_gallery import FaceGallery
from app.ai.trackers.track import Track
from app.services.face_worker import (
    PENDING_LABEL,
    UNKNOWN,
    FaceJob,
    FaceResult,
    FaceWorker,
    IdentityPolicy,
    TrackIdentity,
)

DIM = 16


def _unit(rng, n=None):
    v = rng.standard_normal((n, DIM) if n else DIM).astype(np.float32)
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _old_brute_force(known, query, threshold):
    """The matching loop of the removed ``FaceRecognizer.recognize_face_in_bbox``."""
    best_name, best_score = "Unknown", -1.0
    for name, emb_list in known.items():
        for known_emb in emb_list:
            score = float(np.dot(query, known_emb))
            if score > best_score:
                best_score, best_name = score, name
    if best_score < threshold:
        return None
    return {"name": best_name, "score": round(best_score, 3)}


def _new_match(gallery, query, threshold):
    m = gallery.match(query)
    if m is None or m.score < threshold:
        return None
    return {"name": m.name, "score": round(m.score, 3)}


# ======================================================================
# FaceGallery
# ======================================================================
def test_gallery_match_equals_old_brute_force():
    rng = np.random.default_rng(0)
    known = {f"p{i}": list(_unit(rng, rng.integers(1, 5))) for i in range(12)}
    gallery = FaceGallery.from_mapping(known)
    assert len(gallery) == 12 and gallery.size == sum(len(v) for v in known.values())

    queries = list(_unit(rng, 300))
    # Queries close to a stored embedding, so matches above the threshold are exercised too.
    for embs in known.values():
        q = embs[0] + 0.3 * _unit(rng)
        queries.append(q / np.linalg.norm(q))
    for q in queries:
        for threshold in (-1.0, 0.0, 0.5):
            old, new = _old_brute_force(known, q, threshold), _new_match(gallery, q, threshold)
            if old is None or new is None:
                assert old == new
            else:
                assert old["name"] == new["name"]
                assert old["score"] == pytest.approx(new["score"], abs=1e-3)


def test_gallery_ties_resolve_like_old_loop():
    e = np.zeros(DIM, np.float32)
    e[0] = 1.0
    known = {"first": [e], "second": [e.copy()]}
    assert _new_match(FaceGallery.from_mapping(known), e, 0.5)["name"] == "first"
    assert _old_brute_force(known, e, 0.5)["name"] == "first"


def test_gallery_person_scores_take_max_per_person():
    rng = np.random.default_rng(1)
    known = {"a": list(_unit(rng, 3)), "b": list(_unit(rng, 2))}
    g = FaceGallery.from_mapping(known)
    q = _unit(rng)
    expected = [max(float(np.dot(q, e)) for e in known[n]) for n in ("a", "b")]
    np.testing.assert_allclose(g.person_scores(q), expected, atol=1e-5)
    # (1, D) queries, as ArcFace returns them, are accepted
    np.testing.assert_allclose(g.person_scores(q[None, :]), expected, atol=1e-5)


def test_gallery_is_immutable_and_replace_builds_new():
    rng = np.random.default_rng(2)
    g = FaceGallery.from_mapping({"a": list(_unit(rng, 2))})
    with pytest.raises(AttributeError):
        g.names = ("x",)
    with pytest.raises(ValueError):
        g.matrix[0, 0] = 5.0

    g2 = g.replace_person("b", list(_unit(rng, 3)))
    assert g.names == ("a",) and g2.names == ("a", "b") and g2.size == 5
    g3 = g2.replace_person("a", [])
    assert g3.names == ("b",) and g3.size == 3
    assert g3.replace_person("b", []).is_empty


def test_gallery_empty_and_invalid_rows():
    assert FaceGallery.empty().match(np.ones(512, np.float32)) is None
    rng = np.random.default_rng(3)
    good = _unit(rng)
    g = FaceGallery.from_mapping({"a": [good, np.zeros(DIM, np.float32), np.ones(DIM + 1)], "b": []})
    assert g.names == ("a",) and g.size == 1
    with pytest.raises(ValueError):
        g.match(np.ones(DIM + 3, np.float32))


def test_gallery_swap_during_concurrent_match_is_safe():
    """Matchers read ``holder.gallery`` once per query while another thread keeps swapping it."""
    rng = np.random.default_rng(4)
    galleries = [
        FaceGallery.from_mapping({f"g{k}_{i}": list(_unit(rng, 3)) for i in range(k + 1)}) for k in range(4)
    ]

    class Holder:
        gallery = galleries[0]

    holder, stop, errors = Holder(), threading.Event(), []
    queries = _unit(rng, 64)

    def matcher():
        i = 0
        while not stop.is_set():
            g = holder.gallery  # what FaceJob captures at submit time
            try:
                m = g.match(queries[i % len(queries)])
                assert m.name in g.names
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)
            i += 1

    def swapper():
        i = 0
        while not stop.is_set():
            holder.gallery = galleries[i % len(galleries)]
            i += 1

    threads = [threading.Thread(target=matcher) for _ in range(4)] + [threading.Thread(target=swapper)]
    for t in threads:
        t.start()
    time.sleep(0.5)
    stop.set()
    for t in threads:
        t.join(5)
    assert not errors


# ======================================================================
# FaceEngine
# ======================================================================
def test_face_engine_is_lazy_and_loads_once_under_concurrency():
    calls = {"det": 0, "emb": 0}

    def det_factory():
        calls["det"] += 1
        time.sleep(0.05)
        return object()

    def emb_factory():
        calls["emb"] += 1
        return object()

    engine = FaceEngine(det_factory, emb_factory)
    assert not engine.loaded and calls == {"det": 0, "emb": 0}
    threads = [threading.Thread(target=engine.warmup) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == {"det": 1, "emb": 1} and engine.load_count == 1 and engine.loaded


def test_face_engine_singleton_is_shared_and_injectable():
    from app.services.face_embedding_service import FaceEmbeddingService

    try:
        fake = FaceEngine(object, object)
        set_face_engine(fake)
        assert get_face_engine() is fake
        assert FaceEmbeddingService().engine is fake
        assert FaceWorker().engine is fake
    finally:
        set_face_engine(None)
    assert get_face_engine() is not fake


# ======================================================================
# FaceWorker
# ======================================================================
class FakeEngine:
    """detect_largest/embed without models: the crop's first pixel row encodes the embedding."""

    def __init__(self, block: threading.Event | None = None, face=True, score=0.9, size=50):
        self.block, self.face, self.score, self.size = block, face, score, size
        self.calls = 0

    def detect_largest(self, image):
        self.calls += 1
        if self.block is not None:
            self.block.wait(5)
        if not self.face:
            return None
        return DetectedFace((0.0, 0.0, float(self.size), float(self.size)), np.zeros((5, 2), np.float32), self.score)

    def embed(self, image, landmarks):
        v = image[0, :DIM, 0].astype(np.float32)
        return v / np.linalg.norm(v)


def _crop_for(vec):
    crop = np.zeros((60, 60, 3), np.float32)
    crop[0, :DIM, 0] = vec
    return crop


def _dropped(camera):
    return REGISTRY.get_sample_value("face_dropped_total", {"camera": camera}) or 0.0


def test_worker_matches_against_submitted_gallery():
    rng = np.random.default_rng(5)
    a, b = _unit(rng), _unit(rng)
    gallery = FaceGallery.from_mapping({"alice": [a], "bob": [b]})
    worker = FaceWorker(FakeEngine(), threshold=0.5)
    job = lambda vec: FaceJob("cam", 1, _crop_for(vec), 0.0, gallery, lambda j, r: None)  # noqa: E731

    assert worker.process(job(a)) == FaceResult("match", "alice", 1.0)
    far = _unit(rng)
    far = far - np.dot(far, a) * a - np.dot(far, b) * b  # orthogonal to both
    res = worker.process(job(far / np.linalg.norm(far)))
    assert res.status == "unknown" and res.name is None


def test_worker_quality_filter_and_errors():
    g = FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]})
    crop = _crop_for(np.eye(DIM, dtype=np.float32)[0])
    job = FaceJob("cam", 1, crop, 0.0, g, lambda j, r: None)
    assert FaceWorker(FakeEngine(face=False)).process(job).status == "no_face"
    assert FaceWorker(FakeEngine(score=0.3), min_det_score=0.5).process(job).status == "no_face"
    assert FaceWorker(FakeEngine(size=10), min_face_px=16).process(job).status == "no_face"

    class Broken(FakeEngine):
        def embed(self, image, landmarks):
            raise RuntimeError("boom")

    assert FaceWorker(Broken()).process(job).status == "error"


def test_worker_queue_full_drops_and_counts_without_blocking():
    block = threading.Event()
    engine = FakeEngine(block=block)
    worker = FaceWorker(engine, workers=1, queue_size=1)
    results = []
    g = FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]})
    crop = _crop_for(np.eye(DIM, dtype=np.float32)[0])
    make = lambda tid: FaceJob("cam-drop", tid, crop, 0.0, g, lambda j, r: results.append((j.track_id, r)))  # noqa: E731
    before = _dropped("cam-drop")
    try:
        assert worker.submit(make(1))
        deadline = time.monotonic() + 2
        while engine.calls == 0 and time.monotonic() < deadline:  # job 1 is now inside the "model"
            time.sleep(0.01)
        assert worker.submit(make(2))  # fills the queue

        t0 = time.perf_counter()
        accepted = [worker.submit(make(3 + i)) for i in range(20)]
        elapsed = time.perf_counter() - t0
        assert not any(accepted)
        assert _dropped("cam-drop") - before == 20
        assert elapsed < 0.1  # submit never waits for the (blocked) models

        block.set()
        deadline = time.monotonic() + 2
        while len(results) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sorted(t for t, _ in results) == [1, 2]
        assert all(r.status == "match" for _, r in results)
    finally:
        block.set()
        worker.stop()


def test_worker_stop_is_clean_and_idempotent():
    worker = FaceWorker(FakeEngine(), workers=2)
    worker.start()
    threads = list(worker._threads)
    worker.stop()
    worker.stop()
    assert all(not t.is_alive() for t in threads)
    g = FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]})
    job = FaceJob("cam-stopped", 1, _crop_for(np.eye(DIM, dtype=np.float32)[0]), 0.0, g, lambda j, r: None)
    assert not worker.submit(job) and worker._threads == []  # shutdown: no silent restart
    worker.start()
    assert worker.submit(job)
    worker.stop()


# ======================================================================
# Voting policy
# ======================================================================
def _feed(policy, st, results, now=0.0):
    for r in results:
        policy.mark_submitted(st, now)
        policy.add_result(st, r, now)
    return st


M = lambda name, s=0.8: FaceResult("match", name, s)  # noqa: E731
U = FaceResult("unknown", None, 0.2)
NF = FaceResult("no_face")


@pytest.mark.parametrize("results, expected", [
    ([M("a"), M("a")], "a"),
    ([M("a"), U, M("a")], "a"),
    ([M("a"), M("b"), M("a")], "a"),
    ([U, M("a"), M("a")], "a"),
    ([M("a")], None),
    ([M("a"), M("b"), U], None),
    ([U, U, U], None),
    ([M("a"), NF, NF, M("a")], "a"),  # no-face results are not votes
    ([M("a"), M("b"), U, M("b")], "b"),  # window slides: last three are b, U, b
    ([M("a"), U, U, M("a")], None),  # only 1 "a" among the last three
])
def test_voting_two_of_three(results, expected):
    st = _feed(IdentityPolicy(max_attempts=99), TrackIdentity(), results)
    assert (st.confirmed or {}).get("name") == expected


def test_confirmed_identity_is_sticky_and_scores_max_of_agreeing_votes():
    policy = IdentityPolicy(max_attempts=99)
    st = _feed(policy, TrackIdentity(), [M("a", 0.6), M("b", 0.9), M("a", 0.7)])
    assert st.confirmed == {"name": "a", "score": 0.7}
    _feed(policy, st, [M("b"), M("b"), M("b")])
    assert st.confirmed["name"] == "a"
    assert not policy.should_submit(st, 100.0)


def test_labels_and_event_identity():
    policy = IdentityPolicy(max_attempts=4)
    st = TrackIdentity()
    assert policy.label(st) == PENDING_LABEL
    assert policy.identity(st) == {"name": UNKNOWN, "score": 0.0}
    _feed(policy, st, [U, U, U])
    assert policy.label(st) == UNKNOWN
    st2 = _feed(policy, TrackIdentity(), [M("a"), M("a")])
    assert policy.label(st2) == "a" and policy.identity(st2)["name"] == "a"


def test_submit_schedule_burst_then_backoff_then_give_up():
    policy = IdentityPolicy(max_attempts=5, retry_interval=2.0)
    st = TrackIdentity()
    assert policy.should_submit(st, 0.0)
    policy.mark_submitted(st, 0.0)
    assert not policy.should_submit(st, 0.1)  # one job in flight per track
    policy.add_result(st, U, 0.2)
    assert policy.should_submit(st, 0.3)  # burst while filling the first window
    _feed(policy, st, [U, U], now=0.4)
    assert len(st.votes) == 3 and not policy.should_submit(st, 1.0)  # window full, no consensus: back off
    assert policy.should_submit(st, 2.5)

    st_nf = TrackIdentity()
    _feed(policy, st_nf, [NF], now=0.0)
    assert not policy.should_submit(st_nf, 1.0) and policy.should_submit(st_nf, 2.1)  # no face: back off

    _feed(policy, st, [U, U], now=3.0)
    assert st.attempts == 5 and not policy.should_submit(st, 100.0)  # max attempts: stays Unknown
    assert policy.label(st) == UNKNOWN


def test_dropped_submit_does_not_count_and_lost_result_times_out():
    policy = IdentityPolicy(max_attempts=3, pending_timeout=5.0)
    st = TrackIdentity()
    policy.mark_submitted(st, 0.0)
    policy.mark_dropped(st)
    assert st.attempts == 0 and policy.should_submit(st, 0.0)
    policy.mark_submitted(st, 0.0)
    assert not policy.should_submit(st, 4.0) and policy.should_submit(st, 5.1)


# ======================================================================
# StreamRecorder face section (no models, no Supabase: built without __init__)
# ======================================================================
class RecordingWorker:
    def __init__(self, accept=True):
        self.jobs, self.accept = [], accept

    def submit(self, job):
        self.jobs.append(job)
        return self.accept


def _recorder(worker, gallery):
    from app.services.streamming_service import StreamRecorder

    r = StreamRecorder.__new__(StreamRecorder)
    r.camera_id = "cam"
    r.face_worker = worker
    r.face_policy = IdentityPolicy(max_attempts=10, retry_interval=2.0)
    r.face_min_box_px = 40
    r._face_lock = threading.Lock()
    r.gallery = gallery
    r._face_tracks = {}
    r._face_generation = 0
    r.identity_timeout = 1.0
    r.state_lock = threading.Lock()
    r.person_detection_enabled = True
    r.face_recognition_enabled = True
    return r


FRAME = np.zeros((360, 640, 3), np.uint8)
TRACK = Track(track_id=7, bbox=(100, 50, 200, 300), conf=0.9, cls=0)


def test_recorder_submits_copied_crop_and_applies_votes():
    worker = RecordingWorker()
    g = FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]})
    r = _recorder(worker, g)
    frame = FRAME.copy()

    labelled = r._face_step(frame, [TRACK], True, True)
    assert labelled == [(TRACK, f"{PENDING_LABEL} | ID:7")]
    (job,) = worker.jobs
    assert job.crop.shape == (250, 100, 3) and job.gallery is g
    frame[:] = 255  # drawing on the frame afterwards must not change the queued crop
    assert job.crop.max() == 0

    assert r._face_step(frame, [TRACK], True, True) and len(worker.jobs) == 1  # still pending
    job.on_result(job, M("a"))
    r._face_step(frame, [TRACK], True, True)
    worker.jobs[-1].on_result(worker.jobs[-1], M("a"))
    assert r._face_step(frame, [TRACK], True, False) == [(TRACK, "a | ID:7")]


def test_recorder_discards_stale_results_after_gallery_swap_and_for_gone_tracks():
    worker = RecordingWorker()
    old = FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]})
    r = _recorder(worker, old)
    r._face_step(FRAME, [TRACK], True, True)
    stale = worker.jobs[-1]

    class FRS:
        def get_gallery(self, camera_id):
            return FaceGallery.from_mapping({"b": [np.eye(DIM, dtype=np.float32)[1]]})

    r.face_recognition_service = FRS()
    r.update_embeddings()  # atomic swap + identity reset, no model reload
    assert r.gallery.names == ("b",) and r._face_tracks == {}

    r._face_step(FRAME, [TRACK], True, True)
    fresh = worker.jobs[-1]
    assert fresh.gallery is r.gallery and fresh.token != stale.token
    stale.on_result(stale, M("a"))
    stale.on_result(stale, M("a"))
    assert r._face_tracks[7].confirmed is None and r._face_tracks[7].votes == type(r._face_tracks[7].votes)()

    # Track disappears (> identity_timeout): its late result is ignored, nothing is recreated.
    r._face_tracks[7].last_seen -= 5
    r._face_step(FRAME, [], True, True)
    assert 7 not in r._face_tracks
    fresh.on_result(fresh, M("b"))
    assert 7 not in r._face_tracks


def test_recorder_drop_empty_gallery_and_fr_off():
    worker = RecordingWorker(accept=False)
    g = FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]})
    r = _recorder(worker, g)
    r._face_step(FRAME, [TRACK], True, True)
    assert r._face_tracks[7].attempts == 0 and r._face_tracks[7].pending_since is None  # dropped

    r2 = _recorder(RecordingWorker(), FaceGallery.empty())
    assert r2._face_step(FRAME, [TRACK], True, True) == [(TRACK, "Unknown | ID:7")]
    assert r2.face_worker.jobs == []
    assert r2._face_step(FRAME, [TRACK], False, True) == [(TRACK, "FR-OFF | ID:7")]

    small = Track(track_id=8, bbox=(0, 0, 30, 30), conf=0.9, cls=0)
    assert r2._face_step(FRAME, [small], True, True) == []


def test_recorder_disabling_face_recognition_resets_identities():
    worker = RecordingWorker()
    r = _recorder(worker, FaceGallery.from_mapping({"a": [np.eye(DIM, dtype=np.float32)[0]]}))
    r._face_step(FRAME, [TRACK], True, True)
    job = worker.jobs[-1]
    r.set_face_recognition(False)
    assert r._face_tracks == {} and r.face_recognition_enabled is False
    job.on_result(job, M("a"))  # in-flight result from before the reset
    assert r._face_tracks == {}
    r.set_person_detection(False)
    assert r._face_generation == 2


# ======================================================================
# Embedding service + recognition service share the engine and build galleries
# ======================================================================
def test_embedding_and_gallery_services_with_shared_engine(tmp_path, monkeypatch):
    import cv2

    from app.services import face_embedding_service as fes
    from app.services import face_recognition_service as frs

    faces, embs = tmp_path / "faces", tmp_path / "embs"
    monkeypatch.setattr(fes, "KNOWN_FACES_PATH", str(faces))
    monkeypatch.setattr(fes, "KNOWN_FACE_EMBEDDINGS_PATH", str(embs))
    monkeypatch.setattr(frs, "KNOWN_FACE_EMBEDDINGS_PATH", str(embs))

    class PixelEngine(FakeEngine):
        def embed(self, image, landmarks):
            v = np.zeros(DIM, np.float32)
            v[int(image[0, 0, 0]) % DIM] = 1.0
            return v

    person = faces / "cam" / "alice"
    person.mkdir(parents=True)
    for i, px in enumerate((3, 5)):
        cv2.imwrite(str(person / f"img{i}.png"), np.full((60, 60, 3), px, np.uint8))

    emb_service = fes.FaceEmbeddingService(PixelEngine())
    rec_service = frs.FaceRecognitionService(emb_service)
    emb_service.embedding("cam", "alice")
    assert np.load(embs / "cam" / "alice" / "img0.npy").shape == (DIM,)

    g = rec_service.load_embeddings("cam")
    assert g.names == ("alice",) and g.size == 2
    assert rec_service.get_gallery("cam") is g

    (person / "img1.png").unlink()
    (embs / "cam" / "alice" / "img1.npy").unlink()  # BUG-13: the service itself does not remove it
    g2 = rec_service.reload_one_person_embedding("cam", "alice")
    assert g2.size == 1 and g.size == 2  # the old gallery object is untouched
    assert rec_service.get_gallery("other").is_empty
