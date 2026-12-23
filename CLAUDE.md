# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

The user writes in Vietnamese — reply in Vietnamese. Code, identifiers and commit messages stay in English.

## Improvement workflow (read first)

This repo is being refactored in planned, one-task-per-session steps:

- `docs/REVIEW.md` — audit of the current code; every known defect has an ID (`SEC-x`, `BUG-x`, `PERF-x`, `OPS-x`).
- `docs/PLAN.md` — phased task list (`P0-1`, `P1-3`, …) with status, dependencies and the REVIEW IDs each task closes.
- `docs/prompts/<TASK-ID>.md` — the self-contained brief for that task.
- Slash commands: `/next-task` picks the first unblocked `TODO` task in PLAN.md; `/task <ID>` runs a specific one.

At the end of every task session: tick the task in `docs/PLAN.md`, add a line to its Changelog (date, task, what changed, measured numbers if any), and mark the REVIEW IDs it fixed as `FIXED (<task-id>)`. Don't start a second task in the same session unless asked.

**Pending user steps from P0-4 (auth)** — until done, the server cannot see any Supabase rows and every request is 401/403: (1) apply `Website/pi-cam-dash/supabase/migrations/20261223090000_p0_4_camera_device_token.sql`; apply `…090100_p0_4_drop_camera_password.sql` only after the new website is deployed; (2) add `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET` (only if the project still signs HS256), `STREAM_TOKEN_SECRET` and `CORS_ORIGINS` to `CameraServer/.env`; (3) create a device token per camera in the website and pass it to the client. Agents never run migrations against the real project.

**Pending user step from P1-6 (recordings index)** — apply `Website/pi-cam-dash/supabase/migrations/20261223120000_p1_6_recordings.sql` (table `recordings`, RLS: owners/admins read, server writes with the service role). Until then the server logs one warning per operation (`recordings table: insert failed …`) and keeps working from `meta.json`.

**Pending user steps from P0-5 (admin Edge Function)** — until done, the Admin page's user list/create/edit fails (it no longer calls `supabase.auth.admin.*` from the browser). Also re-run the Supabase key role check in `docs/SECURITY_CHECKLIST.md` first. Then, from `Website/pi-cam-dash/` with the Supabase CLI logged in:
```bash
supabase link --project-ref <project-ref>          # ref is in supabase/config.toml
supabase functions deploy admin-users              # verify_jwt=false is read from supabase/config.toml
# optional, restrict CORS to the website origin (default "*"; auth is a bearer token, not a cookie):
supabase secrets set ADMIN_ALLOWED_ORIGIN=https://<website-origin>
```
`SUPABASE_URL`, `SUPABASE_ANON_KEY` and `SUPABASE_SERVICE_ROLE_KEY` are injected into every function by the platform; do **not** `secrets set` them (the CLI rejects the `SUPABASE_` prefix) and never put the service-role key in a `VITE_*` variable. Local test: `supabase functions serve admin-users --no-verify-jwt`, then `curl -X POST <url>/functions/v1/admin-users -H "Authorization: Bearer <user JWT>" -d '{"action":"list"}'` → 403 for a normal user, 200 for an admin. Unit tests (no Supabase needed): `cd Website/pi-cam-dash && node --experimental-strip-types --test supabase/functions/admin-users/handler.test.ts` (or `deno test`). Agents never deploy functions to the real project.

**Pending user step from P1-7 (events)** — apply `Website/pi-cam-dash/supabase/migrations/20261223130000_p1_7_events.sql` (table `events` + RLS + indexes). Until then the server logs `Event row not stored` (metric `events_total{status="db_error"}`) but still sends every alert, and the Dashboard hides the "Sự kiện gần đây" card. Optional new `.env` keys: see "Intrusion events" / "Notification delivery" in `CameraServer/.env.example` (defaults are fine).

`CameraServer/.env` holds live credentials. It is git-ignored since P0-1, but old values remain in git history until the user completes `docs/SECURITY_CHECKLIST.md` (rotate, then purge). Do not print, cat, or copy its values; read key names only (`cut -d= -f1`). New keys go into `CameraServer/.env.example` too. Runtime data under `CameraServer/storage/` and `Clients/storage/` is ignored; only `.gitkeep` files are tracked.

## Repository layout

Four independent parts, no shared build:

- `CameraServer/` — FastAPI + OpenCV + AI pipeline (Python). The core of the system.
- `Clients/` — camera simulators that push JPEG frames over WebSocket (webcam or video file).
- `Website/pi-cam-dash/` — React/Vite/TypeScript dashboard generated with Lovable, shadcn/ui, talks to Supabase and to CameraServer.
- `ssd-pytorch/` — standalone training project for an SSD-MobileNetV2 person detector. Not used at runtime (the server uses YOLO); `CameraServer/app/models/MobileNet_SSD` + `ai/detectors/mobilenet_detector.py` are an unused alternative detector (kept on purpose, not wired into the pipeline; its `.pth` is excluded from the Docker image).

