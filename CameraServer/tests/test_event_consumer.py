"""P2-3: event consumer (Redis Streams consumer group ``notifier``): at-least-once delivery, idempotent
notifications (``notification_log``), retries via XAUTOCLAIM, DLQ, graceful shutdown.

Runs on fakeredis by default. The ``real`` parametrisation (``-m integration`` + ``REDIS_TEST_URL``,
e.g. ``redis://127.0.0.1:6390/15``) repeats the stream scenarios on a real Redis; every test uses its
own stream keys, nothing is flushed.
"""

import os
import subprocess
import sys
import threading
import time
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path

import fakeredis
import pytest

from app.event_consumer.consumer import EventConsumer, replay_dlq
from app.event_consumer.processor import EventProcessor, SentCache, db_error_kind
from app.messaging import schemas
from app.messaging.redis_bus import StreamEventSink
from app.services.event_sink import IntrusionEvent
from app.services.notification_service import NotificationService
from app.utils.notification import PermanentNotifyError

CAM = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
USER = "11111111-1111-4111-8111-111111111111"
ACCOUNTS = [{"type": "gmail", "value": "owner@example.invalid"}, {"type": "telegram", "value": "100000001"}]


# ============================================================================ fakes

@pytest.fixture(params=["fake", pytest.param("real", marks=pytest.mark.integration)])
def redis_client(request):
    if request.param == "fake":
        yield fakeredis.FakeRedis()
        return
    url = os.environ.get("REDIS_TEST_URL")
    if not url:
        pytest.skip("REDIS_TEST_URL not set")
    import redis

    client = redis.Redis.from_url(url)
    yield client
    client.close()


@pytest.fixture
def keys(redis_client):
    """Unique stream names per test (safe on a shared real Redis); deleted afterwards."""
    tag = uuid.uuid4().hex[:8]
    k = types.SimpleNamespace(stream=f"test-events-{tag}", dlq=f"test-events-{tag}:dlq")
    yield k
    redis_client.delete(k.stream, k.dlq)


