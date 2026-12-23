"""P4-3: benchmark the media_server architecture (MediaMTX + Redis + api + AI worker + event consumer in
docker compose, Supabase and the notification senders stubbed: tools/bench/compose.bench.yml) with N
simulated RTSP cameras and M WebRTC viewers per camera (headless Edge, ``live_latency.mjs``).

    python tools/bench/run_stack_bench.py --scenario S3 --video C:/path/video.mp4 --out docs/bench-results/S3.json
    python tools/bench/run_stack_bench.py --cameras 8 --viewers 0 --ai on        # S5 point
    python tools/bench/run_stack_bench.py --cameras 1 --viewers 20 --ai on       # S6

Per run: (re)creates the compose stack (``--stack fresh``, default; ``reuse`` keeps a running one), starts
``sim_cameras.py --mode rtsp``, waits until the worker processes every camera, warms up, then measures a
window. Samplers run all the time and are cut to the window afterwards: worker ``/metrics`` (1 Hz), ``docker
stats`` of the stack (~0.4 Hz), system CPU and the CPU of the processes this script started (cameras,
ffmpeg, node, Edge) (1 Hz). The window is ``--duration`` s after ``--warmup`` s, or the viewers' own window
(``live_latency.mjs`` reports it).

Reading the numbers (see docs/BENCHMARKS.md "Environment"): CPU % are sums over cores (100 = one core, the
machine has 1200), containers from ``docker stats``. ``bg_other_cores_pct`` = system CPU - (stack +
processes started here): other programs on the machine and Docker Desktop overhead; high values mean a
noisy run (repeat it).
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import (  # noqa: E402
    bench_camera_id,
    histogram_quantiles,
    metric_sum,
    parse_metrics,
)

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
COMPOSE_FILES = ["-f", "docker-compose.yml", "-f", "tools/bench/compose.bench.yml"]
SERVICES = ["mediamtx", "redis", "api", "worker", "event-consumer"]

# name -> (cameras, viewers per camera, AI on)  (docs/BENCHMARKS.md "Kịch bản chuẩn" + P4-3)
SCENARIOS = {
    "S1": (1, 1, False),
    "S2": (1, 5, False),
    "S3": (1, 1, True),
    "S4": (4, 2, True),
    "S6": (1, 20, True),
}


def ms(v):
    return None if v is None else round(v * 1000, 1)


class Stack:
    def __init__(self, project: str, env: dict):
        self.project = project
        self.env = {**os.environ, "PYTHONUTF8": "1", **env}

    def compose(self, *args, check=True, timeout=300, capture=True):
        return subprocess.run(["docker", "compose", "-p", self.project, *COMPOSE_FILES, *args], cwd=REPO,
                              env=self.env, check=check, timeout=timeout, capture_output=capture, text=True)

    def container(self, service: str) -> str:
        return f"{self.project}-{service}-1"

    def up(self):
        self.compose("down", "-v", "--remove-orphans", check=False)
        self.compose("up", "-d", *SERVICES)
        for url, what in (("http://127.0.0.1:8000/healthz", "api"), ("http://127.0.0.1:9100/healthz", "worker"),
                          ("http://127.0.0.1:9101/healthz", "event-consumer")):
            self._wait(url, what)

    @staticmethod
    def _wait(url, what, timeout=180):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if httpx.get(url, timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise SystemExit(f"timeout waiting for {what} ({url})")

    def down(self):
        self.compose("down", "-v", "--remove-orphans", check=False)


class Sampler:
    """Background samplers; every sample carries its wall-clock time so the window can be cut afterwards."""

    def __init__(self, containers: list[str], worker_metrics: str, consumer_metrics: str):
        self.containers, self.worker_metrics, self.consumer_metrics = containers, worker_metrics, consumer_metrics
        self.metrics: list[tuple[float, dict, dict]] = []     # (t, worker, consumer)
        self.docker: list[tuple[float, dict]] = []            # (t, {container: (cpu %, mem MiB)})
        self.system: list[tuple[float, float, float]] = []    # (t, system cpu % of the whole machine, own host procs)
        self.tracked: list[subprocess.Popen] = []
        self._procs: dict[int, psutil.Process] = {}
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=f, daemon=True) for f in (self._metrics, self._docker, self._system)]

    def start(self):
        psutil.cpu_percent(None)
        for t in self._threads:
            t.start()

    def stop(self):
        self._stop.set()
        for t in self._threads:
            t.join(timeout=20)

    def _metrics(self):
        client = httpx.Client(timeout=3)
        while not self._stop.is_set():
            t = time.time()
            try:
                w = parse_metrics(client.get(self.worker_metrics).text)
                c = parse_metrics(client.get(self.consumer_metrics).text)
                self.metrics.append((t, w, c))
            except httpx.HTTPError:
                pass
            self._stop.wait(max(0.0, 1.0 - (time.time() - t)))

    def _docker(self):
        while not self._stop.is_set():
            try:
                out = subprocess.run(["docker", "stats", "--no-stream", "--format",
                                      "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}", *self.containers],
                                     capture_output=True, text=True, timeout=20).stdout
            except subprocess.TimeoutExpired:
                continue
            t = time.time()
            row = {}
            for line in out.strip().splitlines():
                name, cpu, mem = line.split("|")
                used = mem.split("/")[0].strip()
                scale = {"GiB": 1024, "MiB": 1, "KiB": 1 / 1024, "B": 1 / 2**20}
                unit = next(u for u in ("GiB", "MiB", "KiB", "B") if used.endswith(u))
                row[name] = (float(cpu.rstrip("%")), float(used[: -len(unit)]) * scale[unit])
            if row:
                self.docker.append((t, row))

    def _own_cpu(self) -> float:
        total = 0.0
        for popen in self.tracked:
            try:
                root = psutil.Process(popen.pid)
                family = [root, *root.children(recursive=True)]
            except psutil.NoSuchProcess:
                continue
            for p in family:
                cached = self._procs.setdefault(p.pid, p)
                try:
                    total += cached.cpu_percent(None)
                except psutil.Error:
                    pass
        return total

    def _system(self):
        while not self._stop.is_set():
            t = time.time()
            sys_pct = psutil.cpu_percent(None)     # since the previous call (~1 s)
            self.system.append((t, sys_pct, self._own_cpu()))
            self._stop.wait(max(0.0, 1.0 - (time.time() - t)))

    # ---- queries ----
    def snap(self, t: float):
        """The (t, worker, consumer) metrics sample closest to ``t``."""
        return min(self.metrics, key=lambda s: abs(s[0] - t)) if self.metrics else None


def cut(samples, t0, t1, idx=0):
    return [s for s in samples if t0 <= s[idx] <= t1]


def mean(vals):
    vals = list(vals)
    return statistics.mean(vals) if vals else None


def analyse(smp: Sampler, t0: float, t1: float, cams: list[str], ai: bool, ncores: int) -> dict:
    a, b = smp.snap(t0), smp.snap(t1)
    window = b[0] - a[0]
    wa, wb, ca, cb = a[1], b[1], a[2], b[2]
    processed = [metric_sum(wb, "camera_frames_processed_total", camera=c) - metric_sum(wa, "camera_frames_processed_total", camera=c) for c in cams]
    received = [metric_sum(wb, "camera_frames_received_total", camera=c) - metric_sum(wa, "camera_frames_received_total", camera=c) for c in cams]
    replaced = sum(metric_sum(wb, "camera_frames_dropped_total", camera=c, stage="source_replaced")
                   - metric_sum(wa, "camera_frames_dropped_total", camera=c, stage="source_replaced") for c in cams)
    per_cam = [p / window for p in processed]
    n_det, det = histogram_quantiles(wa, wb, "pipeline_stage_seconds", "detect")
    n_wait, wait = histogram_quantiles(wa, wb, "inference_wait_seconds", None)
    _, lat = histogram_quantiles(wa, wb, "detection_latency_seconds", None)
    _, trk = histogram_quantiles(wa, wb, "pipeline_stage_seconds", "track")
    batch_sum = (metric_sum(wb, "inference_batch_size_sum") - metric_sum(wa, "inference_batch_size_sum"))
    batch_cnt = (metric_sum(wb, "inference_batch_size_count") - metric_sum(wa, "inference_batch_size_count"))
    published = {s: metric_sum(wb, "redis_published_total", stream=s) - metric_sum(wa, "redis_published_total", stream=s)
                 for s in ("detections", "events")}
    _, delivery = histogram_quantiles(ca, cb, "event_delivery_latency_seconds", None)

    dock = cut([(t, r) for t, r in smp.docker], t0, t1)
    cpu, mem = {}, {}
    for name in smp.containers:
        vals = [r[name][0] for _, r in dock if name in r]
        mems = [r[name][1] for _, r in dock if name in r]
        cpu[name] = round(mean(vals), 1) if vals else None
        mem[name] = round(max(mems), 0) if mems else None
    stack_cpu = sum(v for v in cpu.values() if v is not None)
    sysw = cut(smp.system, t0, t1)
    sys_cores = mean(s[1] for s in sysw) / 100 * ncores * 100 if sysw else None   # in "core %" (100 = 1 core)
    own = mean(s[2] for s in sysw) if sysw else None
    other = None if sys_cores is None else round(sys_cores - stack_cpu - (own or 0), 0)
    return {
        "window_s": round(window, 1),
        "fps_per_cam": [round(x, 2) for x in per_cam],
        "fps_mean": round(mean(per_cam), 2), "fps_min": round(min(per_cam), 2), "fps_max": round(max(per_cam), 2),
        "fps_total": round(sum(per_cam), 2),
        "rtsp_fps_mean": round(mean(r / window for r in received), 2),
        "source_replaced": int(replaced),
        "detect_calls": int(n_det), "detect_p50_ms": ms(det[0]), "detect_p95_ms": ms(det[1]),
        "detections_per_s_total": round(batch_sum / window, 2) if ai else None,
        "detections_per_s_per_cam": round(batch_sum / window / len(cams), 2) if ai else None,
        "batch_mean": round(batch_sum / batch_cnt, 2) if batch_cnt else None,
        "wait_p50_ms": ms(wait[0]) if n_wait else None, "wait_p95_ms": ms(wait[1]) if n_wait else None,
        "track_p50_ms": ms(trk[0]), "track_p95_ms": ms(trk[1]),
        "frame_to_xadd_p50_ms": ms(lat[0]), "frame_to_xadd_p95_ms": ms(lat[1]),
        "redis_detections": int(published["detections"]), "redis_events": int(published["events"]),
        "event_delivery_p50_ms": ms(delivery[0]), "event_delivery_p95_ms": ms(delivery[1]),
        "cpu_pct": cpu, "stack_cpu_pct": round(stack_cpu, 0),
        "rss_mb": mem, "stack_rss_mb": round(sum(v for v in mem.values() if v is not None), 0),
        "sys_cpu_pct_of_machine": round(mean(s[1] for s in sysw), 1) if sysw else None,
        "own_host_cores_pct": round(own, 0) if own is not None else None,
        "bg_other_cores_pct": other,
        "docker_samples": len(dock),
    }


def idle_load(seconds: float) -> float:
    return psutil.cpu_percent(interval=seconds)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", choices=sorted(SCENARIOS), help="S1-S4, S6; or give --cameras/--viewers/--ai")
    ap.add_argument("--cameras", type=int)
    ap.add_argument("--viewers", type=int, help="WebRTC viewers per camera (headless Edge, one context each)")
    ap.add_argument("--ai", choices=["on", "off"])
    ap.add_argument("--light-viewers", type=int, default=0,
                    help="extra browser-less WebRTC viewers of camera 1 (whep_viewers.py, aiortc): load without "
                         "the CPU cost of one headless Edge each (S6)")
    ap.add_argument("--label", default=None, help="name used in the output file / table (default: scenario)")
    ap.add_argument("--video", default=os.environ.get("BENCH_VIDEO"), help="source video (or $BENCH_VIDEO)")
    ap.add_argument("--start-sec", type=float, default=50.0)
    ap.add_argument("--fps", type=float, default=15.0)
    ap.add_argument("--size", default="640x360")
    ap.add_argument("--bitrate", default="800k")
    ap.add_argument("--duration", type=float, default=60, help="measurement window in seconds")
    ap.add_argument("--warmup", type=float, default=10)
    ap.add_argument("--project", default="p43", help="docker compose project name")
    ap.add_argument("--stack", choices=["fresh", "reuse"], default="fresh",
                    help="fresh: down -v + up before the run; reuse: use the running stack")
    ap.add_argument("--keep-stack", action="store_true", help="do not tear the stack down afterwards")
    ap.add_argument("--frame-skip", type=int, help="WORKER_FRAME_SKIP (default: the compose default, 1)")
    ap.add_argument("--batch", type=int, help="INFERENCE_BATCH_SIZE (worker)")
    ap.add_argument("--yolo", help="worker model file in app/models/Yolo (default best_dynamic.onnx)")
    ap.add_argument("--event-cooldown", type=float, help="EVENT_COOLDOWN_SECONDS (more events per run)")
    ap.add_argument("--page", default="http://127.0.0.1:28080/bench/live.html",
                    help="dev-server harness page (live_latency.mjs), needed when viewers > 0")
    ap.add_argument("--out", help="write the raw result here (JSON)")
    ap.add_argument("--events-out", help="copy the consumer's SQLite + sends files here (event_latency.py)")
    args = ap.parse_args()

    if args.scenario:
        n_cam, n_view, ai = SCENARIOS[args.scenario]
    else:
        n_cam, n_view, ai = args.cameras, args.viewers, args.ai == "on"
    if args.cameras is not None:
        n_cam = args.cameras
    if args.viewers is not None:
        n_view = args.viewers
    if args.ai:
        ai = args.ai == "on"
    if n_cam is None or n_view is None or not args.video:
        sys.exit("--scenario (or --cameras/--viewers/--ai) and --video are required")
    label = args.label or args.scenario or f"{n_cam}cam-{n_view}v-ai{'on' if ai else 'off'}"
    cams = [bench_camera_id(i + 1) for i in range(n_cam)]

    env = {"BENCH_AI": "on" if ai else "off"}
    for key, val in (("BENCH_FRAME_SKIP", args.frame_skip), ("BENCH_BATCH", args.batch), ("BENCH_YOLO", args.yolo),
                     ("BENCH_EVENT_COOLDOWN", args.event_cooldown)):
        if val is not None:
            env[key] = str(val)
    stack = Stack(args.project, env)
    containers = [stack.container(s) for s in SERVICES]
    sampler = Sampler(containers, "http://127.0.0.1:9100/metrics", "http://127.0.0.1:9101/metrics")
    procs: list[subprocess.Popen] = []
    tmp = Path(os.environ.get("TEMP", "/tmp")) / f"stack-bench-{os.getpid()}"
    tmp.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    result: dict = {}
    try:
        if args.stack == "fresh":
            stack.up()
        time.sleep(3)
        bg_before = idle_load(8)
        print(f"[stack-bench] {label}: {n_cam} cam, {n_view} viewer/cam, ai {'on' if ai else 'off'}; "
              f"system CPU idle before: {bg_before:.0f} %", flush=True)

        sampler.start()
        view_wait = 2 * n_view if n_view else 0    # the viewers' browser contexts open one after the other
        cams_stats = tmp / "cams.json"
        cam_duration = args.warmup + 30 + view_wait + 10 + args.duration + 40
        cams_proc = subprocess.Popen(
            [py, str(HERE / "sim_cameras.py"), "--mode", "rtsp", "--camera-ids", ",".join(cams), "--video", args.video,
             "--start-sec", str(args.start_sec), "--fps", str(args.fps), "--size", args.size,
             "--bitrate", args.bitrate, "--server", "rtsp://127.0.0.1:8554", "--duration", str(cam_duration),
             "--stats", str(cams_stats)], cwd=HERE)
        procs.append(cams_proc)
        sampler.tracked.append(cams_proc)

        # every camera published and (AI on) processed by the worker
        end = time.time() + 240
        while time.time() < end:
            s = sampler.snap(time.time())
            if s and (not ai or all(metric_sum(s[1], "camera_frames_processed_total", camera=c) > 10 for c in cams)):
                break
            time.sleep(1)
        else:
            raise SystemExit("cameras never flowed through the worker")
        time.sleep(args.warmup)

        light_out = tmp / "light.json"
        if args.light_viewers:
            light = subprocess.Popen(
                [py, str(HERE / "whep_viewers.py"), "--m", str(args.light_viewers), "--camera-id", cams[0],
                 "--server", "http://127.0.0.1:8000", "--warmup", "12", "--latency-viewers", "1",
                 "--duration", str(12 + 10 + 2 * n_view + args.duration + 25), "--stats", str(light_out)], cwd=HERE,
                stdout=subprocess.DEVNULL)
            procs.append(light)
            sampler.tracked.append(light)
            time.sleep(8)
        viewer_out, node_procs = [], []
        if n_view:
            for i, cid in enumerate(cams):
                out = tmp / f"viewers-{i}.json"
                viewer_out.append(out)
                p = subprocess.Popen(
                    ["node", str(HERE / "live_latency.mjs"), "--page", args.page, "--server", "http://127.0.0.1:8000",
                     "--camera", cid, "--viewers", str(n_view), "--warmup", "10", "--duration", str(args.duration),
                     "--only", "webrtc", "--out", str(out)], cwd=HERE, stdout=subprocess.DEVNULL)
                procs.append(p)
                node_procs.append(p)
                sampler.tracked.append(p)
            for p in node_procs:
                p.wait(timeout=args.duration + 10 + 60 * n_view + 120)
            views = [json.loads(p.read_text()) for p in viewer_out if p.exists()]
            if len(views) != n_cam:
                raise SystemExit(f"{n_cam - len(views)} viewer process(es) produced no result")
            t0 = max(v["window_start_ms"] for v in views) / 1000
            t1 = min(v["window_end_ms"] for v in views) / 1000
        else:
            views = []
            t0 = time.time()
            time.sleep(args.duration)
            t1 = time.time()
        if args.light_viewers:
            light.wait(timeout=120)
        time.sleep(1.5)
        cams_proc.wait(timeout=cam_duration + 60)
        sampler.stop()

        result = analyse(sampler, t0, t1, cams, ai, psutil.cpu_count())
        cam_json = json.loads(cams_stats.read_text()) if cams_stats.exists() else {"cameras": {}}
        mb = [c["mbit_s"] for c in cam_json["cameras"].values()]
        late = sum(c.get("late_frames", 0) for c in cam_json["cameras"].values())
        result.update({"label": label, "cameras": n_cam, "viewers_per_cam": n_view, "ai": ai,
                       "ingest_mbit_s_per_cam": round(mean(mb), 2) if mb else None, "sim_late_frames": late,
                       "idle_system_cpu_before_pct": bg_before, "env": env})
        if views:
            lat = [v["latency_ms"] for v in views]
            samples_n = sum(x["n"] for x in lat)
            p50 = [x["p50"] for x in lat if x["p50"] is not None]
            p95 = [x["p95"] for x in lat if x["p95"] is not None]
            fps = [f for v in views for f in v["fps_per_viewer"]]
            result["viewers"] = {
                "n": n_cam * n_view, "glass_p50_ms": round(mean(p50), 0) if p50 else None,
                "glass_p95_ms": round(mean(p95), 0) if p95 else None,
                "glass_p95_worst_ms": max(p95) if p95 else None,
                "fps_mean": round(mean(fps), 1), "fps_min": min(fps), "samples": samples_n,
                "transports": sorted({t for v in views for t in v["transports"] if t}),
                "overlay_msgs_per_s": round(mean(m for v in views for m in v["overlay"]["msgs_per_s_per_viewer"]), 1),
                "overlay_frame_to_browser_p50_ms": mean(v["overlay"]["frame_to_browser_ms"]["p50"] for v in views
                                                        if v["overlay"]["frame_to_browser_ms"]["p50"] is not None),
                "errors": sorted({e for v in views for e in v["errors"]})[:5],
            }
        if args.light_viewers and light_out.exists():
            lv = json.loads(light_out.read_text())
            result["light_viewers"] = {
                "n": lv["viewers"], "fps_mean": round(mean(lv["fps_per_viewer"]), 1),
                "fps_min": min(lv["fps_per_viewer"]), "errors": lv["errors"][:3],
                "decoded_latency_p50_ms": lv["latency_p50_ms"], "decoded_latency_p95_ms": lv["latency_p95_ms"]}
        if args.events_out:
            out_dir = Path(args.events_out)
            out_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["docker", "cp", f"{stack.container('event-consumer')}:/tmp/.", str(out_dir)], check=False,
                           capture_output=True)
            result["events_dir"] = str(out_dir)
        print(json.dumps(result, indent=2))
        print(markdown_row(result), flush=True)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
    finally:
        sampler.stop()
        for p in reversed(procs):
            if p.poll() is None:
                try:
                    family = [*psutil.Process(p.pid).children(recursive=True), psutil.Process(p.pid)]
                except psutil.NoSuchProcess:
                    continue
                for q in family:
                    try:
                        q.kill()
                    except psutil.Error:
                        pass
        if not args.keep_stack:
            stack.down()


def markdown_row(r: dict) -> str:
    v = r.get("viewers") or {}
    cpu = r["cpu_pct"]
    short = ", ".join(f"{k.split('-', 1)[1].rsplit('-', 1)[0]} {c:.0f}" for k, c in cpu.items() if c is not None)
    glass = f"{v['glass_p50_ms']:.0f} / {v['glass_p95_ms']:.0f} ms" if v.get("glass_p50_ms") is not None else "-"
    return (f"| {r['label']} | {r['cameras']} cam, {r['viewers_per_cam']} viewer/cam, AI {'on' if r['ai'] else 'off'} | "
            f"{r['fps_mean']} (min {r['fps_min']}, tổng {r['fps_total']}) | {r['detect_p50_ms']} / {r['detect_p95_ms']} | "
            f"{r['stack_cpu_pct']:.0f} ({short}) | {r['stack_rss_mb']:.0f} | {r['ingest_mbit_s_per_cam']} Mbit/s | {glass} | "
            f"nền khác ~{r['bg_other_cores_pct']} |")


if __name__ == "__main__":
    main()
