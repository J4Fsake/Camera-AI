# tools/bench — baseline metrics and load simulators

Measures the CameraServer pipeline so every optimisation task (P1-x) has a "before" number.
Results go into `docs/BENCHMARKS.md`.

| Script | Purpose |
|---|---|
| `run_server_offline.py` | Starts the real server with Supabase and notification sending **stubbed** (no network, no `.env` values used). Auth stays on with bench credentials (see below). |
| `sim_cameras.py` | N cameras pushing JPEG frames over `/ws_camera/{id}` at an exact fps, looping a video, with a burned-in send timestamp. `--mode rtsp` (P2-1): the same stamped frames encoded to H.264 by one ffmpeg per camera and published to MediaMTX. |
| `sim_viewers.py` | M MJPEG viewers of one camera: raw fps, unique fps, Mbit/s and end-to-end latency (from the burned-in timestamp). |
| `face_eval.py` | Offline face-recognition evaluation on LFW (FAR/FRR, ROC, gallery strategies, quality filter, 2-of-3 voting); writes `docs/img/face_*.png`. See `docs/BENCHMARKS.md`, "Face recognition". |
| `run_bench.py` | Runs scenario S1–S4 end to end and prints one markdown row for `docs/BENCHMARKS.md`. |
| `run_worker_offline.py` | P2-2: starts the AI worker (`python -m app.worker`) with the same stubs (`offline_stubs.py`); needs MediaMTX (auth hook served by the offline server) and Redis. |
| `worker_bench.py` | P2-2: worker FPS / detect / frame → XADD latency from its `/metrics`, consumer-side age via `XREAD`, CPU/RSS of `--worker-pid`; `--zone-test N` times zone edits (`run_server_offline.py --zones-file F --redis-url …` + worker with the same `--zones-file`). |
| `live_latency.mjs` | P2-4: glass-to-glass latency of the website's live view (WebRTC / LL-HLS / MJPEG) in headless Edge/Chrome with N viewers, overlay messages per viewer, `docker stats` CPU of the server containers. Node: `npm ci` in this folder (playwright-core only, uses the installed browser). |
| `run_consumer_offline.py` | P2-3: starts the event consumer (`python -m app.event_consumer`) with Supabase replaced by a SQLite file (same idempotency keys as the migrations) and stub senders that append one JSON line per send to `<sends>-<pid>.jsonl`; `--fail-telegram` (always HTTP 401), `--no-log-table` (migration missing). Nothing is sent. |
| `consumer_e2e.py` | P2-3: publishes synthetic events to `events`, hard-kills (`--kill N`) / SIGTERMs (`--stop N`, compose backend) the consumer mid-stream, waits until nothing is pending, then counts sends per (event, channel, recipient): lost events, duplicates, DLQ entries. `--backend host` (subprocesses, `--consumers N`) or `compose` (the `event-consumer` service with an override running `run_consumer_offline.py`). |
| `compose.bench.yml` | P4-3: override of `docker-compose.yml` that runs `mediamtx`, `redis`, `api`, `worker`, `event-consumer` with the offline stubs (`run_server_offline.py` / `run_worker_offline.py` / `run_consumer_offline.py`) from the bind-mounted checkout: the real architecture without Supabase, `.env` or any network. Knobs `BENCH_AI`, `BENCH_FRAME_SKIP`, `BENCH_BATCH`, `BENCH_YOLO`, `BENCH_EVENT_COOLDOWN`, `BENCH_HOLD`. |
| `run_stack_bench.py` | P4-3: scenario runner for that stack (`--scenario S1..S4/S6` or `--cameras N --viewers M --ai on|off`, `--light-viewers K`): brings the stack up, starts N RTSP cameras, M headless-Edge WebRTC viewers per camera (`live_latency.mjs`) and K browser-less ones (`whep_viewers.py`), samples worker `/metrics`, `docker stats` and system CPU, writes one JSON (`--out`, `docs/bench-results/`) and a markdown row. The measurement window is cut after the fact, so noisy background load can be seen (`bg_other_cores_pct`). |
| `whep_viewers.py` | P4-3: M WebRTC (WHEP) viewers of one camera with aiortc (software decode, no browser), for loads where M Edge instances would saturate the test machine; optionally reads the burned-in stamp of a few frames. `pip install aiortc` (pins `av` — keep `av==18.1.1`). |
| `event_latency.py` | P4-3: event → notification latency: `events.started_at` to the instant the stub provider accepted the message, from the consumer's SQLite + sends files (`--sqlite/--sends`) or the legacy in-process log (`run_server_offline.py --event-log`, `run_bench.py --event-log`). |
| `make_charts.py` | P4-3: regenerates `docs/img/bench_*.png` from `docs/bench-results/*.json`. |
| `model_bench.py` | Detector runtimes (ORT, OpenVINO FP32/INT8, TFLite, Ultralytics) on ~500 real frames: latency p50/p95 at batch 1/4/8, throughput, accuracy proxy vs the status-quo model (P3-1, `docs/BENCHMARKS.md` "Detector runtime"). `--only ov-fp32,ort-dyn --rounds 1` for a quick run. |
| `make_dynamic_onnx.py` | Makes `best_dynamic.onnx` (dynamic batch) from the fixed-batch `best.onnx`. |
| `quantize_openvino.py` | NNCF INT8 quantisation of the ONNX model calibrated on real frames of a video; writes an OpenVINO IR. |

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
* shared inference engine (P1-5, skipped on older servers): with several cameras the per-camera FPS min/max and
  total; `inference_wait_seconds` p50/p95; batch size mean and distribution (`inference_batch_size`);
