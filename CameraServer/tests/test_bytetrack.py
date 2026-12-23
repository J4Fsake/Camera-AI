"""ByteTrackTracker: stable IDs, lost-track expiry, Track output (no model weights needed)."""

from app.ai.trackers.bytetrack_tracker import ByteTrackTracker
from app.ai.trackers.track import Track


def det(x, y, w=60, h=150, conf=0.9):
    return {"bbox": (x, y, x + w, y + h), "conf": conf, "cls": 0}


def test_stable_ids_over_linear_motion():
    tracker = ByteTrackTracker(lost_track_buffer=10)
    ids_a, ids_b = set(), set()
    for step in range(40):
        # A walks right, B walks left; they stay apart vertically.
        tracks = tracker.update([det(10 + 8 * step, 20), det(500 - 6 * step, 200)])
        assert len(tracks) == 2
        assert all(isinstance(t, Track) for t in tracks)
        a = min(tracks, key=lambda t: t.bbox[1])
        b = max(tracks, key=lambda t: t.bbox[1])
        ids_a.add(a.track_id)
        ids_b.add(b.track_id)
        assert a.bbox == (10 + 8 * step, 20, 70 + 8 * step, 170)
    assert len(ids_a) == 1 and len(ids_b) == 1
    assert ids_a != ids_b


def test_id_kept_through_short_gap_and_dropped_after_buffer():
    buffer = 5
    tracker = ByteTrackTracker(lost_track_buffer=buffer)
    for step in range(10):
        (t,) = tracker.update([det(100 + 5 * step, 50)])
    first_id = t.track_id

    # Short gap (empty updates age the track but keep it).
    for _ in range(buffer - 2):
        assert tracker.update([]) == []
    (t,) = tracker.update([det(100 + 5 * 13, 50)])
    assert t.track_id == first_id

    # Longer than lost_track_buffer: the track is removed, re-appearance gets a new ID.
    for _ in range(buffer + 2):
        assert tracker.update([]) == []
    # A new track (after the first frame) is confirmed on its second matched update.
    assert tracker.update([det(100 + 5 * 13, 50)]) == []
    (t,) = tracker.update([det(100 + 5 * 13, 50)])
    assert t.track_id != first_id


def test_low_confidence_box_does_not_start_track():
    tracker = ByteTrackTracker(track_activation_threshold=0.3)
    assert tracker.update([det(100, 50, conf=0.2)]) == []


def test_reset_restarts_ids():
    tracker = ByteTrackTracker()
    (t1,) = tracker.update([det(100, 50)])
    tracker.reset()
    (t2,) = tracker.update([det(300, 50)])
    assert t1.track_id == t2.track_id == 1


def test_drawer_accepts_track():
    import numpy as np

    from app.utils.frame_drawer import FrameDrawer

    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    FrameDrawer().draw_track(frame, Track(track_id=3, bbox=(20, 30, 120, 180), conf=0.9, cls=0), "ID:3")
    assert frame[30, 70].tolist() == [0, 255, 0]  # top edge of the green box
