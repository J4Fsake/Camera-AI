"""FrameHub: cross-thread publish -> async viewers, latest-value semantics, encode only with viewers."""

import asyncio
import threading
import time
import tracemalloc
from contextlib import aclosing

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.services import frame_hub as frame_hub_module
from app.services.frame_hub import FrameHub, mjpeg_part


async def _wait_viewers(hub, n, timeout=2.0):
    deadline = time.monotonic() + timeout
    while hub.viewer_count != n:
        assert time.monotonic() < deadline, f"viewer_count={hub.viewer_count}, want {n}"
        await asyncio.sleep(0.005)


def test_mjpeg_part_has_content_length():
    part = mjpeg_part(b"abc")
    assert part == b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 3\r\n\r\nabc\r\n"


def test_publish_from_thread_seq_strictly_increasing():
    hub = FrameHub("cam")
    n_frames = 200

    async def main():
        async def viewer():
            seqs = []
            async with aclosing(hub.frames(poll_timeout=0.2)) as frames:
                async for f in frames:
                    if f is None:
                        continue
                    seqs.append(f.seq)
                    assert f.part.endswith(b"\r\n")
                    if f.seq == n_frames:
                        return seqs
            return seqs

        tasks = [asyncio.create_task(viewer()) for _ in range(3)]
        await _wait_viewers(hub, 3)

        def producer():
            for i in range(n_frames):
                hub.publish(i.to_bytes(4, "big"))
                if i % 20 == 0:
                    time.sleep(0.002)

        t = threading.Thread(target=producer)
        t.start()
        results = await asyncio.wait_for(asyncio.gather(*tasks), 5)
        t.join()
        return results

    for seqs in asyncio.run(main()):
        assert seqs == sorted(set(seqs)), "seq must be strictly increasing (no repeats, no reordering)"
        assert seqs[-1] == n_frames
    assert hub.viewer_count == 0


def test_slow_viewer_gets_latest_only_and_memory_stays_bounded():
    hub = FrameHub("cam")
    payload = 200_000  # ~ a 720p JPEG

    async def main():
        frames = hub.frames(poll_timeout=0.2)
        it = frames.__aiter__()
        first_task = asyncio.create_task(it.__anext__())
        await _wait_viewers(hub, 1)
        hub.publish(b"\x00" * payload)
        first = await first_task
        assert first.seq == 1

        # The viewer does not read while 500 frames (100 MB in total) are published.
        tracemalloc.start()
        base, _ = tracemalloc.get_traced_memory()
        for i in range(500):
            hub.publish(bytes([i % 256]) * payload)
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        # only the newest frame is kept (+ the payload and part being built): far below 500 * payload
        assert current - base < 3 * payload
        assert peak - base < 6 * payload  # vs 100 MB if frames were queued per viewer

        nxt = await it.__anext__()
        assert nxt.seq == 501  # skipped straight to the newest frame
        await frames.aclose()

    asyncio.run(main())
    assert hub.viewer_count == 0


def test_no_encode_without_viewers(monkeypatch):
    calls = []

    def fake_imencode(ext, img, params=None):
        calls.append(params)
        return True, np.frombuffer(b"jpeg", np.uint8)

    monkeypatch.setattr(frame_hub_module.cv2, "imencode", fake_imencode)
    hub = FrameHub("cam", jpeg_quality=70)
    img = np.zeros((4, 4, 3), np.uint8)

    assert hub.publish_bgr(img) is False
    assert calls == [] and hub.latest() is None

    async def main():
        gens = [hub.frames(poll_timeout=0.2) for _ in range(5)]
        tasks = [asyncio.create_task(g.__anext__()) for g in gens]
        await _wait_viewers(hub, 5)
        for _ in range(3):
            assert hub.publish_bgr(img) is True
        got = await asyncio.gather(*tasks)
        assert all(f.part.endswith(b"jpeg\r\n") for f in got)
        for g in gens:
            await g.aclose()

    asyncio.run(main())
    # 5 viewers, 3 frames -> 3 encodes (not 15), with the configured quality
    assert len(calls) == 3
    assert calls[0] == [frame_hub_module.cv2.IMWRITE_JPEG_QUALITY, 70]
    assert hub.viewer_count == 0
    assert hub.publish_bgr(img) is False and len(calls) == 3


