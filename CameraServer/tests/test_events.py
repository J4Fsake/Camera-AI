"""P1-7: event dedupe, event sink, snapshots, notification retries, account cache, refresh endpoint.

Nothing here talks to Gmail, Telegram or Supabase: senders, repositories and loaders are fakes.
"""

import re
import smtplib
import threading
import time
from datetime import datetime, timezone

import numpy as np
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.services import file_service
from app.services.event_sink import EventDeduper, EventSink, IntrusionEvent, LocalEventSink, publish_event
from app.services.notification_accounts import NotificationAccountCache
from app.services.notification_service import NotificationService
from app.utils.notification import GmailSender, PermanentNotifyError, TelegramSender
from auth_helpers import USER_A, USER_B, bearer, install_hs256_verifier

CAM = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
ZONE = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


def metric(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make_event(track_id=1, identity=None, zone_ids=(ZONE,), zone_names=("gate",), camera_id=CAM):
    now = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
    return IntrusionEvent(
        camera_id=camera_id, user_id=USER_A, track_id=track_id, zone_ids=list(zone_ids),
        zone_names=list(zone_names), identity_name=identity, identity_score=0.8 if identity else 0.0,
        started_at=now, detected_at=now,
    )


class FakeSink(EventSink):
    def __init__(self, accept=True):
        self.accept = accept
        self.events = []

    def emit(self, event):
        if not self.accept:
            return False
        self.events.append(event)
        return True


# =============================================================== dedupe / publish

def test_dedupe_survives_track_id_changes():
    clock = Clock()
    deduper, sink = EventDeduper(30, clock), FakeSink()
    assert publish_event(make_event(track_id=1), deduper, sink) == "created"
    clock.t += 5
    # Same unknown person re-acquired under new track ids: no new event (BUG-7 spam)
    assert publish_event(make_event(track_id=2), deduper, sink) == "deduped"
    assert publish_event(make_event(track_id=99), deduper, sink) == "deduped"
    # Someone else (known identity) in the same zone: separate key
    assert publish_event(make_event(track_id=3, identity="Alice"), deduper, sink) == "created"
    # Same identity in another zone: separate key
    assert publish_event(make_event(track_id=4, zone_ids=("z2",), zone_names=("door",)), deduper, sink) == "created"
    clock.t += 30
    assert publish_event(make_event(track_id=5), deduper, sink) == "created"   # cooldown over
    assert [e.track_id for e in sink.events] == [1, 3, 4, 5]


def test_event_with_one_fresh_zone_is_emitted():
    clock = Clock()
    deduper, sink = EventDeduper(30, clock), FakeSink()
    publish_event(make_event(), deduper, sink)
    both = make_event(zone_ids=(ZONE, "z2"), zone_names=("gate", "door"))
    assert publish_event(both, deduper, sink) == "created"
    assert publish_event(make_event(zone_ids=("z2",), zone_names=("door",)), deduper, sink) == "deduped"


def test_deduper_memory_is_bounded():
    clock = Clock()
    deduper, sink = EventDeduper(10, clock), FakeSink()
    for i in range(2000):
        publish_event(make_event(identity=f"p{i}"), deduper, sink)
        clock.t += 1
    assert len(deduper) <= 300


def test_queue_full_counts_dropped_and_keeps_cooldown_free():
    clock = Clock()
    deduper = EventDeduper(30, clock)
    before = metric("events_dropped_total", camera=CAM)
    assert publish_event(make_event(), deduper, FakeSink(accept=False)) == "dropped"
    assert metric("events_dropped_total", camera=CAM) == before + 1
    # The dropped event did not start the cooldown: the next one goes through.
    assert publish_event(make_event(track_id=2), deduper, FakeSink()) == "created"


def test_frame_copied_only_when_emitted():
    clock = Clock()
    deduper, sink = EventDeduper(30, clock), FakeSink()
    frame = np.zeros((4, 4, 3), np.uint8)
    publish_event(make_event(), deduper, sink, frame=frame)
    frame[:] = 255                               # the worker draws on its frame afterwards
    assert sink.events[0].frame.max() == 0       # the event kept the raw copy
    dup = make_event(track_id=2)
    publish_event(dup, deduper, sink, frame=frame)
    assert dup.frame is None


def test_local_sink_emit_is_non_blocking_when_full():
    sink = LocalEventSink(CAM, notifier_factory=lambda stop_event: NotificationService({}, stop_event=stop_event),
                          accounts=NotificationAccountCache(lambda uid: []), repository=FakeRepo(),
                          snapshot_writer=lambda *a: ("x", "y"), maxsize=2)   # thread never started
    started = time.monotonic()
    results = [sink.emit(make_event(track_id=i)) for i in range(5)]
    assert results == [True, True, False, False, False]
    assert time.monotonic() - started < 0.1
    assert sink.queue_depth() == 2


def test_row_shape():
    e = make_event(zone_ids=(ZONE, "bench-zone"), zone_names=("gate", "bench"), identity="Bob")
    row = e.to_row()
    assert row["zone_ids"] == [ZONE]                        # non-UUID ids never reach the uuid[] column
    assert row["zone_names"] == ["gate", "bench"]
    assert row["identity_name"] == "Bob" and row["identity_score"] == pytest.approx(0.8)
    assert row["started_at"].startswith("2026-12-23T10:00:00")
    assert make_event().to_row()["identity_score"] is None
    subject, body = make_event().message()
    assert subject == "INTRUSION WARNING" and "Người lạ" in body and "gate" in body


# =============================================================== snapshots

def test_snapshot_names_unique_within_one_second(tmp_path, monkeypatch):
    monkeypatch.setattr(file_service, "SAVED_IMAGES_PATH", str(tmp_path))
    frame = np.zeros((8, 8, 3), np.uint8)
    when = datetime(2026, 12, 23, 10, 11, 12, 345000)
    p1, rel1 = file_service.FileLoader.save_snapshot(frame, CAM, "aaaaaaaa-1111-4111-8111-111111111111", when)
    p2, rel2 = file_service.FileLoader.save_snapshot(frame, CAM, "bbbbbbbb-2222-4222-8222-222222222222", when)
    assert p1 != p2
    assert rel1 == f"{CAM}/2026-12-23/101112_345_aaaaaaaa.jpg"
    assert re.fullmatch(r"\d{6}_\d{3}_[0-9a-f]{8}\.jpg", rel2.rsplit("/", 1)[1])
    assert len(list((tmp_path / CAM / "2026-12-23").iterdir())) == 2


# =============================================================== notification retries

class FlakySender:
    """Fails ``failures`` times with a transient error (network outage), then succeeds."""

    channel = "telegram"
    configured = True

    def __init__(self, failures=0, exc=None):
        self.failures = failures
        self.exc = exc or ConnectionError("network unreachable")
        self.calls = []
        self.closed = False

    def send(self, recipient, subject, body, image_path=None):
        self.calls.append(recipient)
        if len(self.calls) <= self.failures:
            raise self.exc

    def close(self):
        self.closed = True


def service(senders, attempts=5, sleeps=None, **kw):
    return NotificationService(senders, attempts=attempts, initial_wait=2, max_wait=10,
                               sleep=(sleeps.append if sleeps is not None else lambda s: None), **kw)


def test_retry_with_backoff_until_network_is_back():
    sleeps = []
    sender = FlakySender(failures=3)
    before_retry = metric("notifications_total", channel="telegram", status="retry")
    before_ok = metric("notifications_total", channel="telegram", status="ok")
    status = service({"telegram": sender}, sleeps=sleeps).notify(
        [{"type": "telegram", "value": "12345"}], "s", "b")
    assert status["telegram"] == {"status": "sent", "sent": 1, "failed": 0, "attempts": 4, "error": None}
    assert sleeps == [2, 4, 8]                                  # exponential backoff
    assert metric("notifications_total", channel="telegram", status="retry") == before_retry + 3
    assert metric("notifications_total", channel="telegram", status="ok") == before_ok + 1


def test_retries_are_bounded_and_error_recorded():
    sleeps = []
    sender = FlakySender(failures=100)
    before = metric("notifications_total", channel="telegram", status="error")
    status = service({"telegram": sender}, attempts=4, sleeps=sleeps).notify(
        [{"type": "telegram", "value": "1"}], "s", "b")
    assert status["telegram"]["status"] == "failed"
    assert status["telegram"]["attempts"] == 4 and "network unreachable" in status["telegram"]["error"]
    assert sleeps == [2, 4, 8]                                  # capped by max_wait=10 later on
    assert len(sender.calls) == 4
    assert metric("notifications_total", channel="telegram", status="error") == before + 1


def test_permanent_error_is_not_retried():
    sender = FlakySender(failures=100, exc=PermanentNotifyError("Telegram HTTP 400 chat not found"))
    status = service({"telegram": sender}).notify([{"type": "telegram", "value": "1"}], "s", "b")
    assert len(sender.calls) == 1
    assert status["telegram"]["status"] == "failed" and "chat not found" in status["telegram"]["error"]


def test_each_recipient_retried_on_its_own_and_partial_status():
    class PerRecipient(FlakySender):
        def send(self, recipient, subject, body, image_path=None):
            self.calls.append(recipient)
            if recipient == "bad":
                raise ConnectionError("down")

    sender = PerRecipient()
    status = service({"gmail": sender}, attempts=3).notify(
        [{"type": "gmail", "value": "ok@example.invalid"}, {"type": "gmail", "value": "bad"}], "s", "b")
    assert sender.calls.count("ok@example.invalid") == 1        # not re-sent because another one failed
    assert sender.calls.count("bad") == 3
    assert status["gmail"]["status"] == "partial" and status["gmail"]["sent"] == 1


def test_unconfigured_and_unsupported_channels_are_skipped():
    class Unconfigured(FlakySender):
        configured = False

    status = service({"gmail": Unconfigured(), "telegram": FlakySender()}).notify(
        [{"type": "gmail", "value": "a@example.invalid"}, {"type": "sms", "value": "+100"},
         {"type": "telegram", "value": "1"}], "s", "b")
    assert status["gmail"]["status"] == "skipped"
    assert status["sms"]["status"] == "skipped" and status["sms"]["error"] == "channel not supported"
    assert status["telegram"]["status"] == "sent"
    assert service({}).notify([], "s", "b") == {}


def test_stop_event_aborts_pending_retries():
    stop = threading.Event()
    sender = FlakySender(failures=100)

    def sleep(seconds):
        stop.set()                                              # recorder stopped during the backoff

    status = NotificationService({"telegram": sender}, attempts=6, initial_wait=60, stop_event=stop,
                                 sleep=sleep).notify([{"type": "telegram", "value": "1"}], "s", "b")
    assert len(sender.calls) == 1
    assert status["telegram"]["status"] == "failed"


# =============================================================== Gmail / Telegram senders

class FakeSMTP:
    instances = []

    def __init__(self, user, password, timeout=None, behaviour="ok"):
        self.behaviour = behaviour
        self.sent = []
        self.closed = False
        FakeSMTP.instances.append(self)

    def send(self, to, subject, contents):
        if self.behaviour == "disconnected":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        if self.behaviour == "gave_up":
            return False                                        # yagmail swallowed the disconnect
        self.sent.append(to)
        return {}

    def close(self):
        self.closed = True


@pytest.mark.parametrize("first", ["disconnected", "gave_up"])
def test_gmail_reconnects_after_idle_disconnect(first, tmp_path):
    FakeSMTP.instances = []
    behaviours = iter([first, "ok"])
    gmail = GmailSender("sender@example.invalid", "app-password-secret",
                        smtp_factory=lambda u, p, timeout=None: FakeSMTP(u, p, timeout, next(behaviours)))
    image = tmp_path / "snap.jpg"
    image.write_bytes(b"\xff\xd8\xff")
    status = service({"gmail": gmail}).notify([{"type": "gmail", "value": "to@example.invalid"}], "s", "b",
                                              str(image))
    assert status["gmail"]["status"] == "sent" and status["gmail"]["attempts"] == 2
    stale, fresh = FakeSMTP.instances
    assert stale.closed and fresh.sent == ["to@example.invalid"]
    # The healthy connection is reused for the next alert.
    service({"gmail": gmail}).notify([{"type": "gmail", "value": "to@example.invalid"}], "s", "b")
    assert len(FakeSMTP.instances) == 2 and fresh.sent == ["to@example.invalid"] * 2


def test_gmail_auth_error_is_permanent():
    class AuthFail(FakeSMTP):
        def send(self, to, subject, contents):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    gmail = GmailSender("u@example.invalid", "pw", smtp_factory=lambda u, p, timeout=None: AuthFail(u, p))
    with pytest.raises(PermanentNotifyError):
        gmail.send("to@example.invalid", "s", "b")


class FakeResponse:
    def __init__(self, status, description=""):
        self.status_code = status
        self._description = description

    def json(self):
        return {"ok": self.status_code == 200, "description": self._description}


class FakeHTTP:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def post(self, url, data=None, files=None, timeout=None):
        self.calls.append((url, timeout))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


TOKEN = "123456:SECRET-bot-token"


def test_telegram_errors_never_leak_the_bot_token():
    http = FakeHTTP(ConnectionError(f"Max retries exceeded with url: /bot{TOKEN}/sendMessage"))
    tg = TelegramSender(TOKEN, timeout=7, session=http)
    with pytest.raises(RuntimeError) as exc:
        tg.send("42", "s", "b")
    assert TOKEN not in str(exc.value) and "***" in str(exc.value)
    assert http.calls[0][1] == 7                                 # HTTP timeout is always set


@pytest.mark.parametrize("status,permanent", [(400, True), (403, True), (429, False), (502, False)])
def test_telegram_status_classification(status, permanent):
    tg = TelegramSender(TOKEN, session=FakeHTTP(FakeResponse(status, "nope")))
    with pytest.raises(Exception) as exc:
        tg.send("42", "s", "b")
    assert isinstance(exc.value, PermanentNotifyError) is permanent
    assert TOKEN not in str(exc.value)


def test_telegram_ok_with_photo(tmp_path):
    image = tmp_path / "s.jpg"
    image.write_bytes(b"\xff\xd8\xff")
    http = FakeHTTP(FakeResponse(200))
    TelegramSender(TOKEN, session=http).send("42", "s", "b", str(image))
    assert http.calls[0][0].endswith("/sendPhoto")


# =============================================================== account cache + refresh endpoint

def test_account_cache_ttl_and_invalidate():
    clock = Clock()
    calls = []
    rows = [{"type": "gmail", "value": "a@example.invalid"}]

    def loader(uid):
        calls.append(uid)
        return list(rows)

    cache = NotificationAccountCache(loader, ttl=60, clock=clock)
    assert cache.get(USER_A) == rows
    clock.t += 59
    assert cache.get(USER_A) == rows and len(calls) == 1         # cached
    rows.append({"type": "telegram", "value": "42"})
    clock.t += 2
    assert len(cache.get(USER_A)) == 2 and len(calls) == 2       # TTL expired → reloaded
    rows.pop(0)
    cache.invalidate(USER_A)
    assert cache.get(USER_A) == [{"type": "telegram", "value": "42"}] and len(calls) == 3


def test_account_cache_keeps_last_list_when_db_is_down():
    clock = Clock()
    state = {"fail": False}

    def loader(uid):
        if state["fail"]:
            raise ConnectionError("supabase down")
        return [{"type": "telegram", "value": "42"}]

    cache = NotificationAccountCache(loader, ttl=1, clock=clock)
    cache.get(USER_A)
    state["fail"] = True
    clock.t += 5
    assert cache.get(USER_A) == [{"type": "telegram", "value": "42"}]
    cache.invalidate(USER_A)
    assert cache.get(USER_A) == [{"type": "telegram", "value": "42"}]
    assert cache.get(USER_B) == []


def test_refresh_endpoint_requires_auth_and_invalidates_only_the_caller():
    from app.main import app

    install_hs256_verifier()
    clock = Clock()
    calls = []
    cache = NotificationAccountCache(lambda uid: calls.append(uid) or [], ttl=600, clock=clock)
    with TestClient(app) as client:
        app.state.notification_accounts = cache
        cache.get(USER_A)
        cache.get(USER_B)
        assert client.post("/notification-accounts/refresh").status_code == 401
        r = client.post("/notification-accounts/refresh", headers=bearer(USER_A))
        assert r.status_code == 200 and r.json() == {"refreshed": True}
        cache.get(USER_A)
        cache.get(USER_B)
    assert calls == [USER_A, USER_B, USER_A]                       # only USER_A reloaded


# =============================================================== LocalEventSink

class FakeRepo:
    def __init__(self, fail_insert=False):
        self.fail_insert = fail_insert
        self.log = []

    def insert(self, row):
        self.log.append(("insert", row))
        if self.fail_insert:
            raise RuntimeError('relation "public.events" does not exist')

    def update_notify_status(self, event_id, status):
        self.log.append(("update", event_id, status))


class RecordingSender(FlakySender):
    def __init__(self, repo, **kw):
        super().__init__(**kw)
        self.repo = repo
        self.images = []

    def send(self, recipient, subject, body, image_path=None):
        self.repo.log.append(("send", recipient))
        self.images.append(image_path)
        super().send(recipient, subject, body, image_path)


def make_sink(repo, sender, accounts=None, tmp_path=None, **kw):
    snaps = []

    def writer(frame, camera_id, event_id, when):
        snaps.append((camera_id, event_id, when))
        return f"/abs/{event_id}.jpg", f"{camera_id}/day/{event_id}.jpg"

    sink = LocalEventSink(
        CAM,
        notifier_factory=lambda stop_event: NotificationService({"telegram": sender}, attempts=3, initial_wait=0,
                                                                stop_event=stop_event, **kw),
        accounts=accounts or NotificationAccountCache(lambda uid: [{"type": "telegram", "value": "42"}]),
        repository=repo, snapshot_writer=writer)
    return sink, snaps


def test_event_row_written_before_notifying_then_status_updated():
    repo = FakeRepo()
    sender = RecordingSender(repo, failures=1)
    sink, snaps = make_sink(repo, sender)
    event = make_event()
    event.frame = np.zeros((4, 4, 3), np.uint8)
    sink.process(event)
    kinds = [entry[0] for entry in repo.log]
    assert kinds == ["insert", "send", "send", "update"]
    row = repo.log[0][1]
    assert row["id"] == event.id and row["snapshot_path"] == f"{CAM}/day/{event.id}.jpg"
    assert row["user_id"] == USER_A and row["notify_status"] == {}
    _, event_id, status = repo.log[-1]
    assert event_id == event.id and status["telegram"]["status"] == "sent" and status["telegram"]["attempts"] == 2
    assert sender.images[0] == f"/abs/{event.id}.jpg"
    assert snaps[0][1] == event.id and event.frame is None


def test_db_failure_still_sends_the_alert():
    repo = FakeRepo(fail_insert=True)
    sender = RecordingSender(repo)
    sink, _ = make_sink(repo, sender)
    before = metric("events_total", status="db_error")
    sink.process(make_event())
    assert [e[0] for e in repo.log] == ["insert", "send"]          # no update for a row that does not exist
    assert metric("events_total", status="db_error") == before + 1


def test_sink_thread_processes_and_stop_interrupts_backoff():
    repo = FakeRepo()
    sender = RecordingSender(repo, failures=100)
    sink = LocalEventSink(
        CAM,
        notifier_factory=lambda stop_event: NotificationService({"telegram": sender}, attempts=10, initial_wait=30,
                                                                stop_event=stop_event),
        accounts=NotificationAccountCache(lambda uid: [{"type": "telegram", "value": "42"}]),
        repository=repo, snapshot_writer=lambda *a: ("x", "y"))
    sink.start()
    try:
        assert sink.emit(make_event())
        deadline = time.monotonic() + 3
        while not sender.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert sender.calls                                        # first attempt made, now waiting 30 s
        assert sink.emit(make_event(track_id=2))                   # still queued
    finally:
        started = time.monotonic()
        sink.request_stop()
        assert sink.join(3) is True
    assert time.monotonic() - started < 2                          # the 30 s backoff was interrupted
    assert len(sender.calls) == 1 and sender.closed
    assert repo.log[-1][0] == "update" and repo.log[-1][2]["telegram"]["status"] == "failed"
    assert sink.emit(make_event(track_id=3)) is False              # stopped sinks accept nothing


# =============================================================== StreamRecorder → sink (stubbed models)

def test_recorder_emits_through_sink_with_raw_snapshot(tmp_path, monkeypatch):
    from app.database.repositories.event_repository import EventRepository
    from app.services import notification_accounts
    from app.services import streamming_service as ss

    class Dummy:
        def __init__(self, *a, **k):
            pass

        def reset(self):
            pass

    repo = FakeRepo()
    class FakeEngine:  # shared InferenceEngine stand-in (P1-5): no YOLO load
        def warmup(self):
            pass

        def cancel(self, camera_id):
            return False

    monkeypatch.setattr(ss, "get_inference_engine", lambda: FakeEngine())
    monkeypatch.setattr(ss, "ByteTrackTracker", Dummy)
    monkeypatch.setattr(ss, "RECORDINGS_PATH", str(tmp_path / "rec"))
    monkeypatch.setattr(file_service, "SAVED_IMAGES_PATH", str(tmp_path / "img"))
    monkeypatch.setattr(ss.CameraRepository, "get_user_id", staticmethod(lambda cid: USER_A))
    monkeypatch.setattr(ss.CameraRepository, "get_state_of_camera", staticmethod(lambda cid: None))
    monkeypatch.setattr(EventRepository, "insert", staticmethod(repo.insert))
    monkeypatch.setattr(EventRepository, "update_notify_status", staticmethod(repo.update_notify_status))
    monkeypatch.setattr(notification_accounts.account_cache, "get", lambda uid: [])   # nobody to notify

    rec = ss.StreamRecorder(CAM)
    try:
        from app.services.face_worker import TrackIdentity

        rec._face_tracks[5] = TrackIdentity(confirmed={"name": "Alice", "score": 0.91})
        rec._face_tracks[6] = TrackIdentity(confirmed={"name": "Alice", "score": 0.88})   # re-acquired, new id
        frame = np.full((40, 60, 3), 7, np.uint8)
        e = {"track_id": 5, "zones": ["gate"], "zone_ids": [ZONE], "entered_at": time.time() - 2,
             "duration": 2.0, "bbox": (1, 2, 30, 40)}
        rec._emit_intrusion(e, frame)
        frame[:] = 255                                   # drawn on afterwards by the worker
        rec._emit_intrusion({**e, "track_id": 6}, frame)  # same identity+zone → deduped
        deadline = time.monotonic() + 3
        while not any(x[0] == "update" for x in repo.log) and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        assert rec.stop(timeout=5) is True
        rec.detach_metrics()
    inserts = [x[1] for x in repo.log if x[0] == "insert"]
    assert len(inserts) == 1
    row = inserts[0]
    assert row["identity_name"] == "Alice" and row["zone_ids"] == [ZONE] and row["track_id"] == 5
    snaps = list((tmp_path / "img").rglob("*.jpg"))
    assert len(snaps) == 1 and row["snapshot_path"].endswith(snaps[0].name)
    import cv2

    assert cv2.imread(str(snaps[0])).max() == 7          # raw frame, not the drawn one
    assert not rec.event_sink.thread.is_alive()
