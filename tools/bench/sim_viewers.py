"""Simulate M MJPEG viewers of one camera and report received fps / bandwidth / latency.

Each viewer trades a user JWT for a short-lived stream token (POST /cameras/{id}/stream-token,
P0-4) and opens GET /video_stream?camera_id=&token= with httpx. The JWT is --access-token (a real
Supabase access token, env SUPABASE_ACCESS_TOKEN) or, for the offline server, minted locally from
--jwt-secret. The stream is parsed frame by frame:
  * raw fps    = every multipart part received
  * unique fps = parts whose JPEG bytes differ from the previous one (before P1-1 the server re-sent
                 the same last_drawn_frame in a busy loop, so raw fps >> unique fps; see PERF-1)
  * latency    = now - burned-in send timestamp (sim_cameras.py), sampled on the first
                 --latency-viewers viewers at most --latency-hz times per second each, to keep the
                 simulator itself cheap.

    python sim_viewers.py --m 5 --camera-id 00000000-0000-4000-8000-000000000001 \
        --server http://127.0.0.1:8000 --duration 30
"""

import argparse
import asyncio
import json
import os
import sys
import time
import zlib

import cv2
import httpx
import numpy as np

from bench_common import (
    DEFAULT_JWT_SECRET,
    OFFLINE_SUPABASE_URL,
    latency_ms,
    mint_access_token,
    now_ms32,
    percentile,
    read_stamp,
)

BOUNDARY = b"--frame\r\n"
HEADER_END = b"\r\n\r\n"


def next_part(buf: bytearray):
    """Cut one JPEG out of ``buf`` (or return None). Uses Content-Length when the server sends it
    (P1-1+), otherwise waits for the next boundary (older servers: adds one frame interval of delay)."""
    a = buf.find(BOUNDARY)
    if a < 0:
        del buf[:-len(BOUNDARY)]
        return None
    if a:
        del buf[:a]
    h = buf.find(HEADER_END)
    if h < 0:
        return None
    headers = bytes(buf[len(BOUNDARY):h]).lower()
    body = h + len(HEADER_END)
    length = None
    for line in headers.split(b"\r\n"):
        if line.startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
    if length is not None:
        if len(buf) < body + length:
            return None
        jpeg = bytes(buf[body:body + length])
        del buf[:body + length]
        return jpeg
    b = buf.find(b"\r\n--frame", body)
    if b < 0:
        return None
    jpeg = bytes(buf[body:b])
    del buf[:b + 2]
    return jpeg


async def stream_token(args, access_token) -> str:
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(f"{args.server}/cameras/{args.camera_id}/stream-token",
                         headers={"Authorization": f"Bearer {access_token}"})
        r.raise_for_status()
        return r.json()["token"]


async def viewer(idx, args, token, deadline, start_evt, stats):
    st = stats[idx] = {"parts": 0, "unique": 0, "bytes": 0, "lat_ms": [], "errors": 0}
    track_latency = idx < args.latency_viewers
    last_crc = None
    last_sample = 0.0
    buf = bytearray()
    url = f"{args.server}/video_stream"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None)) as client:
            async with client.stream("GET", url, params={"token": token, "camera_id": args.camera_id}) as resp:
                if resp.status_code != 200:
                    st["errors"] += 1
                    print(f"[sim_viewers] viewer {idx}: HTTP {resp.status_code}", file=sys.stderr)
                    return
                async for chunk in resp.aiter_bytes():
                    if time.monotonic() >= deadline:
                        break
                    st["bytes"] += len(chunk)
                    buf += chunk
                    while True:
                        jpeg = next_part(buf)
                        if jpeg is None:
                            break
                        st["parts"] += 1
                        crc = zlib.crc32(jpeg)
                        fresh = crc != last_crc
                        last_crc = crc
                        if fresh:
                            st["unique"] += 1
                        now = time.monotonic()
                        if track_latency and fresh and now - last_sample >= 1.0 / args.latency_hz:
                            last_sample = now
                            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
                            stamp = read_stamp(img) if img is not None else None
                            if stamp is not None:
                                lat = latency_ms(stamp, now_ms32())
                                if lat < 60_000:  # discard garbage decodes
                                    st["lat_ms"].append(lat)
    except Exception as e:
        st["errors"] += 1
        print(f"[sim_viewers] viewer {idx}: {e!r}", file=sys.stderr)


