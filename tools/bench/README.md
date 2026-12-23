# tools/bench — baseline metrics and load simulators

Measures the CameraServer pipeline so every optimisation task (P1-x) has a "before" number.
Results go into `docs/BENCHMARKS.md`.

| Script | Purpose |
|---|---|
| `run_server_offline.py` | Starts the real server with Supabase and notification sending **stubbed** (no network, no `.env` values used). |
| `sim_cameras.py` | N cameras pushing JPEG frames over `/ws_camera/{id}` at an exact fps, looping a video, with a burned-in send timestamp. |
| `sim_viewers.py` | M MJPEG viewers of one camera: raw fps, unique fps, Mbit/s and end-to-end latency (from the burned-in timestamp). |
| `run_bench.py` | Runs scenario S1–S4 end to end and prints one markdown row for `docs/BENCHMARKS.md`. |

## Setup

```bash
# CameraServer deps first (run_server_offline.py imports the server in-process), then:
pip install -r tools/bench/requirements.txt
```

Use any test video (it is resized to 640x360 and looped). The repo keeps none: the dev machine uses
`Clients/storage/ronaldo_video_1.mp4` (git-ignored; people walk through the frame, start at 50 s).

## Run one scenario (offline, nothing external is touched)

```bash
python tools/bench/run_bench.py --scenario S2 --duration 60 --video path/to/video.mp4
```

Scenarios (same as `docs/BENCHMARKS.md`): S1 = 1 cam / 1 viewer / AI off, S2 = 1 / 5 / off,
S3 = 1 / 1 / detection+face on, S4 = 4 cams / 2 viewers each / on. `run_bench.py` starts and stops
the offline server and both simulators, waits for the models to load and the frames to flow
(`--warmup`, default 10 s), then measures for `--duration` seconds:

* pipeline FPS per camera, stage latency p50/p95 and drop counts: delta of `/metrics` between start and end of the window;
* CPU % and RSS: `psutil` on the server process tree. **CPU % is the sum over cores (100 = one full core)**; RSS is the peak;
* ingest bandwidth per camera: bytes the simulator sent / seconds;
* latency: viewer-side `now - burned-in send time` (sender and viewer share the machine clock). It covers
  WS send, decode, queue, pipeline, draw, MJPEG encode and delivery.

The simulators also eat CPU on the same machine (a few % of a core per camera for JPEG encoding); that
is not included in the server CPU figure but does share the cores.

## Run the pieces by hand

```bash
cd CameraServer
python ../tools/bench/run_server_offline.py --ai on --port 8000     # password for every camera: "bench"
python tools/bench/sim_cameras.py --n 4 --video v.mp4 --fps 15 --size 640x360 --server ws://127.0.0.1:8000 --duration 60
python tools/bench/sim_viewers.py --m 5 --camera-id bench-cam-1 --server http://127.0.0.1:8000 --duration 30
curl localhost:8000/metrics
```

(`sim_*` use `bench-cam-1 … bench-cam-N` as camera ids.)

## Against a real server

`sim_viewers.py` logs in with `POST /auth_video {camera_id, password}`, so the camera must exist in the
database and its `password` column must hold the SHA-256 of the password you pass with `--password`
(this is how the website sets it, see `CameraView.tsx`). Point `run_bench.py` at it with
`--server-url http://host:8000 [--server-pid PID] [--metrics-token T]`. Do **not** benchmark with a camera
whose owner has notification accounts: intrusion events would send real emails/Telegram messages.
Once P0-4 (auth) lands, document here how to create a test camera and token.

## `/metrics`

`GET /metrics` (Prometheus text format). Labels are limited to `camera`, `stage`, `channel`, `status`.

| Metric | Type | Labels |
|---|---|---|
| `camera_frames_received_total` | counter | camera |
| `camera_frames_processed_total` | counter | camera |
| `camera_frames_dropped_total` | counter | camera, stage (`decode`, `ingest_queue`, `worker_drain`) |
| `camera_pipeline_fps` | gauge | camera |
| `pipeline_stage_seconds` | histogram | stage (`decode`, `detect`, `track`, `face`, `draw`, `record`, `encode_mjpeg`) |
| `mjpeg_viewers` | gauge | camera |
| `mjpeg_frames_sent_total`, `mjpeg_bytes_sent_total` | counter | camera |
| `event_queue_depth` | gauge | camera |
| `notifications_total` | counter | channel (`gmail`, `telegram`, `queue`), status (`ok`, `error`, `dropped`) |

Set `METRICS_TOKEN` in `CameraServer/.env` to require `Authorization: Bearer <token>` (empty = open;
P0-4 may replace this with network-level restriction). Prometheus scrape config:

```yaml
scrape_configs:
  - job_name: camera-server
    static_configs: [{targets: ["host:8000"]}]
    authorization: {credentials: "<METRICS_TOKEN>"}   # only if METRICS_TOKEN is set
```

Note: `pipeline_stage_seconds` has no `camera` label (per brief), so with several cameras it aggregates
them; `camera_pipeline_fps` and the frame counters are per camera.
