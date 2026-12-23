"""Run one benchmark scenario end to end and print a markdown row for docs/BENCHMARKS.md.

Starts the offline server (run_server_offline.py), the camera simulator and the viewer simulators,
samples the server process with psutil and /metrics before/after the measurement window, and prints
the result.  Use --server-url to benchmark an already running server instead (then no CPU/RSS
sampling unless --server-pid is given; pass --camera-ids, --device-token and --access-token).

    python tools/bench/run_bench.py --scenario S2 --duration 60 --video C:/path/video.mp4
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import httpx
import psutil

from bench_common import (
    DEFAULT_DEVICE_TOKEN,
    DEFAULT_JWT_SECRET,
    bench_camera_id,
    histogram_quantiles,
    metric_sum,
    parse_metrics,
    percentile,
)

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]

# name -> (cameras, viewers per camera, AI on)
SCENARIOS = {
    "S0": (1, 0, False),  # reference, not in docs/BENCHMARKS.md's standard list: no viewers at all
    "S1": (1, 1, False),
    "S2": (1, 5, False),
    "S3": (1, 1, True),
    "S4": (4, 2, True),
}


def git_rev() -> str:
    try:
        rev = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=REPO, text=True).strip()
        return rev + ("+dirty" if dirty else "")
    except Exception:
        return "unknown"


def scrape(client: httpx.Client, base: str, token: str | None) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = client.get(f"{base}/metrics", headers=headers)
    r.raise_for_status()
    return parse_metrics(r.text)


def wait_for(fn, timeout, what):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            if fn():
                return
        except Exception as e:
            last = e
        time.sleep(0.5)
    raise SystemExit(f"timeout waiting for {what}: {last!r}")


def process_tree(pid: int) -> list[psutil.Process]:
    """The process and all its descendants (a Windows venv python.exe is a shim that spawns the real one)."""
    try:
        root = psutil.Process(pid)
        return [root] + root.children(recursive=True)
    except psutil.NoSuchProcess:
        return []


def kill_tree(p: subprocess.Popen) -> None:
    for q in reversed(process_tree(p.pid)):
        try:
            q.terminate()
        except psutil.NoSuchProcess:
            pass
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        for q in process_tree(p.pid):
            try:
                q.kill()
            except psutil.NoSuchProcess:
                pass


def batch_size_counts(before: dict, after: dict) -> dict:
    """Detector calls per batch size (upper bucket bound) between two snapshots of
    ``inference_batch_size``; empty if the server has no shared inference engine."""
    def cum(snap):
        return {float("inf") if dict(k)["le"] == "+Inf" else float(dict(k)["le"]): v
                for k, v in snap.get("inference_batch_size_bucket", {}).items()}

    b0, b1 = cum(before), cum(after)
    out, prev = {}, 0.0
    for le in sorted(b1):
        c = b1[le] - b0.get(le, 0.0)
        if c - prev > 0:
            out[le] = c - prev
        prev = c
    return out


def fmt(v, nd=1, dash="-"):
    return dash if v is None else f"{v:.{nd}f}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), help="S0-S4; or give --cameras / --viewers-per-cam / --ai")
    ap.add_argument("--cameras", type=int, help="override the scenario's camera count (P4-3 sweeps)")
    ap.add_argument("--viewers-per-cam", type=int, help="override the scenario's MJPEG viewers per camera")
    ap.add_argument("--ai", choices=["on", "off"], help="override the scenario's AI flag")
    ap.add_argument("--label", help="name of the run in the output (default: the scenario)")
    ap.add_argument("--event-log", help="offline server: JSON-lines log of events and stub sends (event_latency.py)")
    ap.add_argument("--duration", type=float, default=60, help="measurement window in seconds")
    ap.add_argument("--warmup", type=float, default=10, help="seconds of traffic before measuring")
    ap.add_argument("--video", default=os.environ.get("BENCH_VIDEO"), help="source video (or $BENCH_VIDEO)")
    ap.add_argument("--start-sec", type=float, default=50.0)
    ap.add_argument("--fps", type=float, default=15.0)
    ap.add_argument("--size", default="640x360")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--device-token", default=os.environ.get("CAMERA_DEVICE_TOKEN", DEFAULT_DEVICE_TOKEN),
                    help="device token for the camera simulators (offline server: any camera accepts the default)")
    ap.add_argument("--jwt-secret", default=DEFAULT_JWT_SECRET, help="offline server: HS256 secret for user JWTs")
    ap.add_argument("--access-token", default=os.environ.get("SUPABASE_ACCESS_TOKEN"),
                    help="real server: Supabase access token of the cameras' owner")
    ap.add_argument("--camera-ids", help="real server: comma-separated camera UUIDs (at least the scenario's count)")
    ap.add_argument("--server-url", help="use this already running server (http://host:port)")
    ap.add_argument("--server-pid", type=int, help="PID to sample when --server-url is used")
    ap.add_argument("--metrics-token", help="bearer token for /metrics, if the server requires one")
    ap.add_argument("--json", help="also write the raw result here")
    ap.add_argument("--face", choices=["on", "off"], default=None,
                    help="offline server: override face recognition for AI scenarios (A/B reference)")
    ap.add_argument("--gallery", help="offline server: dir with known_faces/ + known_face_embeddings/ to preload")
    args = ap.parse_args()
    if not args.video:
        sys.exit("--video (or $BENCH_VIDEO) is required")

    n_cam, viewers_per_cam, ai = SCENARIOS[args.scenario or "S3"]
    if not args.scenario and (args.cameras is None or args.viewers_per_cam is None or not args.ai):
        sys.exit("give --scenario, or all of --cameras, --viewers-per-cam and --ai")
    if args.cameras is not None:
        n_cam = args.cameras
    if args.viewers_per_cam is not None:
        viewers_per_cam = args.viewers_per_cam
    if args.ai:
        ai = args.ai == "on"
    label = args.label or args.scenario or f"{n_cam}cam-{viewers_per_cam}v"
    base = args.server_url or f"http://127.0.0.1:{args.port}"
    ws_base = base.replace("http://", "ws://").replace("https://", "wss://")
    if args.camera_ids:
        cam_ids = args.camera_ids.split(",")[:n_cam]
        if len(cam_ids) < n_cam:
            sys.exit(f"--camera-ids needs {n_cam} id(s) for {label}")
    else:
        cam_ids = [bench_camera_id(i + 1) for i in range(n_cam)]
    tmp = Path(tempfile.mkdtemp(prefix="bench-run-"))
    procs: list[subprocess.Popen] = []
    server_proc = None
    py = sys.executable

    bg_before = psutil.cpu_percent(interval=5)   # machine load before this run starts anything
    try:
        if not args.server_url:
            server_proc = subprocess.Popen(
                [py, str(HERE / "run_server_offline.py"), "--ai", "on" if ai else "off",
                 "--port", str(args.port), "--device-token", args.device_token,
                 "--jwt-secret", args.jwt_secret,
                 *(["--face", args.face] if args.face else []),
                 *(["--event-log", args.event_log] if args.event_log else []),
                 *(["--gallery", args.gallery] if args.gallery else [])],
                cwd=REPO / "CameraServer")
            procs.append(server_proc)
            pid = server_proc.pid
        else:
            pid = args.server_pid

        client = httpx.Client(timeout=10)
        wait_for(lambda: scrape(client, base, args.metrics_token), 180, "server /metrics")

        cams_stats = tmp / "cams.json"
        cams = subprocess.Popen(
            [py, str(HERE / "sim_cameras.py"), "--camera-ids", ",".join(cam_ids), "--token", args.device_token,
             "--video", args.video,
             "--start-sec", str(args.start_sec), "--fps", str(args.fps), "--size", args.size,
             "--server", ws_base, "--duration", str(args.warmup + args.duration + 20),
             "--stats", str(cams_stats)], cwd=HERE)
        procs.append(cams)

        # Wait until every camera's recorder exists and processes frames (loads the models on first
        # connect, which can take several seconds), then warm up.
        def all_cams_flowing():
            m = scrape(client, base, args.metrics_token)
            return all(metric_sum(m, "camera_frames_processed_total", camera=c) > 5 for c in cam_ids)
        wait_for(all_cams_flowing, 180, "camera frames to flow")
        time.sleep(args.warmup)

        # Viewers run for exactly the measurement window.
        view_stats = []
        for cid in cam_ids if viewers_per_cam else []:
            path = tmp / f"view-{cid}.json"
            view_stats.append(path)
            viewer_auth = (["--access-token", args.access_token] if args.access_token
                           else ["--jwt-secret", args.jwt_secret])
            procs.append(subprocess.Popen(
                [py, str(HERE / "sim_viewers.py"), "--m", str(viewers_per_cam), "--camera-id", cid,
                 *viewer_auth, "--server", base, "--duration", str(args.duration),
                 "--stats", str(path)], cwd=HERE))
        time.sleep(3)  # let viewers connect before the window starts

        before = scrape(client, base, args.metrics_token)
        t0 = time.monotonic()
        sampled = process_tree(pid) if pid else []
        for q in sampled:
            q.cpu_percent(None)
        cpu_samples, rss_samples, api_ms, sys_samples = [], [], [], []
        psutil.cpu_percent(None)
        while time.monotonic() - t0 < args.duration - 3:
            time.sleep(1)
            sys_samples.append(psutil.cpu_percent(None))
            if sampled:
                cpu_samples.append(sum(q.cpu_percent(None) for q in sampled))
                rss_samples.append(sum(q.memory_info().rss for q in sampled) / 2**20)
            # event-loop responsiveness while streaming: a plain API request (served by the same loop)
            t_api = time.perf_counter()
            try:
                client.get(f"{base}/openapi.json").raise_for_status()
                api_ms.append((time.perf_counter() - t_api) * 1000)
            except httpx.HTTPError:
                api_ms.append(float("inf"))
        after = scrape(client, base, args.metrics_token)
        window = time.monotonic() - t0

        for p in procs[1 if server_proc else 0:]:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                kill_tree(p)

        cam_json = json.loads(cams_stats.read_text()) if cams_stats.exists() else {"cameras": {}}
        views = [json.loads(p.read_text()) for p in view_stats if p.exists()]

        # ---- derive numbers ----
        processed = [metric_sum(after, "camera_frames_processed_total", camera=c)
                     - metric_sum(before, "camera_frames_processed_total", camera=c) for c in cam_ids]
        received = sum(metric_sum(after, "camera_frames_received_total", camera=c)
                       - metric_sum(before, "camera_frames_received_total", camera=c) for c in cam_ids)
        dropped = sum(metric_sum(after, "camera_frames_dropped_total", camera=c)
                      - metric_sum(before, "camera_frames_dropped_total", camera=c) for c in cam_ids)
        fps_cam = sum(processed) / len(cam_ids) / window
        n_det, (det50, det95) = histogram_quantiles(before, after, "pipeline_stage_seconds", "detect")
        n_enc, (enc50, enc95) = histogram_quantiles(before, after, "pipeline_stage_seconds", "encode_mjpeg")
        _, (trk50, trk95) = histogram_quantiles(before, after, "pipeline_stage_seconds", "track")
        n_face, (fac50, fac95) = histogram_quantiles(before, after, "pipeline_stage_seconds", "face")
        face_dropped = metric_sum(after, "face_dropped_total") - metric_sum(before, "face_dropped_total")
        _, (rec50, rec95) = histogram_quantiles(before, after, "pipeline_stage_seconds", "record")
        _, (dec50, dec95) = histogram_quantiles(before, after, "pipeline_stage_seconds", "decode")
        # Shared inference engine (P1-5; absent on older servers): wait before the batch, batch sizes.
        n_wait, (wait50, wait95) = histogram_quantiles(before, after, "inference_wait_seconds", None)
        batch_hist = batch_size_counts(before, after)
        mj_frames = sum(metric_sum(after, "mjpeg_frames_sent_total", camera=c)
                        - metric_sum(before, "mjpeg_frames_sent_total", camera=c) for c in cam_ids)
        notif = metric_sum(after, "notifications_total") - metric_sum(before, "notifications_total")
        cam_in = [c["mbit_s"] for c in cam_json["cameras"].values()]
        lat50 = [v["latency_p50_ms"] for v in views if v.get("latency_p50_ms") is not None]
        lat95 = [v["latency_p95_ms"] for v in views if v.get("latency_p95_ms") is not None]
        def ms(x):
            return None if x is None else x * 1000

        cpu = sum(cpu_samples) / len(cpu_samples) if cpu_samples else None
        rss = max(rss_samples) if rss_samples else None
        uniq = [v["unique_fps_per_viewer"] for v in views]
        raw = [v["raw_fps_per_viewer"] for v in views]

        inference = (f"{fmt(ms(det50))} / {fmt(ms(det95))}" if n_det else "-")
        face_on = ai and args.face != "off"
        notes = [f"{args.duration:.0f} s, {n_cam} cam, {viewers_per_cam * n_cam} viewer, AI {'on' if ai else 'off'}"
                 + ("" if not ai else f", face {'on' if face_on else 'off'}")
                 + (f", gallery {Path(args.gallery).name}" if args.gallery else "")]
        sys_cpu = sum(sys_samples) / len(sys_samples) if sys_samples else None
        notes.append(f"machine CPU before the run {bg_before:.0f} %, during {fmt(sys_cpu, 0)} % of 100")
        notes.append(f"decode p50 {fmt(ms(dec50), 2)} ms")
        notes.append(f"encode_mjpeg p50/p95 {fmt(ms(enc50))}/{fmt(ms(enc95))} ms, "
                     f"{n_enc:.0f} encodes / {sum(processed):.0f} frames processed")
        if n_cam > 1:
            per_cam = [p / window for p in processed]
            notes.append(f"fps per cam min/max {min(per_cam):.1f}/{max(per_cam):.1f}, "
                         f"total {sum(per_cam):.1f} fps")
        if n_wait:
            notes.append(f"inference wait p50/p95 {fmt(ms(wait50))}/{fmt(ms(wait95))} ms")
        if batch_hist:
            n_batches = sum(batch_hist.values())
            mean = sum(k * v for k, v in batch_hist.items()) / n_batches
            dist = ", ".join(f"{k:g}: {v / n_batches:.0%}" for k, v in sorted(batch_hist.items()))
            notes.append(f"batch size mean {mean:.2f} ({dist}; {n_batches:.0f} detector calls)")
        if n_det:
            notes.append(f"track p50/p95 {fmt(ms(trk50))}/{fmt(ms(trk95))} ms")
        if fac50 is not None:
            notes.append(f"face p50/p95 {fmt(ms(fac50))}/{fmt(ms(fac95))} ms ({n_face:.0f} crops)")
        if face_dropped:
            notes.append(f"{face_dropped:.0f} face crops dropped")
        notes.append(f"record p50 {fmt(ms(rec50), 2)} ms")
        if uniq:
            notes.append(f"viewer fps raw {sum(raw)/len(raw):.0f} / unique {sum(uniq)/len(uniq):.1f}")
            notes.append(f"MJPEG {mj_frames / window:.0f} frames/s sent")
        notes.append(f"dropped {dropped:.0f}/{received:.0f} frames")
        if notif:
            notes.append(f"{notif:.0f} notifications")
        if api_ms:
            notes.append(f"GET /openapi.json p50/max {percentile(api_ms, 0.5):.0f}/{max(api_ms):.0f} ms")

        latency = (f"{fmt(sum(lat50)/len(lat50), 0)} / {fmt(sum(lat95)/len(lat95), 0)} ms" if lat50 else "-")
        row = (f"| {date.today().isoformat()} | {git_rev()} | {label} | {fps_cam:.1f} | {inference} | "
               f"{fmt(cpu, 0)} | {fmt(rss, 0)} | {fmt(sum(cam_in) / len(cam_in) if cam_in else None, 2)} Mbit/s | "
               f"{latency} | {'; '.join(notes)} |")
        print()
        print(row)
        if args.json:
            Path(args.json).write_text(json.dumps({
                "scenario": label, "row": row, "window_s": window, "cpu_samples": cpu_samples,
                "cpu_mean": cpu, "rss_peak_mb": rss, "fps_per_cam": fps_cam, "detect_p50_ms": ms(det50),
                "detect_p95_ms": ms(det95), "latency_p50_ms": (sum(lat50) / len(lat50) if lat50 else None),
                "latency_p95_ms": (sum(lat95) / len(lat95) if lat95 else None),
                "ingest_mbit_s": (sum(cam_in) / len(cam_in) if cam_in else None),
                "machine_cpu_before": bg_before, "machine_cpu_during": sys_cpu,
                "cameras_n": n_cam, "viewers_per_cam": viewers_per_cam, "ai": ai,
                "rss_samples": rss_samples, "cameras": cam_json, "viewers": views}, indent=2))
    finally:
        for p in reversed(procs):
            kill_tree(p)


if __name__ == "__main__":
    main()