## Commands

Python 3.11. Dependencies are pinned in `CameraServer/requirements.txt` (runtime) and `requirements-dev.txt` (adds pytest, ruff, httpx). `twilio` is optional (SMS is not wired up; imported lazily only if configured), so it is not in requirements.

Configuration is `app/core/config.py` (pydantic-settings): `settings` reads env vars and `CameraServer/.env` (located via `BASE_DIR`, not cwd). Relative paths (storage, `YOLO_MODEL_PATH`) resolve against `CameraServer/`. `SUPABASE_URL`/`SUPABASE_KEY` are required — the app refuses to start without them. Legacy key names (`VITE_SUPABASE_*`, `gmail`, `app_password`) are still accepted. Old module constants (`RECORDINGS_PATH`, …) remain as `str` aliases; new code should use `settings`. Logging: `app/core/logging.py` configures the root logger once (from `app.main`); modules use `logging.getLogger(__name__)`, no `print`/`verbose`.

```bash
# Shared dev venv (Python 3.11, created with uv; reuse it, don't create per-worktree venvs)
uv venv --python 3.11 C:/Users/n21dc/.venvs/camera-ai          # first time only
uv pip install --python C:/Users/n21dc/.venvs/camera-ai/Scripts/python.exe -r CameraServer/requirements-dev.txt
source /c/Users/n21dc/.venvs/camera-ai/Scripts/activate          # Git Bash (PowerShell: C:\Users\n21dc\.venvs\camera-ai\Scripts\Activate.ps1)

# First time only: create the local env file from the template, then fill in real values (.env is git-ignored)
cd CameraServer && cp .env.example .env

# Server — works from any cwd
cd CameraServer && uvicorn app.main:app --host 0.0.0.0 --port 8000
uvicorn app.main:app --app-dir CameraServer --host 0.0.0.0 --port 8000     # from the repo root

# Docker (CPU image; mounts CameraServer/storage, reads CameraServer/.env, container paths forced to /app/storage/...)
docker compose up --build api
# Full stack: api :8000, mediamtx (RTSP :8554, LL-HLS :8888, WebRTC WHIP/WHEP :8889 + ICE :8189/udp,
# playback :9996; control API :9997 and metrics :9998 only on the compose network), prometheus :9090, grafana :3000
docker compose up --build
docker compose up mediamtx api              # media server only (P2-1)
# Compose-level vars (shell or repo-root .env): MEDIAMTX_HOOK_SECRET (same value reaches api + mediamtx),
# MEDIAMTX_RECORD_DELETE_AFTER (retention, default 7d). Set PIPELINE_MODE=media_server in CameraServer/.env.

# H.264 camera → MediaMTX over RTSP (P2-1; needs ffmpeg on PATH). --server default rtsp://127.0.0.1:8554
# (env CAMERA_RTSP_SERVER), --camera-id/--token as below. Publishes rtsp://camera:<device token>@host:8554/cam/<id>.
python Clients/camera_rtsp.py --camera-id <uuid> --source Clients/storage/clip.mp4   # file, looped
python Clients/camera_rtsp.py --camera-id <uuid> --source 0                         # webcam (OpenCV → ffmpeg)
rpicam-vid -t 0 -n --codec h264 --inline -o - | python Clients/camera_rtsp.py --camera-id <uuid> --source -   # Raspberry Pi HW encoder, no re-encode
# Watch it: token from POST /cameras/{id}/stream-token, passed as ?token= (ffmpeg truncates URL user:pass to 127 chars, a JWT does not fit)
ffplay -rtsp_transport tcp "rtsp://127.0.0.1:8554/cam/<uuid>?token=<stream token>"

# Camera simulators: --server (default ws://127.0.0.1:8000, wss:// behind TLS), --camera-id <uuid>,
# --token <device token> — or env CAMERA_SERVER / CAMERA_ID / CAMERA_DEVICE_TOKEN (prefer env for the token).
# Device token: website → Dashboard → edit camera → "Tạo token thiết bị" (shown once). Shared code: Clients/camera_common.py
python Clients/camera1.py --camera-id <uuid>            # webcam index 1 (--webcam N)
python Clients/camera2.py --camera-id <uuid>            # webcam index 0
python Clients/camera1_video.py --camera-id <uuid> --video storage/clip.mp4   # loops a file (path relative to cwd)

# Metrics + load simulation (P0-6; details in tools/bench/README.md). pip install -r tools/bench/requirements.txt
curl localhost:8000/metrics                                   # Prometheus text; METRICS_TOKEN (optional) = Bearer token
python tools/bench/run_bench.py --scenario S2 --duration 60 --video <file.mp4>   # starts an OFFLINE server (Supabase + notifications stubbed), simulators, prints a BENCHMARKS.md row
python tools/bench/face_eval.py [--max-images 300]            # P3-2: FAR/FRR/ROC of the face stack on public LFW (downloads ~230 MB to ~/.cache, set PYTHONUTF8=1); rewrites docs/img/face_*.png
python tools/bench/run_server_offline.py --ai on                 # just the offline server (password "bench" for any camera id)
python tools/bench/sim_cameras.py --mode rtsp --n 4 --video <file.mp4> --server rtsp://127.0.0.1:8554   # H.264 cameras → MediaMTX

# Automated tests (no models, no network; markers `models`/`integration` are skipped by default)
cd CameraServer && pytest -m "not models and not integration" && ruff check .

# Manual demo scripts (cv2.imshow, real models), not pytest; paths are relative to the script, any cwd works
python CameraServer/scripts/manual/test_Yolo.py

# Website (dev server on :8080)
cd Website/pi-cam-dash && npm install && npm run dev
npm run lint
npm run build

# Detector training (see ssd-pytorch/README.md)
cd ssd-pytorch && python train.py --pretrained_weights pretrained_weights.pth
python inference.py --model checkpoints/best_model.pth --image <img> --output out.jpg
```

