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


# ---------------------------------------------------------------- P1-7: anchor, re-entry, reset, zone ids

ZONE_WITH_ID = [{"id": "z-1", "name": "gate", "polygon": Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])}]
# Box crossing the zone's bottom edge: centre (50, 80) inside, feet (50, 160) outside.
CENTER_IN = Track(track_id=8, bbox=(40, 0, 60, 160), conf=0.9, cls=0)


def test_reenter_after_report_reports_again(clock):
    m = IntrusionManager(hold_seconds=2.0)
    m.process([INSIDE], ZONES)
    clock.t += 2.0
    assert len(m.process([INSIDE], ZONES)) == 1
    clock.t += 0.5
    assert m.process([OUTSIDE], ZONES) == []      # leaves
    clock.t += 0.5
    assert m.process([INSIDE], ZONES) == []       # re-enters: timer restarts
    clock.t += 1.9
    assert m.process([INSIDE], ZONES) == []
    clock.t += 0.2
    assert len(m.process([INSIDE], ZONES)) == 1   # reported again, once


@pytest.mark.parametrize("anchor,track,expected", [
    ("foot", CENTER_IN, 0), ("center", CENTER_IN, 1),
])
def test_anchor_foot_vs_center(clock, anchor, track, expected):
    m = IntrusionManager(hold_seconds=1.0, anchor=anchor)
    m.process([track], ZONES)
    clock.t += 1.0
    assert len(m.process([track], ZONES)) == expected


def test_foot_anchor_catches_feet_inside_with_centre_outside(clock):
    zone = [{"id": "z", "name": "floor", "polygon": Polygon([(0, 100), (100, 100), (100, 200), (0, 200)])}]
    tall = Track(track_id=3, bbox=(40, 0, 60, 150), conf=0.9, cls=0)   # centre (50, 75) out, feet (50, 150) in
    for anchor, expected in (("foot", 1), ("center", 0)):
        m = IntrusionManager(hold_seconds=1.0, anchor=anchor)
        m.process([tall], zone)
        clock.t += 1.0
        assert len(m.process([tall], zone)) == expected, anchor


def test_invalid_anchor():
    with pytest.raises(ValueError):
        IntrusionManager(anchor="head")


def test_event_carries_zone_ids_bbox_and_entry_time(clock):
    m = IntrusionManager(hold_seconds=2.0)
    m.process([INSIDE], ZONE_WITH_ID)
    clock.t += 2.0
    (event,) = m.process([INSIDE], ZONE_WITH_ID)
    assert event["zone_ids"] == ["z-1"] and event["zones"] == ["gate"]
    assert event["entered_at"] == 1000.0 and event["bbox"] == (40, 40, 60, 60)


def test_reset_forgets_reported_tracks(clock):
    """BUG-16: after tracker.reset() ids restart from 1; a new person with an old id must be reported."""
    m = IntrusionManager(hold_seconds=1.0)
    m.process([INSIDE], ZONES)
    clock.t += 1.0
    assert len(m.process([INSIDE], ZONES)) == 1
    m.reset()
    clock.t += 0.2                                  # within disappear_timeout: state would have survived
    m.process([INSIDE], ZONES)
    clock.t += 1.0
    assert len(m.process([INSIDE], ZONES)) == 1


def test_injected_clock():
    t = [50.0]
    m = IntrusionManager(hold_seconds=1.0, clock=lambda: t[0])
    m.process([INSIDE], ZONES)
    t[0] += 1.0
    assert len(m.process([INSIDE], ZONES)) == 1
