"""Measure the AI worker (P2-2) on a running stack: FPS, latency, Redis output, zone-update delay.

    python tools/bench/worker_bench.py --camera-id <uuid> --duration 60 \\
        --worker-metrics http://127.0.0.1:9100/metrics --redis-url redis://127.0.0.1:6379/0 [--worker-pid N]

Over the window (deltas of the worker's /metrics):
  * pipeline FPS = camera_frames_processed_total / s; RTSP frames decoded / s; frames replaced before use;
  * detect stage p50/p95 (shared InferenceEngine), frame → XADD latency p50/p95 (detection_latency_seconds);
  * consumer side (what P2-4's relay sees): entries read with XREAD BLOCK, age = arrival - entry ts p50/p95;
  * CPU % (sum over cores, 100 = one core) and peak RSS of ``--worker-pid``'s process tree (psutil).

``--zone-test N`` (needs ``run_server_offline.py --zones-file F --redis-url ...`` and the worker started with
the same ``--zones-file F``): N times, write a different zone into F, ``POST /update_zone`` on the API and
time (a) until the worker counted the message as applied (``control_messages_total{role="applied"}``,
polled every ~5 ms: pub/sub delivery + ``set_zones``) and (b) until the first ``detections`` entry that
shows a track inside the new zone (needs people in view, so (b) also waits for someone to walk in).
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import (  # noqa: E402
    DEFAULT_JWT_SECRET, OFFLINE_SUPABASE_URL, histogram_quantiles, metric_sum, mint_access_token, parse_metrics,
    percentile,
)

FULL = {"id": "full-frame", "name": "full", "polygon_points": [[0, 0], [1, 0], [1, 1.01], [0, 1.01]]}
BAND = {"id": "bench-zone", "name": "bench",
        "polygon_points": [[0.25, 0.05], [0.75, 0.05], [0.75, 1.01], [0.25, 1.01]]}


def scrape(url: str) -> dict:
    return parse_metrics(httpx.get(url, timeout=5).text)


def ms(v):
    return None if v is None else round(v * 1000, 1)


def zone_test(args, r, stream):
    token = mint_access_token(args.jwt_secret, f"{OFFLINE_SUPABASE_URL}/auth/v1")
    zones_file = Path(args.zones_file)
    results, applied_ms = [], []

    def applied_count():
        return metric_sum(scrape(args.worker_metrics), "control_messages_total", type="zones_updated", role="applied")

    for i in range(args.zone_test):
        zone = FULL if i % 2 == 0 else BAND
        other = BAND if zone is FULL else FULL
        zones_file.write_text(json.dumps([zone]), encoding="utf-8")
        last_id = r.xrevrange(stream, count=1)
        last_id = last_id[0][0] if last_id else "0-0"
        n0 = applied_count()
        t0 = time.time()
        resp = httpx.post(f"{args.api}/update_zone", json={"camera_id": args.camera_id},
                          headers={"Authorization": f"Bearer {token}"}, timeout=5)
        resp.raise_for_status()
        applied = None
        while time.time() - t0 < 5 and applied is None:
            if applied_count() > n0:
                applied = round((time.time() - t0) * 1000, 1)
            else:
                time.sleep(0.005)
        applied_ms.append(applied)
        seen = None
        deadline = t0 + 10
        while time.time() < deadline and seen is None:
            for _, entries in r.xread({stream: last_id}, block=500) or []:
                for entry_id, fields in entries:
                    last_id = entry_id
                    tracks = json.loads(fields[b"tracks"])
                    zones = {z for t in tracks for z in t["zones"]}
                    if zone["id"] in zones and other["id"] not in zones:
                        seen = time.time()
                        break
        results.append(None if seen is None else round((seen - t0) * 1000, 1))
        print(f"zone update {i + 1}: applied by the worker after {applied} ms, {zone['id']} visible after "
              f"{'timeout' if seen is None else f'{results[-1]} ms'} (POST {resp.json()})", flush=True)
        time.sleep(1.0)
    zones_file.write_text(json.dumps([BAND]), encoding="utf-8")
    return {"applied_ms": applied_ms, "visible_ms": results}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--camera-id", required=True)
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--worker-metrics", default="http://127.0.0.1:9100/metrics")
    ap.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    ap.add_argument("--worker-pid", type=int, default=None)
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--jwt-secret", default=DEFAULT_JWT_SECRET)
    ap.add_argument("--zones-file", default=None)
    ap.add_argument("--zone-test", type=int, default=0)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    import redis

    r = redis.Redis.from_url(args.redis_url)
    stream = f"detections:{args.camera_id}"
    cam = args.camera_id

    procs = []
    if args.worker_pid:
        import psutil

        root = psutil.Process(args.worker_pid)
        procs = [root, *root.children(recursive=True)]
        for p in procs:
            p.cpu_percent(None)

    before = scrape(args.worker_metrics)
    t_start = time.time()
    last = r.xrevrange(stream, count=1)
    last_id = last[0][0] if last else "$"
    ages, entries_n, tracks_n, detect_n = [], 0, 0, 0
    cpu, rss = [], []
    next_sample = t_start + 1
    while time.time() - t_start < args.duration:
        for _, entries in r.xread({stream: last_id}, block=500, count=100) or []:
            now = time.time()
            for entry_id, fields in entries:
                last_id = entry_id
                entries_n += 1
                ages.append(now - float(fields[b"ts"]))
                tracks_n += len(json.loads(fields[b"tracks"]))
                detect_n += fields.get(b"detect") == b"1"
        if procs and time.time() >= next_sample:
            next_sample += 1
            cpu.append(sum(p.cpu_percent(None) for p in procs if p.is_running()))
            rss.append(sum(p.memory_info().rss for p in procs if p.is_running()) / 2**20)
    elapsed = time.time() - t_start
    after = scrape(args.worker_metrics)

    def delta(name, **match):
        return metric_sum(after, name, **match) - metric_sum(before, name, **match)

    _, det = histogram_quantiles(before, after, "pipeline_stage_seconds", "detect")
    _, lat = histogram_quantiles(before, after, "detection_latency_seconds", None)
    res = {
        "camera": cam, "seconds": round(elapsed, 1),
        "pipeline_fps": round(delta("camera_frames_processed_total", camera=cam) / elapsed, 2),
        "rtsp_fps": round(delta("camera_frames_received_total", camera=cam) / elapsed, 2),
        "source_replaced": int(delta("camera_frames_dropped_total", camera=cam, stage="source_replaced")),
        "detect_p50_ms": ms(det[0]), "detect_p95_ms": ms(det[1]),
        "frame_to_xadd_p50_ms": ms(lat[0]), "frame_to_xadd_p95_ms": ms(lat[1]),
        "published": int(delta("redis_published_total", stream="detections")),
        "publish_errors": int(delta("redis_publish_errors_total", stream="detections")),
        "entries_read": entries_n, "entries_per_s": round(entries_n / elapsed, 2),
        "detect_entries": detect_n, "tracks_per_entry": round(tracks_n / entries_n, 2) if entries_n else 0,
        "consumer_age_p50_ms": ms(percentile(ages, 0.5)), "consumer_age_p95_ms": ms(percentile(ages, 0.95)),
        "events_published": int(delta("redis_published_total", stream="events")),
        "cpu_percent": round(statistics.mean(cpu), 0) if cpu else None,
        "rss_peak_mb": round(max(rss), 0) if rss else None,
        "xlen": r.xlen(stream),
    }
    if args.zone_test:
        if not args.zones_file:
            ap.error("--zone-test needs --zones-file")
        res["zone_update_ms"] = zone_test(args, r, stream)
    print(json.dumps(res, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(res, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