* encode count: observations of `pipeline_stage_seconds{stage="encode_mjpeg"}` vs frames processed. Since
  P1-1 each processed frame is encoded at most once (and not at all with 0 viewers), whatever the viewer count;
* API responsiveness: one `GET /openapi.json` per second during the window (same event loop as the streams),
  reported as p50/max ms.

`sim_viewers.py` cuts each multipart part by its `Content-Length` header (sent since P1-1); against an
older server without it, a part is only complete when the next boundary arrives, which adds up to one
frame interval to the measured latency.

The simulators also eat CPU on the same machine (a few % of a core per camera for JPEG encoding); that
is not included in the server CPU figure but does share the cores.

Face recognition options (offline server only):

* `--face off` keeps person detection on but turns face recognition off (A/B reference for S3/S4);
* `--gallery DIR` copies `DIR/known_faces/` and `DIR/known_face_embeddings/` (layout
  `<camera uuid>/<person>/*.jpg|*.npy`) into the server's scratch data dir. Without a gallery every
  face is "Unknown" and, since P1-4, no face job runs at all (empty gallery = nothing to match), so
  benchmark face recognition with a gallery. Build it from face crops of your test video in a temp
  dir outside git; never use real people's photos from `CameraServer/storage/known_faces`.
* On Windows set `PYTHONUTF8=1` when the output is piped/redirected (uniface prints `✓`, see OPS-9).

## Run the pieces by hand

```bash
cd CameraServer
python ../tools/bench/run_server_offline.py --ai on --port 8000   # --log-level INFO: model-load / recorder lines
python ../tools/bench/sim_cameras.py --n 4 --video v.mp4 --fps 15 --size 640x360 --server ws://127.0.0.1:8000 --duration 60
python ../tools/bench/sim_viewers.py --m 5 --camera-id 00000000-0000-4000-8000-000000000001 --server http://127.0.0.1:8000 --duration 30
curl localhost:8000/metrics
```

Camera ids must be UUIDs (P0-4): `sim_*` use `00000000-0000-4000-8000-00000000000N` for bench camera N
(`bench_common.bench_camera_id`). The offline server keeps auth **on** with bench-only credentials:

* every camera id exists and is owned by `bench_common.BENCH_USER_ID`;
* every camera accepts the device token `bench-device-token` (`--device-token`); `sim_cameras.py` sends
  it as `Authorization: Bearer …` (default, or `--token` / env `CAMERA_DEVICE_TOKEN`);
* user JWTs are HS256 with `bench_common.DEFAULT_JWT_SECRET` (`--jwt-secret`); `sim_viewers.py` mints one,
  trades it for a stream token per viewer (`POST /cameras/{id}/stream-token`) and opens `/video_stream`.

## RTSP / MediaMTX mode (P2-1)

