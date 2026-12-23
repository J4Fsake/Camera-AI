"""Simulate N cameras pushing JPEG frames over WebSocket (same protocol as Clients/camera*.py), or
H.264 over RTSP to MediaMTX (``--mode rtsp``, same encoder settings as Clients/camera_rtsp.py).

Every camera authenticates with ``Authorization: Bearer <device token>`` (--token, env
CAMERA_DEVICE_TOKEN; the offline server accepts "bench-device-token" for every camera). Default ids
are bench_common.bench_camera_id(1..N); pass --camera-ids for real cameras (one token for all of them).

Frames come from a video file, resized to --size, looped, with a timestamp burned in (see
bench_common.burn_stamp) so sim_viewers.py can measure end-to-end latency. Pacing uses absolute
deadlines (no fixed sleep), so the send rate stays at --fps even when encoding takes time.

    python sim_cameras.py --n 4 --video C:/path/video.mp4 --fps 15 --size 640x360 \
        --server ws://127.0.0.1:8000 --duration 60 --stats out.json

RTSP mode (P2-1): one ffmpeg per camera reads the same looped, stamped frames from a pipe, encodes
libx264 (ultrafast, zerolatency, 1 s GOP, --bitrate) and publishes to
``rtsp://camera:<token>@host:8554/cam/<id>``; a tee output counts the encoded H.264 bytes, so
``mbit_s`` is the video payload, comparable to the JPEG bytes of the WS mode.

    python sim_cameras.py --mode rtsp --n 4 --video C:/path/video.mp4 --server rtsp://127.0.0.1:8554
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlsplit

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


# ---------------------------------------------------------------------------
# RTSP mode (P2-1)
# ---------------------------------------------------------------------------

def rtsp_publish_url(server: str, token: str, camera_id: str) -> str:
    parts = urlsplit(server)
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://camera:{quote(token, safe='')}@{parts.hostname}{port}/cam/{camera_id}"


def rtsp_command(args, size, url: str) -> list:
    w, h = size
    fps = args.fps
    return [
        args.ffmpeg, "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-framerate", f"{fps:g}", "-i", "pipe:0",
        "-map", "0:v", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
        "-g", str(max(1, round(fps))), "-b:v", args.bitrate, "-maxrate", args.bitrate,
        "-bufsize", args.bitrate_bufsize, "-an",
        # tee: publish over RTSP and copy the same H.264 bitstream to stdout, where it is counted.
        "-f", "tee", f"[f=rtsp:rtsp_transport=tcp]{url}|[f=h264]pipe:1",
    ]


def run_rtsp_camera(idx, camera_id, args, frames, deadline, stats, size):
    st = stats[camera_id] = {"sent": 0, "bytes": 0, "late_frames": 0, "reconnects": 0, "first_t": None}
    url = rtsp_publish_url(args.server, args.token, camera_id)
    secrets = [args.token, quote(args.token, safe="")]
    period = 1.0 / args.fps
    i = (idx * len(frames)) // max(1, len(args.camera_ids))
    while time.monotonic() < deadline:
        proc = subprocess.Popen(rtsp_command(args, size, url), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        errors = []

        def count_output():
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    return
                st["bytes"] += len(chunk)

        def read_errors():
            for raw in proc.stderr:
                line = raw.decode("utf-8", "replace").rstrip()
                for s in secrets:
                    line = line.replace(s, "***")
                errors.append(line)

        threads = [threading.Thread(target=count_output, daemon=True), threading.Thread(target=read_errors, daemon=True)]
        for t in threads:
            t.start()
        next_t = time.monotonic()
        try:
            while time.monotonic() < deadline and proc.poll() is None:
                frame = frames[i % len(frames)].copy()
                i += 1
                burn_stamp(frame, now_ms32())
                proc.stdin.write(frame.tobytes())
                st["first_t"] = st["first_t"] or time.monotonic()
                st["sent"] += 1
                next_t += period
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    st["late_frames"] += 1
                    if delay < -1.0:
                        next_t = time.monotonic()
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            for t in threads:
                t.join(timeout=2)
        if any("401" in e or "Unauthorized" in e for e in errors):
            st["auth_failed"] = True
            print(f"[sim_cameras] {camera_id}: rejected (RTSP 401), check --token", file=sys.stderr)
            return
        if time.monotonic() < deadline:
            st["reconnects"] += 1
            print(f"[sim_cameras] {camera_id}: ffmpeg exited ({proc.returncode}): "
                  f"{errors[-1] if errors else ''}; retry in 1 s", file=sys.stderr)
            time.sleep(1)


def main_rtsp(args, frames, size):
    stats = {}
    deadline = time.monotonic() + args.duration if args.duration > 0 else float("inf")
    t0 = time.monotonic()
    threads = [threading.Thread(target=run_rtsp_camera, args=(i, cid, args, frames, deadline, stats, size), daemon=True)
               for i, cid in enumerate(args.camera_ids)]
    for t in threads:
        t.start()
    for t in threads:  # Ctrl+C: daemon threads die with the process, their ffmpeg sees EOF on stdin
        while t.is_alive():
            t.join(timeout=0.5)
    end = time.monotonic()
    for st in stats.values():
        active = max(end - (st.pop("first_t") or end), 1e-6)
        st["fps"] = st["sent"] / active
        st["mbit_s"] = st["bytes"] * 8 / active / 1e6
    return {"elapsed_s": end - t0, "mode": "rtsp", "bitrate": args.bitrate, "cameras": stats}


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
    ap.add_argument("--mode", choices=["ws", "rtsp"], default="ws",
                    help="ws: JPEG over /ws_camera; rtsp: H.264 to MediaMTX (one ffmpeg per camera)")
    ap.add_argument("--server", default=None,
                    help="ws://127.0.0.1:8000 (ws mode) or rtsp://127.0.0.1:8554 (rtsp mode)")
    ap.add_argument("--bitrate", default="800k", help="rtsp mode: libx264 bitrate (Clients/camera_rtsp.py default)")
    ap.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"), help="rtsp mode: ffmpeg executable")
    ap.add_argument("--duration", type=float, default=0, help="seconds, 0 = until Ctrl+C")
    ap.add_argument("--loop-seconds", type=float, default=20, help="length of the looped clip")
    ap.add_argument("--stats", help="write a JSON summary here at the end")
    args = ap.parse_args()

    args.server = args.server or ("rtsp://127.0.0.1:8554" if args.mode == "rtsp" else "ws://127.0.0.1:8000")
    b = args.bitrate.strip().lower()
    mult = {"k": 1_000, "m": 1_000_000}.get(b[-1:])
    args.bitrate_bufsize = str(2 * (int(float(b[:-1]) * mult) if mult else int(b)))
    args.camera_ids = (args.camera_ids.split(",") if args.camera_ids
                       else [bench_camera_id(i + 1) for i in range(args.n)])
    w, h = (int(x) for x in args.size.lower().split("x"))
    frames = load_frames(args.video, (w, h), args.fps, args.start_sec, int(args.loop_seconds * args.fps))
    print(f"[sim_cameras] {len(args.camera_ids)} camera(s), {len(frames)} frames/loop, {w}x{h}@{args.fps}fps, "
          f"mode={args.mode}", flush=True)
    try:
        if args.mode == "rtsp":
            result = main_rtsp(args, frames, (w, h))
        else:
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
