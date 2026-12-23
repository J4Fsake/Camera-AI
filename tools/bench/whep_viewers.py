"""P4-3: M light WebRTC (WHEP) viewers of one camera without a browser (aiortc), for load tests where M
headless-Edge instances would saturate the very machine that runs the server (S6: 20 viewers on a
6-core laptop).

Each viewer trades a user JWT for a stream token (``POST /cameras/{id}/stream-token``), opens a WHEP
session on MediaMTX like ``Website/pi-cam-dash/src/lib/whep.ts`` and keeps decoding the H.264 video
(aiortc/PyAV, software). Every ``--latency-every``-th frame of the first ``--latency-viewers`` viewers
is converted and its burned-in stamp (``sim_cameras.py``) read: "frame decoded in Python - stamp", which
is the glass-to-glass figure without browser presentation (smaller than the Edge measurement by the
compositor delay, ~1 frame).

    python whep_viewers.py --m 19 --camera-id 00000000-0000-4000-8000-000000000001 \\
        --server http://127.0.0.1:8000 --duration 70 --stats out.json
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import (  # noqa: E402
    DEFAULT_JWT_SECRET,
    OFFLINE_SUPABASE_URL,
    latency_ms,
    mint_access_token,
    percentile,
    read_stamp,
)


async def open_session(args, jwt):
    from aiortc import RTCPeerConnection, RTCSessionDescription

    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(f"{args.server}/cameras/{args.camera_id}/stream-token",
                         headers={"Authorization": f"Bearer {jwt}"})
        r.raise_for_status()
        data = r.json()
        whep = (data.get("live") or {}).get("whep_url")
        if not whep:
            raise RuntimeError("server offers no WHEP url (not media_server mode?)")
        whep = httpx.URL(args.server).join(whep)
        pc = RTCPeerConnection()
        track_future = asyncio.get_running_loop().create_future()   # `track` fires inside setRemoteDescription

        @pc.on("track")
        def on_track(track):
            if not track_future.done():
                track_future.set_result(track)

        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        r = await c.post(str(whep), content=pc.localDescription.sdp,
                         headers={"Authorization": f"Bearer {data['token']}", "Content-Type": "application/sdp"})
        r.raise_for_status()
        await pc.setRemoteDescription(RTCSessionDescription(sdp=r.text, type="answer"))
        return pc, track_future


async def viewer(idx, args, jwt, deadline, stats):
    st = stats[idx] = {"frames": 0, "lat_ms": [], "error": None}
    measure = idx < args.latency_viewers
    try:
        pc, track_future = await open_session(args, jwt)
    except Exception as e:  # noqa: BLE001 - reported in the stats
        st["error"] = repr(e)
        return
    try:
        track = await asyncio.wait_for(track_future, 15)
        n = 0
        while time.time() < deadline:
            frame = await asyncio.wait_for(track.recv(), 10)
            n += 1
            if time.time() >= args.window_start:
                st["frames"] += 1
                if measure and n % args.latency_every == 0:
                    stamp = read_stamp(frame.to_ndarray(format="bgr24"))
                    if stamp is not None:
                        lat = latency_ms(stamp)
                        if lat < 5000:
                            st["lat_ms"].append(lat)
    except Exception as e:  # noqa: BLE001
        st["error"] = repr(e)
    finally:
        await pc.close()


async def main_async(args):
    jwt = mint_access_token(args.jwt_secret, f"{OFFLINE_SUPABASE_URL}/auth/v1")
    stats = {}
    t0 = time.time()
    deadline = t0 + args.duration
    args.window_start = t0 + args.warmup
    tasks = []
    for i in range(args.m):
        tasks.append(asyncio.create_task(viewer(i, args, jwt, deadline, stats)))
        await asyncio.sleep(args.stagger)
    await asyncio.gather(*tasks)
    window = args.duration - args.warmup
    lat = [x for s in stats.values() for x in s["lat_ms"]]
    out = {
        "viewers": args.m, "window_s": window,
        "fps_per_viewer": [round(s["frames"] / window, 2) for s in stats.values()],
        "errors": [s["error"] for s in stats.values() if s["error"]],
        "latency_p50_ms": percentile(lat, 0.5), "latency_p95_ms": percentile(lat, 0.95), "latency_n": len(lat),
    }
    print(json.dumps(out, indent=2))
    if args.stats:
        Path(args.stats).write_text(json.dumps(out, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m", type=int, default=1)
    ap.add_argument("--camera-id", required=True)
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--duration", type=float, default=40, help="seconds from start to stop (incl. warmup)")
    ap.add_argument("--warmup", type=float, default=10, help="seconds not counted at the start")
    ap.add_argument("--jwt-secret", default=DEFAULT_JWT_SECRET)
    ap.add_argument("--latency-viewers", type=int, default=1, help="viewers that read the stamp")
    ap.add_argument("--latency-every", type=int, default=3, help="read the stamp of every n-th frame")
    ap.add_argument("--stagger", type=float, default=0.15, help="seconds between viewer starts")
    ap.add_argument("--stats")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