class ApiError(Exception):
    """Shape of postgrest.exceptions.APIError (``code`` attribute)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


MISSING = ApiError("PGRST205", "Could not find the table 'public.notification_log' in the schema cache")


class EventsRepo:
    def __init__(self):
        self.rows = {}
        self.status_updates = []
        self.fail = None          # exception raised by upsert

    def upsert(self, row):
        if self.fail is not None:
            raise self.fail
        self.rows.setdefault(row["id"], dict(row))   # ON CONFLICT DO NOTHING

    def update_notify_status(self, event_id, status):
        self.status_updates.append((event_id, status))
        if event_id in self.rows:
            self.rows[event_id]["notify_status"] = status


class LogRepo:
    def __init__(self):
        self.rows = {}
        self.fail = None

    def sent(self, event_id):
        if self.fail is not None:
            raise self.fail
        return {(c, r) for (e, c, r), row in self.rows.items() if e == event_id and row["status"] == "sent"}

    def record(self, row):
        if self.fail is not None:
            raise self.fail
        self.rows[(row["event_id"], row["channel"], row["recipient"])] = dict(row)


class Sender:
    """Counts sends per (recipient, subject/body); ``fail`` = exception factory or None."""

    def __init__(self, channel, log, fail=None):
        self.channel = channel
        self.log = log
        self.fail = fail
        self.configured = True
        self.gate = None          # threading.Event: block each send until set

    def send(self, recipient, subject, body, image_path=None):
        if self.gate is not None:
            assert self.gate.wait(5)
        if self.fail is not None:
            exc = self.fail()
            if exc is not None:
                raise exc
        self.log.append((self.channel, recipient, body))

    def close(self):
        pass


class World:
    """Repos + senders shared by every consumer instance of a test (= the database and the outside
    world survive a consumer crash; each consumer has its own in-process SentCache)."""

    def __init__(self, redis_client, keys):
        self.r = redis_client
        self.keys = keys
        self.events_repo = EventsRepo()
        self.log_repo = LogRepo()
        self.sent = []
        self.gmail = Sender("gmail", self.sent)
        self.telegram = Sender("telegram", self.sent)
        self.accounts = types.SimpleNamespace(get=lambda uid: list(ACCOUNTS))

    describer = None   # P5-1: optional EventDescriber / stand-in handed to every EventProcessor

    def consumer(self, name="c1", *, abort=None, max_deliveries=3, min_idle_ms=30, batch_size=10, **kw):
        abort = abort or threading.Event()
        notifier = NotificationService({"gmail": self.gmail, "telegram": self.telegram}, attempts=1,
                                       initial_wait=0, max_wait=0, stop_event=abort, sleep=lambda s: None)
        processor = EventProcessor(notifier=notifier, accounts=self.accounts, events_repo=self.events_repo,
                                   log_repo=self.log_repo, snapshot_root=".", sent_cache=SentCache(),
                                   describer=self.describer)
        c = EventConsumer(self.r, processor, consumer=name, stream=self.keys.stream, dlq_stream=self.keys.dlq,
                          start_id="0", batch_size=batch_size, block_ms=10, min_idle_ms=min_idle_ms,
                          claim_interval=0, max_deliveries=max_deliveries, abort=abort, **kw)
        c.ensure_group()
        return c

    def publish(self, event=None):
        event = event or make_event()
        self.r.xadd(self.keys.stream, schemas.encode_event(event))
        return event

    def per_key(self):
        counts = {}
        for channel, recipient, body in self.sent:
            counts[(channel, recipient, body)] = counts.get((channel, recipient, body), 0) + 1
        return counts

    def pending(self):
        return int(self.r.xpending(self.keys.stream, "notifier")["pending"])


def make_event(**kw):
    now = datetime.now(timezone.utc)
    base = dict(camera_id=CAM, user_id=USER, track_id=5, zone_ids=["8d2b7f0e-2c1d-4c8e-9a51-0b0c1d2e3f40"],
                zone_names=[f"zone-{uuid.uuid4().hex[:6]}"], identity_name=None, identity_score=0.0,
                started_at=now, detected_at=now, bbox=(1, 2, 30, 40), snapshot_path=None)
    base.update(kw)
    return IntrusionEvent(**base)


def wait_idle(ms=40):
    time.sleep(ms / 1000)


@pytest.fixture
def world(redis_client, keys):
    return World(redis_client, keys)


# ============================================================================ happy path / idempotency

def test_event_is_stored_notified_logged_and_acked(world):
    ev = world.publish()
    c = world.consumer()
    assert c.step() == 1
    assert c.counts["acked"] == 1 and world.pending() == 0
    assert set(world.events_repo.rows) == {ev.id}
    assert sorted((ch, r) for ch, r, _ in world.sent) == [("gmail", ACCOUNTS[0]["value"]), ("telegram", "100000001")]
    assert {k[1:] for k in world.log_repo.rows} == {("gmail", ACCOUNTS[0]["value"]), ("telegram", "100000001")}
    assert all(row["status"] == "sent" and row["user_id"] == USER for row in world.log_repo.rows.values())
    status = world.events_repo.rows[ev.id]["notify_status"]
    assert status["gmail"]["status"] == "sent" and status["telegram"]["status"] == "sent"
    c.refresh_gauges()
    assert c.pending == 0 and c.dlq_size == 0


def test_same_event_id_processed_twice_sends_nothing_twice(world):
    ev = make_event()
    world.publish(ev)
    world.publish(ev)                      # duplicate entry (e.g. producer retry)
    c = world.consumer()
    c.step()
    assert c.counts["acked"] == 2 and len(world.sent) == 2
    # a brand-new consumer process (empty memory) relies on notification_log alone
    world.publish(ev)
    c2 = world.consumer("c2")
    c2.step()
    assert c2.counts["acked"] == 1 and len(world.sent) == 2 and len(world.events_repo.rows) == 1
    assert set(world.per_key().values()) == {1}


# ============================================================================ retries / DLQ

def test_failing_message_is_retried_and_other_channel_not_resent(world):
    fails = {"n": 1}

    def flaky():
        if fails["n"]:
            fails["n"] -= 1
            return RuntimeError("SMTP connection closed")
        return None

    world.gmail.fail = flaky
    ev = world.publish()
    c = world.consumer(max_deliveries=5)
    c.step()
    assert c.counts == {**c.counts, "retry": 1, "acked": 0} and world.pending() == 1
    assert [s[0] for s in world.sent] == ["telegram"]
    assert world.log_repo.rows[(ev.id, "gmail", ACCOUNTS[0]["value"])]["status"] == "failed"
    wait_idle()
    c.step()                               # XAUTOCLAIM → delivery 2
    assert c.counts["acked"] == 1 and world.pending() == 0
    assert sorted(s[0] for s in world.sent) == ["gmail", "telegram"]   # telegram not sent again
    status = world.events_repo.rows[ev.id]["notify_status"]
    assert status["gmail"]["status"] == "sent" and status["telegram"]["already_sent"] == 1


def test_channel_always_failing_goes_to_dlq_after_max_deliveries_gmail_sent_once(world):
    world.telegram.fail = lambda: PermanentNotifyError("Telegram HTTP 401 Unauthorized")
    ev = world.publish()
    c = world.consumer(max_deliveries=3)
    outcomes = []
    for _ in range(6):
        c.step()
        outcomes.append(dict(c.counts))
        wait_idle()
    assert c.counts["retry"] == 2 and c.counts["dlq"] == 1 and c.counts["acked"] == 0
    assert world.pending() == 0                       # ACKed with the DLQ move: no infinite redelivery
    assert [s[0] for s in world.sent] == ["gmail"]    # other channel delivered exactly once
    ((_, fields),) = world.r.xrange(world.keys.dlq)
    f = schemas._fields(fields)
    assert f["event_id"] == ev.id and f["dlq_reason"] == "max_deliveries" and f["dlq_deliveries"] == "3"
    assert "401" in f["dlq_error"] and f["dlq_consumer"] == "c1"
    import json

    status = json.loads(f["dlq_notify_status"])
    assert status["telegram"]["status"] == "failed" and status["gmail"]["status"] == "sent"
    assert world.events_repo.rows[ev.id]["notify_status"]["telegram"]["status"] == "failed"
    c.refresh_gauges()
    assert c.dlq_size == 1 and c.pending == 0

    # fix the channel, replay: only telegram is sent, gmail stays at one send
    world.telegram.fail = None
    assert replay_dlq(world.r, stream=world.keys.stream, dlq_stream=world.keys.dlq) == 1
    assert world.r.xlen(world.keys.dlq) == 0
    c.step()
    assert sorted(s[0] for s in world.sent) == ["gmail", "telegram"]


def test_invalid_entry_goes_to_dlq_at_once(world):
    world.r.xadd(world.keys.stream, {"v": "1", "event_id": "x", "payload": "{not json"})
    c = world.consumer()
    c.step()
    assert c.counts["invalid"] == 1 and world.pending() == 0
    ((_, fields),) = world.r.xrange(world.keys.dlq)
    assert schemas._fields(fields)["dlq_reason"] == "invalid"


def test_poison_entry_over_the_limit_is_dead_lettered_without_processing(world):
    world.publish()
    c = world.consumer(max_deliveries=2)
    # three consumers read it and "crash" (never ACK): delivery count 3 > 2
    world.r.xreadgroup("notifier", "dead1", {world.keys.stream: ">"}, count=1)
    for name in ("dead2", "dead3"):
        wait_idle()
        world.r.xautoclaim(world.keys.stream, "notifier", name, 10, start_id="0-0")
    wait_idle()
    c.step()
    assert c.counts["dlq"] == 1 and world.sent == [] and world.pending() == 0


# ============================================================================ crash / restart

class Crash(BaseException):
    """Simulates the process being killed in the middle of a delivery (not caught by the service)."""


def test_kill_mid_batch_then_restart_loses_nothing_and_duplicates_nothing(world):
    events = [world.publish() for _ in range(5)]
    calls = {"n": 0}

    def crash_on_third_telegram():
        calls["n"] += 1
        return Crash() if calls["n"] == 3 else None

    world.telegram.fail = crash_on_third_telegram
    c = world.consumer("worker-1")
    with pytest.raises(Crash):
        c.step()
    assert c.counts["acked"] == 2 and world.pending() == 3   # event 3 in flight, 4-5 read but untouched
    # event 3: gmail went out before the crash
    assert ("gmail", ACCOUNTS[0]["value"]) in {(ch, r) for ch, r, b in world.sent if events[2].zone_names[0] in b}

    world.telegram.fail = None
    restarted = world.consumer("worker-1")          # same name: re-reads its own pending entries first
    restarted.step()
    assert world.pending() == 0 and restarted.counts["acked"] == 3
    per_key = world.per_key()
    assert len(per_key) == 10 and set(per_key.values()) == {1}   # 5 events x 2 recipients, each once
    assert len(world.events_repo.rows) == 5


def test_entry_that_crashes_the_consumer_every_time_ends_in_the_dlq(world):
    """Poison message: kills the process on every delivery; restarts re-read it (own pending, which
    counts as a delivery) until the count exceeds the limit, then it is dead-lettered unprocessed."""
    world.publish()
    world.telegram.fail = lambda: Crash()
    for _ in range(3):
        c = world.consumer("worker-1", max_deliveries=3)
        with pytest.raises(Crash):
            c.step()
    c = world.consumer("worker-1", max_deliveries=3)
    c.step()
    assert c.counts["dlq"] == 1 and world.pending() == 0
    assert [s[0] for s in world.sent] == ["gmail"]     # gmail went out on the first delivery only


def test_entries_of_a_dead_consumer_are_claimed_by_another(world):
    c = world.consumer("alive", min_idle_ms=300)
    events = [world.publish() for _ in range(3)]
    world.r.xreadgroup("notifier", "dead", {world.keys.stream: ">"}, count=10)   # read, then died
    assert c.step() == 0 and world.pending() == 3   # not idle long enough yet: left alone
    wait_idle(350)
    c.step()
    assert world.pending() == 0 and len(world.sent) == 6
    assert set(world.events_repo.rows) == {e.id for e in events}


def test_touch_keeps_a_slow_delivery_from_being_stolen(world):
    world.publish()
    c = world.consumer("slow", min_idle_ms=200)
    world.r.xreadgroup("notifier", "slow", {world.keys.stream: ">"}, count=1)
    ((msg_id, _),) = [(p["message_id"], None) for p in
                      world.r.xpending_range(world.keys.stream, "notifier", "-", "+", 10)]
    wait_idle(120)
    c.touch(msg_id)
    (row,) = world.r.xpending_range(world.keys.stream, "notifier", "-", "+", 10)
    assert row["time_since_delivered"] < 100 and row["times_delivered"] == 1   # idle reset, no extra delivery


# ============================================================================ DB degraded

def test_missing_tables_still_notify_and_dedupe_in_process(world, caplog):
    world.events_repo.fail = ApiError("PGRST205", "Could not find the table 'public.events'")
    world.log_repo.fail = MISSING
    ev = make_event()
    world.publish(ev)
    world.publish(ev)
    c = world.consumer()
    with caplog.at_level("WARNING"):
        c.step()
    assert c.counts["acked"] == 2 and len(world.sent) == 2      # alerts delivered, not twice
    warnings = [r for r in caplog.records if "is not available" in r.getMessage()]
    assert len(warnings) == 2                                    # once per table, not per event


def test_transient_row_error_retries_without_resending(world):
    world.events_repo.fail = ConnectionError("Supabase timeout")
    ev = world.publish()
    c = world.consumer(max_deliveries=5)
    c.step()
    assert c.counts["retry"] == 1 and len(world.sent) == 2      # alert not held back by the DB
    world.events_repo.fail = None
    wait_idle()
    c.step()
    assert c.counts["acked"] == 1 and len(world.sent) == 2 and ev.id in world.events_repo.rows


def test_db_error_kind():
    assert db_error_kind(MISSING) == "missing"
    assert db_error_kind(ApiError("42P01", 'relation "public.events" does not exist')) == "missing"
    assert db_error_kind(ApiError("23503", "violates foreign key constraint")) == "permanent"
    assert db_error_kind(ConnectionError("timeout")) == "transient"


def test_permanent_row_error_is_not_retried(world):
    world.events_repo.fail = ApiError("23503", "insert violates foreign key constraint (camera deleted)")
    world.publish()
    c = world.consumer()
    c.step()
    assert c.counts["acked"] == 1 and len(world.sent) == 2


def test_snapshot_attached_when_present_and_dropped_when_missing(world, tmp_path):
    (tmp_path / CAM).mkdir()
    (tmp_path / CAM / "a.jpg").write_bytes(b"jpg")
    images = []
    world.gmail.send = lambda recipient, subject, body, image_path=None: images.append(image_path)
    world.telegram.send = lambda recipient, subject, body, image_path=None: None
    c = world.consumer()
    c.processor.snapshot_root = str(tmp_path)
    world.publish(make_event(snapshot_path=f"{CAM}/a.jpg"))
    world.publish(make_event(snapshot_path=f"{CAM}/deleted.jpg"))
    c.step()
    assert images == [str(tmp_path / CAM / "a.jpg"), None] and c.counts["acked"] == 2


# ============================================================================ shutdown

def test_graceful_shutdown_finishes_the_current_batch(world):
    for _ in range(3):
        world.publish()
    gate = threading.Event()
    world.gmail.gate = gate
    c = world.consumer()
    stop = threading.Event()
    t = threading.Thread(target=c.run, args=(stop,), daemon=True)
    t.start()
    time.sleep(0.2)                     # blocked inside the first delivery of the batch
    stop.set()                          # SIGTERM
    time.sleep(0.1)
    assert t.is_alive()
    gate.set()
    t.join(5)
    assert not t.is_alive()
    assert c.counts["acked"] == 3 and world.pending() == 0 and len(world.sent) == 6


def test_abort_leaves_the_entry_pending_for_redelivery(world):
    world.publish()
    abort = threading.Event()
    world.gmail.fail = lambda: (abort.set(), None)[1]   # second signal arrives during the delivery
    c = world.consumer(abort=abort)
    c.step()
    assert world.pending() == 1 and c.counts["acked"] == 0     # telegram aborted → not ACKed


# ============================================================================ producer → consumer

def test_worker_stream_event_sink_to_consumer_end_to_end(world, tmp_path):
    sink = StreamEventSink(CAM, world.r, maxlen=1000, snapshot_writer=lambda *a: (None, None))
    sink_stream = schemas.EVENTS_STREAM
    assert sink_stream == "events"
    # the sink writes to the real "events" key: point a consumer at it
    world.keys.stream = "events"
    world.keys.dlq = f"events:dlq-{uuid.uuid4().hex[:6]}"
    try:
        ev = make_event()
        assert sink.process(ev)
        c = world.consumer()
        c.step()
        assert c.counts["acked"] == 1 and ev.id in world.events_repo.rows and len(world.sent) == 2
    finally:
        world.r.delete("events", world.keys.dlq)


# ============================================================================ units

def test_notification_service_already_sent_and_on_result():
    log = []
    gmail, telegram = Sender("gmail", log), Sender("telegram", log)
    results = []
    svc = NotificationService({"gmail": gmail, "telegram": telegram}, attempts=1, initial_wait=0, max_wait=0,
                              sleep=lambda s: None)
    accounts = ACCOUNTS + [{"type": "gmail", "value": "owner@example.invalid"}, {"type": "sms", "value": "+1"}]
    status = svc.notify(accounts, "S", "B", already_sent={("telegram", "100000001")},
                        on_result=lambda *a: results.append(a))
    assert log == [("gmail", "owner@example.invalid", "B")]             # duplicate account sent once
    assert status["telegram"] == {"status": "sent", "sent": 1, "failed": 0, "attempts": 0, "error": None,
                                  "already_sent": 1}
    assert status["sms"]["status"] == "skipped"
    assert [(r[0], r[2]) for r in results] == [("gmail", "sent"), ("sms", "skipped")]


def test_sent_cache_is_bounded():
    cache = SentCache(maxsize=3)
    for i in range(5):
        cache.add(f"e{i}", "gmail", "x")
    assert len(cache) == 3 and cache.for_event("e0") == set() and cache.for_event("e4") == {("gmail", "x")}


def test_dlq_round_trip_keeps_original_fields():
    ev = make_event()
    fields = schemas.encode_event(ev)
    dlq = schemas.encode_dlq(fields, reason="max_deliveries", source_id="1-0", deliveries=5, consumer="c",
                             error="x", notify_status={"telegram": {"status": "failed"}})
    assert dlq["dlq_source_id"] == "1-0" and dlq["dlq_deliveries"] == "5"
    assert schemas.dlq_original(dlq) == fields


def test_consumer_modules_do_not_import_fastapi():
    code = ("import sys, app.event_consumer.main, app.event_consumer.consumer, app.event_consumer.processor; "
            "from app.event_consumer.main import build_consumer; "
            "import app.database.repositories.notification_log_repository; "
            "bad = [m for m in ('fastapi', 'starlette') if m in sys.modules]; "
            "print(bad); sys.exit(1 if bad else 0)")
    env = {**os.environ, "SUPABASE_URL": "http://localhost:54321", "SUPABASE_KEY": "x", "PYTHONUTF8": "1"}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1]),
                         env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr


def test_consumer_main_refuses_to_start_without_redis(monkeypatch):
    from app.core.config import settings
    from app.event_consumer import main as consumer_main

    monkeypatch.setattr(settings, "redis_url", None)
    assert consumer_main.main([]) == 2


def test_build_consumer_uses_settings(monkeypatch):
    from app.core.config import settings
    from app.event_consumer.main import build_consumer

    monkeypatch.setattr(settings, "event_consumer_max_deliveries", 7)
    monkeypatch.setattr(settings, "event_consumer_name", "named")
    c = build_consumer(fakeredis.FakeRedis(), abort=threading.Event(), notifier=object(),
                       accounts=object(), events_repo=object(), log_repo=object())
    assert c.max_deliveries == 7 and c.consumer == "named" and c.group == "notifier"


# ============================================================================ P5-1: description step

def test_description_never_delays_or_fails_the_delivery(world):
    """A describer whose submit raises, or whose Claude call hangs, changes nothing for alerting."""
    from app.ai_search.describer import EventDescriber
    from app.core.config import Settings

    class Boom:
        def submit(self, event):
            raise RuntimeError("describer exploded")

    world.describer = Boom()
    ev = world.publish()
    c = world.consumer()
    assert c.step() == 1
    assert c.counts["acked"] == 1 and world.pending() == 0 and ev.id in world.events_repo.rows
    assert len(world.sent) == 2

    # a real EventDescriber whose Claude call blocks: submit() returns at once, the entry is ACKed meanwhile
    gate = threading.Event()
    calls = []

    class Hanging:
        configured = True

        def describe_person(self, jpeg):
            calls.append(1)
            gate.wait(10)
            raise AssertionError("never reached before the test ends")

    cfg = Settings(_env_file=None, supabase_url="http://localhost:54321", supabase_key="k",
                   anthropic_api_key="test-key-not-real", ai_describe_enabled=True)
    opt_in = types.SimpleNamespace(enabled=lambda camera_id: True)
    desc = EventDescriber(cfg, gateway=Hanging(), opt_in=opt_in, events_repo=types.SimpleNamespace(
        get_ai_state=lambda i: {"has_description": False}, set_ai_description=lambda i, d: True),
        snapshot_root=".")
    desc.start()
    try:
        world.describer = desc
        world.publish()
        started = time.monotonic()
        c2 = world.consumer("c2")
        assert c2.step() == 1
        assert time.monotonic() - started < 3.0
        assert c2.counts["acked"] == 1 and world.pending() == 0
    finally:
        gate.set()
        desc.stop()


def test_description_is_requested_after_the_alerts_were_sent(world):
    order = []

    class Spy:
        def submit(self, event):
            order.append(("describe", len(world.sent), event.id in world.events_repo.rows))

    world.describer = Spy()
    world.publish()
    world.consumer().step()
    assert order == [("describe", 2, True)]      # row stored and both alerts sent before the description is queued


def test_event_whose_row_was_not_stored_is_not_handed_to_the_describer(world):
    seen = []
    world.describer = types.SimpleNamespace(submit=lambda event: seen.append(event.id))
    world.events_repo.fail = MISSING
    world.publish()
    world.consumer().step()
    assert seen == []
