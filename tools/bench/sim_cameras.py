"""Simulate N cameras pushing JPEG frames over WebSocket (same protocol as Clients/camera*.py).

Every camera authenticates with ``Authorization: Bearer <device token>`` (--token, env
CAMERA_DEVICE_TOKEN; the offline server accepts "bench-device-token" for every camera). Default ids
are bench_common.bench_camera_id(1..N); pass --camera-ids for real cameras (one token for all of them).

Frames come from a video file, resized to --size, looped, with a timestamp burned in (see
bench_common.burn_stamp) so sim_viewers.py can measure end-to-end latency. Pacing uses absolute
deadlines (no fixed sleep), so the send rate stays at --fps even when encoding takes time.

    python sim_cameras.py --n 4 --video C:/path/video.mp4 --fps 15 --size 640x360 \
        --server ws://127.0.0.1:8000 --duration 60 --stats out.json
"""

import argparse
import asyncio
import json
import os
import sys
import time

import cv2
import websockets

from bench_common import DEFAULT_DEVICE_TOKEN, bench_camera_id, burn_stamp, now_ms32


def load_frames(video: str, size, fps: float, start_sec: float, max_frames: int):
    """Decode up to ``max_frames`` frames resampled to ``fps``, resized to ``size`` (BGR)."""
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        sys.exit(f"cannot open video: {video}")
    src_fps = cap.get(cv2.CAP_PROP_FPS) or fps
    if start_sec:
        cap.set(cv2.CAP_PROP_POS_MSEC, start_sec * 1000)
    step = src_fps / fps
    frames, acc, wanted = [], 0.0, 0.0
    while len(frames) < max_frames:
        ok, frame = cap.read()
        if not ok:
            if not frames:
                sys.exit("video has no frames after start offset")
            break
        if acc >= wanted:
            frames.append(cv2.resize(frame, size, interpolation=cv2.INTER_AREA))
            wanted += step
        acc += 1
    cap.release()
    return frames


async def run_camera(idx, camera_id, url, token, frames, fps, quality, deadline, stats):
    st = stats[camera_id] = {"sent": 0, "bytes": 0, "late_frames": 0, "reconnects": 0, "first_t": None}
    period = 1.0 / fps
    offset = (idx * len(frames)) // max(1, stats["_n"])  # de-correlate cameras
    i = offset
    while time.monotonic() < deadline:
        try:
            async with websockets.connect(f"{url}/ws_camera/{camera_id}", max_size=None, compression=None,
                                          additional_headers={"Authorization": f"Bearer {token}"}) as ws:
                next_t = time.monotonic()
                while time.monotonic() < deadline:
                    frame = frames[i % len(frames)].copy()
                    i += 1
                    burn_stamp(frame, now_ms32())
                    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
                    data = buf.tobytes()
                    await ws.send(data)
                    st["first_t"] = st["first_t"] or time.monotonic()
                    st["sent"] += 1
                    st["bytes"] += len(data)
                    next_t += period
                    delay = next_t - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                    else:
                        st["late_frames"] += 1
                        if delay < -1.0:  # fell far behind (stall): resync instead of bursting
                            next_t = time.monotonic()
                return
        except websockets.exceptions.InvalidStatus as e:
            if e.response.status_code in (401, 403):  # wrong token / unknown camera: retrying cannot help
                st["auth_failed"] = True
                print(f"[sim_cameras] {camera_id}: rejected (HTTP {e.response.status_code}), check --token",
                      file=sys.stderr)
                return
            st["reconnects"] += 1
            await asyncio.sleep(1)
        except Exception as e:  # server not up yet / dropped: retry
            st["reconnects"] += 1
            print(f"[sim_cameras] {camera_id}: {e!r}, retry in 1 s", file=sys.stderr)
            await asyncio.sleep(1)


async def main_async(args, frames):
    w = len(args.camera_ids)
    stats = {"_n": w}
    deadline = time.monotonic() + args.duration if args.duration > 0 else float("inf")
    t0 = time.monotonic()
    await asyncio.gather(*[
        run_camera(i, cid, args.server, args.token, frames, args.fps, args.quality, deadline, stats)
        for i, cid in enumerate(args.camera_ids)
    ])
    end = time.monotonic()
    elapsed = end - t0
    stats.pop("_n")
    for cid, st in stats.items():
        # rate over the time actually spent sending (excludes websocket connect / model load wait)
        active = max(end - (st.pop("first_t") or end), 1e-6)
        st["fps"] = st["sent"] / active
        st["mbit_s"] = st["bytes"] * 8 / active / 1e6
    return {"elapsed_s": elapsed, "cameras": stats}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=1)
    ap.add_argument("--camera-ids", help="comma-separated camera UUIDs (overrides --n)")
    ap.add_argument("--token", default=os.environ.get("CAMERA_DEVICE_TOKEN", DEFAULT_DEVICE_TOKEN),
                    help="device token (env CAMERA_DEVICE_TOKEN)")
    ap.add_argument("--video", required=True)
    ap.add_argument("--start-sec", type=float, default=50.0)
    ap.add_argument("--fps", type=float, default=15.0)
    ap.add_argument("--size", default="640x360")
    ap.add_argument("--quality", type=int, default=80, help="JPEG quality (Clients/ use 80)")
    ap.add_argument("--server", default="ws://127.0.0.1:8000")
    ap.add_argument("--duration", type=float, default=0, help="seconds, 0 = until Ctrl+C")
    ap.add_argument("--loop-seconds", type=float, default=20, help="length of the looped clip")
    ap.add_argument("--stats", help="write a JSON summary here at the end")
    args = ap.parse_args()

    args.camera_ids = (args.camera_ids.split(",") if args.camera_ids
                       else [bench_camera_id(i + 1) for i in range(args.n)])
    w, h = (int(x) for x in args.size.lower().split("x"))
    frames = load_frames(args.video, (w, h), args.fps, args.start_sec, int(args.loop_seconds * args.fps))
    print(f"[sim_cameras] {len(args.camera_ids)} camera(s), {len(frames)} frames/loop, {w}x{h}@{args.fps}fps",
          flush=True)
    try:
        result = asyncio.run(main_async(args, frames))
    except KeyboardInterrupt:
        return
    for cid, st in result["cameras"].items():
        print(f"[sim_cameras] {cid}: sent={st['sent']} fps={st['fps']:.2f} "
              f"{st['mbit_s']:.2f} Mbit/s late={st['late_frames']}")
    if args.stats:
        with open(args.stats, "w") as f:
            json.dump(result, f, indent=2)


if __name__ == "__main__":
    main()