```bash
# MediaMTX + an api whose auth hook accepts the bench credentials, e.g. the offline server on the host
# (MediaMTX in Docker reaches it at host.docker.internal; set MTX_AUTHHTTPADDRESS accordingly):
python tools/bench/run_server_offline.py --host 0.0.0.0 --pipeline-mode media_server
python tools/bench/sim_cameras.py --mode rtsp --n 4 --video v.mp4 --fps 15 --size 640x360 \
    --server rtsp://127.0.0.1:8554 --bitrate 800k --duration 60 --stats out.json
```

Needs `ffmpeg` on PATH (`--ffmpeg`). Each camera publishes `rtsp://camera:<token>@host/cam/<id>` (TCP)
with the encoder settings of `Clients/camera_rtsp.py`; `mbit_s` is the encoded H.264 payload (counted from
a `tee` copy on ffmpeg's stdout), directly comparable to the JPEG bytes of the WS mode. A 401 from
MediaMTX stops that camera (`auth_failed` in the stats). The offline server's hook accepts the device
token `bench-device-token` and the internal credential `internal` / `bench-mediamtx-internal-password`.

## Live view latency in a browser (P2-4)

```bash
# 1. a media_server stack (MediaMTX + Redis + api + worker) and a stamped RTSP camera:
python tools/bench/sim_cameras.py --mode rtsp --n 1 --video v.mp4 --server rtsp://127.0.0.1:8554
# 2. the dev-only harness page (renders the real LiveVideo; not part of `vite build`); the API's
#    CORS_ORIGINS must contain its origin (http://127.0.0.1:28080):
cd Website/pi-cam-dash && npx vite --port 28080 --host 127.0.0.1
# 3. N viewers, one browser context each (separate users, own connection pool):
cd tools/bench && npm ci
node live_latency.mjs --page http://127.0.0.1:28080/bench/live.html --server http://127.0.0.1:8000 \
    --viewers 10 --warmup 10 --duration 30 [--only webrtc|hls|mjpeg] [--overlay 0] \
    [--containers <api>,<mediamtx>,<worker>] [--out result.json]
```

For every presented frame (`requestVideoFrameCallback` → `expectedDisplayTime`; the MJPEG `<img>` is sampled
per `requestAnimationFrame`) the page reads the 32-block stamp `sim_cameras.py` burns in just before encoding
and records *presented − stamp* (same machine clock). Stamps that jump > 2 s re-anchor without being counted
(reconnects, a corrupted block). The user JWT is minted locally with the offline server's bench secret
(`--jwt-secret`, `--jwt-issuer`). For MJPEG point `--server` at an API in `legacy_ws` mode fed by
`sim_cameras.py --mode ws`. Browsers allow 6 HTTP/1.1 connections per host and profile, which is why each
viewer gets its own context.

## Full-stack runs (P4-3)

```bash
pip install aiortc                          # whep_viewers.py (uv pip install aiortc for a uv venv)
cd tools/bench && npm ci && cd ../..        # live_latency.mjs
cd Website/pi-cam-dash && npm ci && npx vite --port 28080 --host 127.0.0.1 &   # harness page for the viewers
export PYTHONUTF8=1 V=path/to/video.mp4
# legacy_ws (API process does everything), same scenarios as before + sweeps:
MJPEG_MAX_VIEWERS=0 python tools/bench/run_bench.py --scenario S4 --video $V --json docs/bench-results/legacy-S4.json
python tools/bench/run_bench.py --label legacy-S5-cams8 --cameras 8 --viewers-per-cam 0 --ai on --video $V
# media_server (docker compose, offline stubs): needs Docker; tears the stack down afterwards
python tools/bench/run_stack_bench.py --scenario S4 --video $V --out docs/bench-results/stack-S4.json
python tools/bench/run_stack_bench.py --label stack-S5-cams8 --cameras 8 --viewers 0 --ai on --video $V
python tools/bench/run_stack_bench.py --label stack-S6light --cameras 1 --viewers 1 --light-viewers 19 --ai on --video $V
python tools/bench/make_charts.py
```

Check `idle_system_cpu_before_pct` and `bg_other_cores_pct` of each result: other programs on the machine
(or Docker Desktop itself) distort FPS and CPU, repeat noisy runs and report medians.

## Against a real server

Use a dedicated **test camera** whose owner has **no notification accounts** (intrusion events would
send real emails/Telegram messages):

1. In the website, log in as the test user, add a camera whose URL is the server base URL
   (e.g. `http://host:8000`), and note its id (Supabase table `cameras`, or the `/camera/<id>` URL).
2. Dashboard → edit the camera → **"Tạo token thiết bị"** → copy the device token (shown once; creating
   a new one invalidates the old). This needs the P0-4 migration applied and
   `SUPABASE_SERVICE_ROLE_KEY` set on the server.
3. Get the user's access token: in the browser console on the website,
   `JSON.parse(localStorage.getItem(Object.keys(localStorage).find(k => k.endsWith("-auth-token")))).access_token`
   (valid ~1 h; it is the user's credential, do not share or commit it).
4. Run:

```bash
export CAMERA_DEVICE_TOKEN=<device token> SUPABASE_ACCESS_TOKEN=<access token>
python tools/bench/run_bench.py --scenario S2 --video v.mp4 --server-url http://host:8000 \
    --camera-ids <camera uuid> [--server-pid PID] [--metrics-token T]
```

`sim_cameras.py` sends one device token for all its cameras, so against a real server use one camera
per `sim_cameras.py` process (S1–S3 are single-camera; for S4 run the pieces by hand).

## `/metrics`

`GET /metrics` (Prometheus text format). Labels are limited to `camera`, `stage`, `channel`, `status`.

| Metric | Type | Labels |
|---|---|---|
| `camera_frames_received_total` | counter | camera |
| `camera_frames_processed_total` | counter | camera |
| `camera_frames_dropped_total` | counter | camera, stage (`decode` (worker, since P1-2), `ingest_queue`, `worker_drain`, `idle` = queued when the camera went IDLE, `record_queue` = recording encoder queue full, `record_error` = no segment could be opened) |
| `camera_pipeline_fps` | gauge | camera |
| `pipeline_stage_seconds` | histogram | stage (`decode`, `detect`, `track`, `face`, `draw`, `record` = copy + enqueue on the worker, `record_encode` = H.264 encode on the recording thread (since P1-6), `encode_mjpeg`); since P1-5 `detect` is one call of the shared detector (a whole batch) on the engine's scheduler thread; since P1-4 `face` is timed on the FaceWorker thread (detect+embed+match per crop), not in the pipeline |
| `mjpeg_viewers` | gauge | camera |
| `mjpeg_frames_sent_total`, `mjpeg_bytes_sent_total` | counter | camera |
| `event_queue_depth` | gauge | camera |
| `inference_batch_size` | histogram | — (frames per call of the shared detector; always 1 while `best.onnx` has a fixed batch of 1) |
| `inference_wait_seconds` | histogram | — (submit → start of the request's batch) |
| `inference_pending` | gauge | — (detection requests waiting for the engine, at most one per camera) |
| `inference_replaced_total` | counter | camera (unserved request replaced by a newer frame, latest-only) |
| `face_queue_depth` | gauge | — (one FaceWorker queue shared by all cameras) |
| `face_dropped_total` | counter | camera (crop dropped because the FaceWorker queue was full) |
| `events_total` | counter | status (`created`, `deduped` = same camera/zone/identity within `EVENT_COOLDOWN_SECONDS`, `db_error` = row not stored, alert still sent) (P1-7) |
| `events_dropped_total` | counter | camera (event queue full, or still queued when the recorder stopped) (P1-7) |
| `notifications_total` | counter | channel (`gmail`, `telegram`, `sms`), status (`ok`, `error` = failed after all retries, `retry` = one failed attempt, `skipped` = sender not configured / channel unsupported); one per recipient since P1-7 |

Set `METRICS_TOKEN` in the repo-root `.env` to require `Authorization: Bearer <token>` (empty = open;
P0-4 may replace this with network-level restriction). Prometheus scrape config:

```yaml
scrape_configs:
  - job_name: camera-server
    static_configs: [{targets: ["host:8000"]}]
    authorization: {credentials: "<METRICS_TOKEN>"}   # only if METRICS_TOKEN is set
```

Note: `pipeline_stage_seconds` has no `camera` label (per brief), so with several cameras it aggregates
them; `camera_pipeline_fps` and the frame counters are per camera.