async def main_async(args):
    access_token = args.access_token or mint_access_token(args.jwt_secret, args.issuer)
    # One stream token per viewer, like separate browser tabs (each is only checked at connect time).
    tokens = await asyncio.gather(*[stream_token(args, access_token) for _ in range(args.m)])
    stats = {}
    t0 = time.monotonic()
    deadline = t0 + args.duration if args.duration > 0 else float("inf")

    async def bounded(i):
        # The deadline is also enforced when no bytes arrive: since P1-1 the server sends nothing while the
        # camera is idle (it used to re-send the last frame forever), so a blocked read must not hang us.
        if deadline == float("inf"):
            return await viewer(i, args, tokens[i], deadline, None, stats)
        try:
            await asyncio.wait_for(viewer(i, args, tokens[i], deadline, None, stats), deadline - time.monotonic() + 0.5)
        except asyncio.TimeoutError:
            pass

    await asyncio.gather(*[bounded(i) for i in range(args.m)])
    elapsed = time.monotonic() - t0
    lat = [x for s in stats.values() for x in s["lat_ms"]]
    out = {
        "elapsed_s": elapsed, "viewers": args.m, "camera_id": args.camera_id,
        "raw_fps_per_viewer": sum(s["parts"] for s in stats.values()) / elapsed / args.m,
        "unique_fps_per_viewer": sum(s["unique"] for s in stats.values()) / elapsed / args.m,
        "mbit_s_per_viewer": sum(s["bytes"] for s in stats.values()) * 8 / elapsed / 1e6 / args.m,
        "latency_samples": len(lat),
        "latency_p50_ms": percentile(lat, 0.5), "latency_p95_ms": percentile(lat, 0.95),
        "errors": sum(s["errors"] for s in stats.values()),
    }
    # best-effort: stop any viewer still open on the server
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            for token in tokens:
                await c.post(f"{args.server}/close_stream", json={"token": token},
                             headers={"Authorization": f"Bearer {access_token}"})
    except Exception:
        pass
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m", type=int, default=1, help="number of viewers")
    ap.add_argument("--camera-id", required=True)
    ap.add_argument("--access-token", default=os.environ.get("SUPABASE_ACCESS_TOKEN"),
                    help="real Supabase access token of the camera owner (env SUPABASE_ACCESS_TOKEN)")
    ap.add_argument("--jwt-secret", default=DEFAULT_JWT_SECRET,
                    help="offline server only: HS256 secret to mint a bench JWT when no --access-token")
    ap.add_argument("--issuer", default=f"{OFFLINE_SUPABASE_URL}/auth/v1", help="iss claim of the minted JWT")
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--duration", type=float, default=30, help="seconds, 0 = until Ctrl+C")
    ap.add_argument("--latency-viewers", type=int, default=1)
    ap.add_argument("--latency-hz", type=float, default=5.0)
    ap.add_argument("--stats", help="write a JSON summary here at the end")
    args = ap.parse_args()
    try:
        out = asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return
    print(f"[sim_viewers] {args.camera_id}: raw {out['raw_fps_per_viewer']:.1f} fps, "
          f"unique {out['unique_fps_per_viewer']:.1f} fps, {out['mbit_s_per_viewer']:.2f} Mbit/s per viewer, "
          f"latency p50/p95 = {out['latency_p50_ms']}/{out['latency_p95_ms']} ms "
          f"({out['latency_samples']} samples), errors={out['errors']}")
    if args.stats:
        with open(args.stats, "w") as f:
            json.dump(out, f, indent=2)


if __name__ == "__main__":
    main()
