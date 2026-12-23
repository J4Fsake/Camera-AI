import pytest
from shapely.geometry import Polygon

from app.ai.trackers.track import Track
from app.services import intrusion_service
from app.services.intrusion_service import IntrusionManager

ZONES = [{"name": "gate", "polygon": Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])}]
INSIDE = Track(track_id=1, bbox=(40, 40, 60, 60), conf=0.9, cls=0)
OUTSIDE = Track(track_id=1, bbox=(240, 240, 260, 260), conf=0.9, cls=0)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        t = 1000.0

        def __call__(self):
            return self.t

    c = Clock()
    monkeypatch.setattr(intrusion_service.time, "time", c)
    return c


def test_reports_once_after_hold(clock):
    m = IntrusionManager(hold_seconds=2.0)
    assert m.process([INSIDE], ZONES) == []  # enters
    clock.t += 1.0
    assert m.process([INSIDE], ZONES) == []  # not long enough
    clock.t += 1.5
    events = m.process([INSIDE], ZONES)
    assert len(events) == 1
    assert events[0]["track_id"] == 1 and events[0]["zones"] == ["gate"]
    assert events[0]["duration"] == pytest.approx(2.5)
    clock.t += 5
    assert m.process([INSIDE], ZONES) == []  # only once per track


def test_leaving_zone_resets(clock):
    m = IntrusionManager(hold_seconds=2.0)
    m.process([INSIDE], ZONES)
    clock.t += 1.5
    m.process([OUTSIDE], ZONES)
    clock.t += 1.0
    assert m.process([INSIDE], ZONES) == []  # timer restarted
    clock.t += 2.5
    assert len(m.process([INSIDE], ZONES)) == 1


def test_cleanup_of_disappeared_tracks(clock):
    m = IntrusionManager(hold_seconds=2.0, disappear_timeout=1.0)
    m.process([INSIDE], ZONES)
    clock.t += 0.5
    m.process([], ZONES)
    assert 1 in m.tracking_state
    clock.t += 1.0
    m.process([], ZONES)
    assert 1 not in m.tracking_state