Dev machine is Windows. Server paths are cross-platform since P0-2 (`pathlib` + `BASE_DIR`); `Clients/*.py` still use Windows-style relative paths.

## Architecture (CameraServer)

**Wiring.** `app/main.py` builds singletons at import time (`FaceEmbeddingService`, `FaceRecognitionService`, the process-wide `FaceWorker` and `InferenceEngine`, `RestrictedZoneService`, `CameraManager`) and the `lifespan` handler puts them plus the stream-token dicts on `app.state`; startup starts the inference scheduler (`inference_engine.start()`) and the recorder watchdog (`camera_manager.start()`), shutdown runs `camera_manager.stop_all()` in a thread (every open segment finalized), then `face_worker.stop()`, then `inference_engine.stop()` (pending detection futures cancelled, scheduler joined). Routes reach everything through `request.app.state` — there is no DI.

**Per-camera pipeline.** One `StreamRecorder` (`services/streamming_service.py`) per camera, owned by `CameraManager` (`services/camera_service.py`). **Only the camera websocket creates recorders**: `await asyncio.to_thread(camera_manager.get_or_create, id)` after `accept()` (blocking: Supabase + model loading; per-camera creation lock, different cameras load in parallel; missing camera → `CameraNotFound` → close 4404). **REST routes use `camera_manager.get(id)`** (never creates): if no recorder, they only update the DB/caches (zones cache, embeddings cache; flags are persisted by the website) and answer `live: false`; the recorder reads them when created. `/video_stream` on a camera without recorder → 404. Each recorder has its own ByteTrack tracker; the detector and the face models are process-wide (see *Inference engine* and *Face pipeline*): the first recorder's constructor loads YOLO via `inference_engine.warmup()` (in the `to_thread`), later ones reuse it. Each recorder, queries Supabase (owner, notification accounts, feature flags), and starts two named daemon threads; `NotificationService` adds a third (ended by `stop()`).