def test_new_viewer_does_not_get_stale_frame():
    hub = FrameHub("cam")
    hub.publish(b"old")  # published while nobody watched (e.g. right after the last viewer left)

    async def main():
        async with aclosing(hub.frames(poll_timeout=0.05)) as frames:
            it = frames.__aiter__()
            assert await it.__anext__() is None  # timeout tick, the old frame was dropped
            hub.publish(b"new")
            f = await it.__anext__()
            assert f.part.endswith(b"new\r\n")

    asyncio.run(main())


def test_max_viewers_and_close():
    hub = FrameHub("cam", max_viewers=1)

    async def main():
        a = hub.frames(poll_timeout=0.05)
        ta = asyncio.create_task(a.__anext__())
        await _wait_viewers(hub, 1)
        assert hub.is_full()
        b = hub.frames()
        with pytest.raises(StopAsyncIteration):
            await b.__anext__()  # refused: hub is full
        assert hub.viewer_count == 1
        hub.close()

        async def drain():  # first viewer ends once the hub closes (maybe after one timeout tick)
            try:
                await ta
                while True:
                    await a.__anext__()
            except StopAsyncIteration:
                return True

        assert await asyncio.wait_for(drain(), 2)

    asyncio.run(main())
    assert hub.viewer_count == 0


def test_max_fps_caps_one_viewer():
    hub = FrameHub("cam")
    stop = threading.Event()

    async def main():
        got = []
        async with aclosing(hub.frames(max_fps=10, poll_timeout=0.2)) as frames:
            await asyncio.sleep(0)

            def producer():
                while not stop.is_set():
                    hub.publish(b"x")
                    time.sleep(0.005)  # ~200 fps

            t = threading.Thread(target=producer)
            t.start()
            t0 = time.monotonic()
            async for f in frames:
                if f is not None:
                    got.append(f.seq)
                if time.monotonic() - t0 >= 1.0:
                    break
        stop.set()
        t.join()
        return got

    got = asyncio.run(main())
    assert 5 <= len(got) <= 12, len(got)


def test_publish_after_loop_closed_forgets_its_viewers():
    hub = FrameHub("cam")
    loop = asyncio.new_event_loop()
    gen = hub.frames()
    task = loop.create_task(gen.__anext__())
    loop.run_until_complete(asyncio.sleep(0.01))
    assert hub.viewer_count == 1
    task.cancel()
    loop.run_until_complete(asyncio.sleep(0))
    # simulate a viewer whose cleanup never ran before its loop died
    hub._waiters[asyncio.Event()] = loop
    loop.close()
    hub.publish(b"x")  # must not raise; the dead loop's viewers are dropped
    assert hub.viewer_count == 0


def test_video_stream_route_uses_hub(monkeypatch):
    from app.core import tokens
    from app.main import app

    cam = "11111111-1111-4111-8111-111111111111"
    hub = FrameHub(cam)

    class FakeRecorder:
        pass

    rec = FakeRecorder()
    rec.hub = hub

    def producer():
        deadline = time.monotonic() + 5
        while hub.viewer_count == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        for i in range(3):
            hub.publish(f"jpeg{i}".encode())
            time.sleep(0.02)
        hub.close()

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.camera_manager, "get_or_create", lambda cid: rec)
        assert client.get("/video_stream", params={"token": "nope", "camera_id": cam}).status_code == 401

        token, _ = tokens.issue_viewer_token("stream", cam, "user-1")
        t = threading.Thread(target=producer)
        t.start()
        r = client.get("/video_stream", params={"token": token, "camera_id": cam, "max_fps": 30})
        t.join()
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("multipart/x-mixed-replace")
        assert r.content.count(b"--frame\r\n") >= 1
        assert b"jpeg2" in r.content  # newest frame always delivered
        # cleanup: hub viewer gone, /close_stream registry emptied
        assert hub.viewer_count == 0
        assert app.state.viewer_registry.count() == 0

        hub2 = FrameHub(cam, max_viewers=1)
        other_loop = asyncio.new_event_loop()
        hub2._waiters[asyncio.Event()] = other_loop  # one viewer already connected
        rec.hub = hub2
        assert client.get("/video_stream", params={"token": token, "camera_id": cam}).status_code == 503
        assert app.state.viewer_registry.count() == 0
        other_loop.close()