Recorder lifecycle (`services/recorder_lifecycle.py`, pure state machine with injectable clock, tested in `tests/test_recorder_lifecycle.py`): `ACTIVE` (frames arriving) → `IDLE` on WS disconnect or no frame for `RECORDER_IDLE_TIMEOUT_SECONDS` (10) → `ACTIVE` again on the next frame (new segment) → `STOPPED` when IDLE with no camera attached for `RECORDER_EVICT_AFTER_SECONDS` (600): removed from the manager, gauges removed, `request_stop()` + `join(timeout)`, FrameHub closed (open viewers' streams end). `mark_idle` drops queued frames and sets `_finalize_requested`; only the worker thread talks to the recorder's `SegmentWriter` (`_finalize_segment` → `finalize()`; the worker's `finally` → `close()`, which encodes what is queued and joins the encoder thread), and only the encoder thread touches the mp4 container / `meta.json`, so each segment is closed exactly once. A watchdog thread (`CameraManager.tick`, 1 s) applies idle timeout/eviction and mirrors ACTIVE into `cameras.is_online` (service role, off the event loop; see BUG-17). One ingest connection per camera: `connect()` makes a newer connection replace the old one (old closed with 4409, its cleanup is a no-op) because a reconnecting camera would otherwise be locked out by a half-open old socket. `GET /cameras/{id}/status` (owner/admin) → `{state: active|idle|offline, online, connected, last_frame_age_seconds, fps, viewers, …}`.

Frame flow:
1. `/ws_camera/{camera_id}` (`api/ws_routes.py`) receives binary JPEG and `push_frame(bytes, received_at)` into `in_queue(maxsize=2)` (drop-oldest) — no decoding on the event loop. Text message `{"type":"hello"}` sets `camera_info`.
2. `_worker_loop` (`_worker_body`): takes an item, (AI off: drains to the newest), decodes it (`decode` stage; undecodable → dropped). Right after decoding, the **raw** frame (no boxes/FPS text) and its WS receive time go to `SegmentWriter.write` (copy + bounded queue, never blocks; see *Recording* below). If person detection is off → draw FPS, publish, sleep the rest of `1/fixed_fps`. Otherwise on every `frame_skip`-th frame (`FRAME_SKIP` setting, default 2) `_detect` = `inference_engine.submit(camera_id, frame).result(INFERENCE_TIMEOUT_SECONDS)` (YOLO, class `person` only; no answer — cancelled, timeout, error — → treated as a non-detection frame, tracker not stepped) → ByteTrack (`ai/trackers/bytetrack_tracker.py`, stepped only on detection frames, even with 0 detections; skipped frames redraw the last `Track`s) → zones → `IntrusionManager` (detection frames only; anchor point `INTRUSION_ANCHOR` = `foot` (bottom centre, default) or `center` in the zone polygons for `INTRUSION_HOLD_SECONDS` (2) → reported once per track until it leaves; `reset()` whenever the tracker resets, BUG-16) → `_emit_intrusion` (see Events below) → `_face_step` (non-blocking: submits crops to the `FaceWorker`, reads per-track identities; see *Face pipeline*) → draw boxes → `_publish(frame)` (sets `last_drawn_frame`, then `hub.publish_bgr`).
3. Events (P1-7, `services/event_sink.py`): the worker builds an `IntrusionEvent` (uuid `id`, zone ids/names, identity = the track's confirmed face (`face_policy.identity`) or `None` = unknown, `started_at` = zone entry) and calls `publish_event(event, deduper, sink, frame)`: `EventDeduper` drops it if every `(camera, zone id, identity or "unknown")` key fired within `EVENT_COOLDOWN_SECONDS` (30; track-id changes no longer re-alert, but two different unknown people in one zone within the cooldown give one event), else the raw frame is copied and `sink.emit()` does `put_nowait` (full → `events_dropped_total`, cooldown not started). `EventSink` is the interface P2-3 replaces with Redis Streams; today `LocalEventSink` = bounded queue (50) + thread `events-<cam8>` per recorder: snapshot `saved_images/<cam>/<day>/HHMMSS_mmm_<id8>.jpg` (raw frame) → **insert the `events` row first** (failure, e.g. table missing, is logged + `events_total{status="db_error"}` and the alert still goes out) → owner's accounts from `NotificationAccountCache` (`services/notification_accounts.py`, per user, TTL `NOTIFICATION_ACCOUNTS_CACHE_TTL_SECONDS` 60, keeps the last list if Supabase is down) → `NotificationService.notify` (`services/notification_service.py`: per channel *and recipient* tenacity retry, `NOTIFY_RETRY_ATTEMPTS` 6, exponential `NOTIFY_RETRY_INITIAL_SECONDS` 2 … `NOTIFY_RETRY_MAX_WAIT_SECONDS` 60, `PermanentNotifyError` (4xx, bad auth, missing image) not retried; waits are `stop_event.wait`, so `recorder.stop()` interrupts them) → `update notify_status` (`{channel: {status: sent|partial|failed|skipped, sent, failed, attempts, error}}`). Senders in `utils/notification.py`: `GmailSender` (yagmail created lazily on the sender thread, dropped and rebuilt after any failure, which covers Gmail closing idle SMTP sessions), `TelegramSender` (HTTP timeout `NOTIFY_TIMEOUT_SECONDS`, 429/5xx/network retried); error strings go through `redact()` (the bot token is in the URL) — never log raw request URLs. `sms` accounts are reported `skipped`. Events still queued when a recorder stops are dropped (counted). `POST /notification-accounts/refresh` (user JWT, `api/notification_routes.py`) invalidates the caller's cache entry; the website calls it after every account edit.
**Recording (P1-6)** — `services/segment_writer.py`, one per recorder (`RECORDING_ENABLED`, default true; Phase 2 moves recording to MediaMTX), own thread started on the first frame. PyAV/libx264 (`veryfast`, `zerolatency`, `RECORDING_CRF`=23, GOP 30) into **fragmented MP4** (`frag_keyframe+empty_moov+default_base_moof`, `frag_duration` 1 s, flushed per fragment: after a kill -9 the file plays up to ≈ the last second). PTS = receive timestamp − segment's first frame (1/90000), so the video is VFR and plays at real speed; each packet's duration is the gap to the next frame, so consecutive segments are back to back. Segments rotate on the local wall clock every `RECORDING_SEGMENT_SECONDS` (60, aligned: `record_HHMM00.mp4`), at local midnight, on resolution change, backwards clock jump > 1 s, IDLE (`finalize`) and stop (`close`). Queue full (`RECORDING_QUEUE_FRAMES`=60) → frame dropped, `camera_frames_dropped_total{stage="record_queue"}`; encode time is stage `record_encode` (`record` = copy+enqueue on the worker). Metadata: `meta.json` entry at open/close (atomic tmp+replace, encoder thread only) and `recordings` row insert/update through `RecordingStore` (`services/recording_catalog.py`, one shared background thread, every DB failure logged **once per operation** until it works again — the table is optional). `/video_day_detail` = DB rows ∪ `meta.json` (by file; finished DB row wins; files missing on disk skipped; legacy `HH:MM:SS` entries get `started_at`/`ended_at` derived) → segments `{file, start, end, started_at, ended_at, duration_ms, size_bytes, codec}`; `/video_days` lists the day folders on disk; `/videos/delete` also deletes that day's rows. VideoPlayback builds its timeline from `started_at`/`ended_at` (epoch seconds, shown in browser-local time; falls back to `day`+`HH:MM:SS` for old servers). Segments cut by a crash keep `end=null` and stay hidden (BUG-19).

4. Viewers: `GET /video_stream?token=&camera_id=[&max_fps=]` reads from the recorder's `FrameHub` (`services/frame_hub.py`). The worker thread JPEG-encodes each frame **once** (quality `MJPEG_QUALITY`) and only while `hub.viewer_count > 0`; `publish` wakes every viewer's `asyncio.Event` via `loop.call_soon_threadsafe`. Each viewer is an async generator that waits for `seq > last_seq` (1 s timeout → disconnect / `/close_stream` check) and always takes the newest frame, so slow viewers skip frames and nothing is queued per viewer. Max `MJPEG_MAX_VIEWERS` per camera (503 beyond). Parts carry `Content-Length`. Never put blocking calls (`time.sleep`, `imencode`) in the async route.

Logging/health: `LOG_FORMAT=json|text` (compose forces json; one object per line with `request_id`/`camera_id`/`event_id` from `app/core/logging.py` contextvars, use `with log_context(camera_id=...)`). Every response carries `X-Request-ID`. `/healthz` = liveness, `/readyz` = readiness (`app/core/health.py`), both public. Prometheus config/alerts in `infra/prometheus/`; add new scrape jobs there (`api` and `mediamtx` are live; placeholders for worker/event-consumer are commented). A new metric worth watching goes into `infra/grafana/dashboards/camera-ai.json` too.

Metrics: `app/core/metrics.py` declares every Prometheus metric (labels only `camera`/`stage`/`channel`/`status`, never `track_id`); instrument with `with stage_timer("detect"):`. `GET /metrics` is `app/api/metrics_routes.py`. New pipeline stages or counters go there, and into the table in `tools/bench/README.md`.

Cross-thread state on the recorder (`person_detection_enabled`, `face_recognition_enabled`, `zone_update_requested`, `polygons`) is guarded by `state_lock`; route handlers flip flags and the worker applies them on its next frame. Face state (`gallery`, `_face_tracks`, `_face_generation`) has its own `_face_lock`; lock order is `state_lock` → `_face_lock`, FaceWorker callbacks take only `_face_lock`.

**Media server (P2-1).** `PIPELINE_MODE` = `legacy_ws` (default: JPEG over `/ws_camera`, the API records with `SegmentWriter`) | `media_server` (cameras push H.264 to MediaMTX, which records; `settings.api_recording_enabled` is false so recorders get no `SegmentWriter`; the WS ingest + AI still run until P2-2 moves the AI onto RTSP). MediaMTX `bluenviron/mediamtx:1.23.0` (pinned; `infra/mediamtx/mediamtx.yml` follows that version's schema, any key can be overridden by `MTX_<KEY>` env), only paths `cam/<camera uuid>`, RTSP over TCP only, RTMP/SRT/MoQ off.

```
camera ──H.264 RTSP/WHIP──▶ mediamtx ──fMP4──▶ storage/media_recordings/cam/<id>/<YYYY-MM-DD>/<HH-MM-SS-ffffff>_Z.mp4 (60 s segments, UTC)
  (camera_rtsp.py)          │  ▲ every publish/read/playback/api/metrics:        └─ playback :9996 /list, /get (P2-5)
                            │  └─ POST api:8000/internal/mediamtx/auth  (allow = 2xx)
                            ├──RTSP──▶ AI worker (P2-2, internal credential)
                            └──WHEP / LL-HLS──▶ browser (P2-4, stream token)
```

Auth hook `POST /internal/mediamtx/auth` (`api/mediamtx_routes.py` = HTTP + caller check, `services/mediamtx_auth.py::MediaMTXAuthorizer` = decision table, `tests/test_mediamtx_auth.py`): `publish` → device token (RTSP password or WHIP Bearer; hash checked against `cameras.device_token_hash`, never cached); `read` → stream token, `playback` → playback token (P0-4, bound to the camera in the path, wrong camera 403, bad/expired 401); internal credential `MEDIAMTX_INTERNAL_USER`/`MEDIAMTX_INTERNAL_PASSWORD` (empty = off) → read/playback on any camera + MediaMTX `api`, never publish; `metrics` anonymous while `MEDIAMTX_METRICS_ANONYMOUS` (default true; port not published); pprof/ui/unknown → 403; no credential → 401 (RTSP clients only send credentials after that challenge); Supabase down → 503. Bearer values arrive as `token`, RTSP basic auth as `password`; the token is accepted from either. Caller check: with `MEDIAMTX_HOOK_SECRET` the hook needs it as the Basic-auth password (compose puts it in `MTX_AUTHHTTPADDRESS=http://mediamtx:<secret>@api:8000/...`), without it only loopback/private IPs are answered. The body holds credentials: log only action/path/protocol/ip/decision. Readers over RTSP pass the stream token as `?token=` (MediaMTX maps it to `token`), not in the URL userinfo (ffmpeg cuts `user:pass` at 127 chars). An open session is not cut when its token expires (no `expireAt` in the answer), same as MJPEG. Measured ingest at 640x360@15 fps: JPEG q80/WS 3.23 Mbit/s vs H.264 800k/RTSP 0.70 Mbit/s (docs/BENCHMARKS.md).

Raspberry Pi as a camera: `rpicam-vid --codec h264 --inline` uses the hardware encoder and pipes into `camera_rtsp.py --source -` (`-c:v copy`, no CPU encode; `--inline` repeats SPS/PPS so a reconnect can resume); alternatively run MediaMTX on the Pi with `source: rpiCamera` and forward. Details in `Clients/README.md`.

**Inference engine (P1-5).** `ai/inference_engine.py`, `get_inference_engine()` (no FastAPI import: reusable by the P2-2 worker process; tests inject a fake via `CameraManager(..., inference_engine=)` / `StreamRecorder(..., inference_engine=)` / `set_inference_engine`). One detector (backend from `DETECTOR_BACKEND`, only `ultralytics-onnx` = `ai/detectors/yolo_detector.py::Yolo_Detect` for now; P3-1 adds more in `create_detector`) loaded lazily once (log `Inference engine …: detector loaded … (load #1)`; Ultralytics itself prints two `Loading … for ONNX Runtime inference` lines per load) plus one scheduler thread. `submit(camera_id, frame, ts) -> Future[InferenceResult]` never blocks; **latest-only** (a camera's unserved request is replaced, old future cancelled, `inference_replaced_total{camera}`, the replacement keeps its place in line); batches of up to `min(INFERENCE_BATCH_SIZE, detector.max_batch)` taken FIFO by first wait time (no camera starves), waiting at most `INFERENCE_MAX_WAIT_MS` after the oldest request when the batch could grow; a detector exception is set on every future of the batch; `cancel(camera_id)` (recorder `request_stop`) and `stop()` cancel pending futures. `max_batch` comes from the ONNX input shape after a warm-up: `best.onnx` has a **fixed batch of 1**, so today requests run one at a time, round-robin, on the single shared session (PERF-10: needs the `.pt` to re-export with `dynamic=True`). Metrics: `inference_batch_size`, `inference_wait_seconds`, `inference_pending`, stage `detect` = one detector call (timed on the scheduler thread).

**Face pipeline (P1-4).** One `FaceEngine` per process (`ai/recognizers/face_engine.py`, `get_face_engine()`): RetinaFace + ArcFace loaded lazily on first use (log line `Face models loaded … (load #1)`), shared by `FaceEmbeddingService` (uploads) and the `FaceWorker`; ORT `session.run` is thread-safe and uniface keeps no per-call state, so inference takes no lock. Its ORT sessions are rebuilt with `FACE_ORT_THREADS` (2) intra-op threads and no spin-waiting, because they run concurrently with YOLO (ORT defaults made the two fight for every core: more dropped frames). `FaceGallery` (`ai/recognizers/face_gallery.py`) is immutable: `names`, `matrix` (K×D float32, L2-normalized), `labels`; `match(q, strategy)`: `max` = `matrix @ q` + argmax, `mean` (default, `FACE_GALLERY_STRATEGY`) = cosine to the person's normalized mean embedding, `top2` = mean of the two best (no FAISS, see `docs/adr/0001-face-gallery-no-faiss.md`). `FaceRecognitionService` caches one gallery per camera; `recorder.update_embeddings()` swaps it in atomically and resets identities (no model reload, no stall). `services/face_worker.py`: `FaceWorker` = `FACE_WORKERS` threads behind a bounded queue (`FACE_QUEUE_SIZE`; full → crop dropped, `face_dropped_total{camera}`; `face_queue_depth`; stage `face` timed on the worker); jobs carry a copied crop, the gallery current at submit time and a generation token, and results are discarded if the gallery/flags were reset or the track is gone. `IdentityPolicy` per track: submit only on detection frames for boxes ≥ `FACE_MIN_BOX_PX`, one job in flight, burst until 3 face results, then retry every `FACE_RETRY_INTERVAL` up to `FACE_MAX_ATTEMPTS`; a name is confirmed (sticky) when 2 of the last 3 results agree with score ≥ `FACE_THRESHOLD` (0.37 since P3-2 = FAR ≤ 0.1 % per frame on LFW; re-measure with `tools/bench/face_eval.py` if the models or the gallery size change); label `Recognizing...` until then (ASCII: cv2 fonts can't draw Vietnamese), `Unknown` after a full window without consensus. Quality filter in the worker: `FACE_MIN_FACE_PX` (32), `FACE_MIN_DET_SCORE`, optional `FACE_MIN_SHARPNESS` / `FACE_MAX_YAW` (off: no measured gain; signals in `ai/recognizers/face_quality.py`); a rejected crop is `no_face` (missing vote), never an Unknown vote. Empty gallery → no jobs, label `Unknown`. Intrusion events use the confirmed identity or Unknown.

**Auth model (P0-4)** — three identities, code in `app/core/auth.py` + `app/core/tokens.py`:
- *User*: every REST route needs `Authorization: Bearer <Supabase access token>`. `SupabaseJWTVerifier` picks the key from the token header against an allow-list: `HS256` → `SUPABASE_JWT_SECRET`; `RS*/ES*/PS*/EdDSA` → key with that `kid` from `<SUPABASE_URL>/auth/v1/.well-known/jwks.json` (cached 10 min); `none`, other HS algs, `oct` JWKs → 401. Checks `aud=authenticated`, `iss=<url>/auth/v1`, `exp`, `sub`. Dependencies: `current_user`; `camera_owner` for `{camera_id}` path routes; `camera_guard` → `guard.check(data.camera_id)` for body/form routes (owner = `cameras.user_id`, or `user_roles.role='admin'`; lookups cached `AUTH_CACHE_TTL_SECONDS`; unknown camera = 403). Public: `/healthz`, `/readyz`, docs (`ENABLE_DOCS`), `/metrics` (own token). `tests/test_auth.py::test_route_inventory` fails when a route is added — authenticate it, then update the list.
- *Viewer*: `<img>`/`<video>` cannot send headers → `POST /cameras/{id}/stream-token` (60 s, checked when `/video_stream` connects) / `playback-token` (15 min, checked on every `/play_video` range request). Stateless HS256 with `STREAM_TOKEN_SECRET` (random per process if unset), claims `aud`=scope, `sub`, `cam`, `jti`; wrong camera → 403, bad/expired → 401. `/close_stream` (JWT + own token, may be expired) stops viewers with that `jti` via `ViewerRegistry`.
- *Device*: `POST /cameras/{id}/device-token` (owner) returns a random 32-byte token once; `cameras.device_token_hash` keeps its SHA-256. `/ws_camera/{id}` reads `Authorization: Bearer` (fallback `?token=`, see SEC-9) and checks it **before** `accept()`; failure → close 4401 (uvicorn sends HTTP 403 on the wire) and no recorder is created. Rotation does not drop an open connection.
- *Backend → Supabase* uses `SUPABASE_SERVICE_ROLE_KEY` (bypasses RLS; falls back to the anon key with a warning). Routes must check ownership before touching a camera.
- TLS is not terminated by uvicorn: in production put a reverse proxy (Caddy, planned in P2) in front and use `https://`/`wss://` URLs in `cameras.stream_url` and `--server`; tokens travel in headers/query and must not cross plain HTTP outside a LAN.

**Supabase is the control plane, local disk is the data plane.** Supabase tables (schema in `Website/pi-cam-dash/supabase/migrations/`, plus `cameras.person_detection_enabled/face_recognition_enabled` which exist only in `src/integrations/supabase/types.ts`): `cameras` (owner, `stream_url`, `device_token_hash`, flags, `is_online`; `password` is dropped by the P0-4 migration), `restricted_zones` (`polygon_points` normalized 0–1, scaled to frame size at runtime), `notification_accounts` (`type` gmail|telegram|sms, `value`), `events` (P1-7 migration: one row per intrusion event, written only by the server with the service role; users SELECT/DELETE their own via RLS on `user_id`, admins SELECT; index `(camera_id, started_at desc)`; `snapshot_path` is relative to `SAVED_IMAGES_PATH`; Dashboard shows the last 10 in `src/components/RecentEvents.tsx`), `profiles`, `user_roles`, `messages`, `recordings` (P1-6: one row per mp4 segment, `path` = `<YYYY-MM-DD>/record_HHMMSS.mp4` relative to the camera folder, `started_at`/`ended_at` timestamptz, `duration_ms`, `size_bytes`, `codec`; written only by the server, owners/admins SELECT). All tables have RLS by `auth.uid()`. Repositories in `app/database/repositories/` are thin static wrappers over the supabase-py client.

Disk layout under the paths configured in `.env` (`CameraServer/storage/` in dev):
- `recordings/<camera_id>/<YYYY-MM-DD>/record_HHMMSS.mp4` (H.264 fMP4, raw frames, real timestamps; day/time = server-local start of the segment) + `meta.json` (`[{file,start,end,started_at,ended_at,duration_ms,size_bytes,codec}]`; pre-P1-6 entries only `{start,end,file}`; entries with `end=null` are hidden by the API; a segment ends on the wall-clock boundary, at midnight, on idle/disconnect, or shutdown; a name already taken moves to the next free second)
- `saved_images/<camera_id>/<YYYY-MM-DD>/HHMMSS_mmm_<event_id8>.jpg` (intrusion snapshots, raw frame; `HHMMSS.jpg` before P1-7)
- `known_faces/<camera_id>/<person>/*.jpg` → `known_face_embeddings/<camera_id>/<person>/*.npy` (ArcFace, L2-normalized; built by `FaceEmbeddingService.embedding` on upload/delete, then rebuilt into a new `FaceGallery` by `FaceRecognitionService.reload_one_person_embedding` and swapped into the running recorder by `recorder.update_embeddings()`)

**Path safety (P0-3).** Every storage route builds paths only via `app/core/storage.py`: validate each user-supplied part (`validate_camera_id` = UUID, `validate_day`, `validate_video_filename`, `validate_image_name`, `validate_album_name`) and join with `safe_join(root, ...)`, inside `with bad_request_on_invalid_path():` so violations become HTTP 400. Never `os.path.join` request input directly. `/play_video` takes `filename=<YYYY-MM-DD>/record_HHMMSS.mp4`. Known-face uploads are renamed server-side (sanitized stem, extension from magic bytes, ≤20 files × 5 MB). Zip downloads are per-request temp files outside storage. Tests: `pytest CameraServer/tests/test_storage.py` (dummy env from `tests/conftest.py`, temp dirs for storage).

**Website ↔ server contract.** `cameras.stream_url` stores the server *base URL*. All browser → server calls go through `src/lib/api.ts`: `serverBaseUrl()` (one rule: drop a legacy `/stream…`/`/video_stream…` path, query and trailing `/`, keep a proxy base path), `apiFetch`/`apiPost` (attach `Authorization: Bearer` from `supabase.auth.getSession()`, throw `ApiError` on non-2xx), `getStreamUrl`/`closeStream`, `getPlaybackToken`/`playVideoUrl`, `createDeviceToken`, `refreshNotificationAccounts` (one `POST /notification-accounts/refresh` per distinct server of the user's cameras; Profile calls it after add/edit/delete and from the sync button). Never call `fetch(stream_url…)` directly. Live view (`CameraView.tsx`): `getStreamUrl` → `<img src>`; online indicator polls `getCameraStatus` (`GET /cameras/{id}/status`, 5 s) and refreshes the stream URL when the camera comes back; the browser no longer writes `cameras.is_online` (the server does); the zone editor fetches its own fresh URL; `closeStream` on leave/unmount; each tab has its own token. Zip downloads (images, known faces) go through `apiFetch`; recorded video uses a playback token in the `<video src>` query. Feature toggles call the server endpoint and also persist to Supabase on save; the server only reads the DB flags when a recorder is created.

**Admin user management** goes through the `admin-users` Edge Function (`supabase/functions/admin-users/`, Deno): `index.ts` wires Supabase, `handler.ts` is the pure request flow (OPTIONS → 401 → 403 non-admin via `has_role` → 400 validation → action), `validate.ts` parses input. The browser calls it only via `src/lib/adminUsers.ts` (`supabase.functions.invoke`); `supabase.auth.admin.*` must never appear under `src/`. Actions: `list`, `create`, `update` (email, password, metadata, role).

`src/integrations/supabase/client.ts` and `types.ts` are generated by Lovable/Supabase; `src/components/ui/` is shadcn — regenerate rather than hand-edit.

## Known problems

Full list with file:line references is in `docs/REVIEW.md` — check it before "fixing" something that a later plan task already redesigns.

## CI

`.github/workflows/ci.yml` runs on push/PR to `main`: job `server` (ruff check + pytest) and job `web` (npm ci, lint, build). `ruff format` is not enforced yet (deferred to avoid mass diffs); eslint `no-explicit-any` is a warning.
