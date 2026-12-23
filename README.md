# Camera-AI

[![CI](https://github.com/J4Fsake/Camera-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/J4Fsake/Camera-AI/actions/workflows/ci.yml)

A self-hosted multi-camera surveillance system with real-time person detection. Cameras push H.264 to a
media server, a separate AI worker detects and tracks people, recognises known faces and raises an
**intrusion event** when someone stays inside a restricted zone; owners get the alert (Gmail / Telegram)
with a snapshot, watch the live view in the browser with boxes drawn client-side, replay recordings from a
timeline, and can search past events in natural language.

<!-- TODO(owner): record a 20-30 s demo (live view with boxes + a zone alert + the timeline) and put it here:
     ![demo](docs/img/demo.gif) -->
> Demo GIF / screenshots: _placeholder, to be recorded by the owner._

## Features

- **Live view** over WebRTC (WHEP), falling back to LL-HLS, then MJPEG; detection boxes, identities and
  restricted zones are drawn on a canvas in the browser, the video itself is never modified.
- **Person detection** (YOLO11n, OpenVINO on CPU) + **ByteTrack** + **restricted zones** with a hold time,
  per-camera cooldown and de-duplication.
- **Face recognition** of known people (RetinaFace + ArcFace, 2-of-3 voting per track); unknown faces are
  reported as "unknown". Thresholds were evaluated on public LFW (`docs/BENCHMARKS.md`).
- **Notifications** by Gmail and Telegram with retry, idempotent delivery (no duplicates on redelivery),
  dead-letter queue and a notification log.
- **Recording and playback**: MediaMTX writes 60 s fMP4 segments without re-encoding; the website shows a
  24 h timeline with event markers.
- **Natural-language event search** (optional, Claude API, per-camera opt-in): "who entered the storage
  zone after 10 pm last week?" (`docs/adr/0006-nl-event-search.md`).
- **Operations**: Supabase JWT auth with per-camera ownership, per-device tokens for cameras, short-lived
  stream tokens, Prometheus metrics, Grafana dashboard, structured JSON logs, health/readiness endpoints.

## Architecture

```mermaid
flowchart LR
    CAM["Camera or Raspberry Pi<br/>Clients/camera_rtsp.py"] -->|"H.264 over RTSP + device token"| MTX["MediaMTX<br/>record, WebRTC, LL-HLS, playback"]
    MTX -->|"auth hook"| API["API<br/>FastAPI"]
    MTX -->|"RTSP, internal credential"| WRK["AI worker<br/>detect, track, zones, faces"]
    WRK -->|"XADD detections"| RED[("Redis Streams")]
    WRK -->|"XADD events + snapshot"| RED
    RED -->|"XREAD detections"| API
    RED -->|"consumer group notifier"| CON["Event consumer"]
    CON --> SB[("Supabase<br/>Postgres, Auth, RLS")]
    CON -->|"alerts"| NOTIF["Gmail / Telegram"]
    API --> SB
    API -.->|"control: zones, flags"| RED
    WEB["Browser<br/>React dashboard"] -->|"JWT, stream token"| API
    WEB -->|"WHEP / LL-HLS"| MTX
    WEB -->|"overlay websocket"| API
    WEB --> SB
```

Components, sequence diagrams (live + overlay, intrusion → alert with retry/DLQ, auth, playback) and the
data model are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Every trade-off has an ADR in
[`docs/adr/`](docs/adr/README.md).

**Tech stack**

| Area | Used |
|---|---|
| API / workers | Python 3.11, FastAPI, uvicorn, PyAV, OpenCV, pydantic-settings |
| AI | YOLO11n person detector on OpenVINO (ONNX Runtime / TFLite selectable), `supervision` ByteTrack, uniface (RetinaFace + ArcFace) |
| Media | MediaMTX 1.23.0 (RTSP ingest, WebRTC/WHEP, LL-HLS, fMP4 recording, playback) |
| Messaging | Redis 8 Streams (detections, events, dead letters) + pub/sub (control) |
| Data / auth | Supabase (Postgres + RLS, Auth, Edge Function `admin-users`) |
| Website | React 18, Vite, TypeScript, shadcn/ui, hls.js |
| Observability | Prometheus, Grafana, JSON logs |
| Optional | Anthropic Claude API (event descriptions and natural-language search) |
| CI | GitHub Actions: ruff + pytest, eslint + build |

## Quick start

Camera-AI uses **Supabase as its control plane** (users, cameras, zones, events), so you need your own
Supabase project; there is no local stand-in. Everything else runs from this repo.

Prerequisites: Docker with Compose v2, Node.js 22, `ffmpeg` and Python 3.11 on the machine that plays the
camera, and a free [Supabase](https://supabase.com) project. A full build downloads CPU PyTorch and the
face models, so the first `docker compose build` takes several minutes.

### 1. Supabase

1. Create a project. Note the project URL, the publishable (anon) key, the **service-role** key and, if the
   project still signs access tokens with HS256, the legacy JWT secret (Project Settings → API / JWT Keys).
2. Create the schema. On a **new, empty** project the shortest way is one script: paste
   [`Website/pi-cam-dash/supabase/bootstrap/fresh_project.sql`](Website/pi-cam-dash/supabase/bootstrap/fresh_project.sql)
   into the SQL editor and run it (one transaction; same result as the whole migration chain). Otherwise
   apply every file of [`Website/pi-cam-dash/supabase/migrations/`](Website/pi-cam-dash/supabase/migrations/)
   **in file-name order** (SQL editor, or `supabase link --project-ref <your-ref>` then `supabase db push`
   from `Website/pi-cam-dash/`); never both. Without the schema the server cannot see any row and answers
   401/403. Then sign up on the website once and make yourself admin with the snippet at the end of
   `fresh_project.sql`.
3. Optional, only for the website's Admin page (user list/create/edit):
   `supabase functions deploy admin-users` from `Website/pi-cam-dash/` (the platform injects the keys it needs).

### 2. Configuration: one `.env` file

Every part of the repo (server, AI worker, event consumer, docker compose, the website's Vite build, the
camera clients) reads the **same** file, `.env` at the repo root:

```bash
cp .env.example .env     # git-ignored; never commit it
```

Edit `.env`:

| Key | Value |
|---|---|
| `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY` | project URL and publishable (anon) key; used by the website **and** the server. Never put the service-role key in a `VITE_*` key: those are built into the website |
| `SUPABASE_SERVICE_ROLE_KEY` | service-role key (server side only) |
| `SUPABASE_JWT_SECRET` | only if the project signs HS256 (asymmetric keys are verified through JWKS) |
| `STREAM_TOKEN_SECRET` | `python -c "import secrets; print(secrets.token_urlsafe(48))"` (>= 32 chars) |
| `CORS_ORIGINS` | default `http://localhost:8080` (the website dev server) is fine locally |
| `PIPELINE_MODE` | `media_server` |
| `MEDIAMTX_INTERNAL_PASSWORD` | any long random string (the worker reads RTSP and the MediaMTX API with it) |
| `GMAIL_*`, `TELEGRAM_BOT_TOKEN` | your sender accounts, or **empty** to disable a channel (the example values are dummies) |
| `MEDIAMTX_HOOK_SECRET` | optional, url-safe random string: compose passes it to `api` and `mediamtx` (without it the auth hook only answers private-network callers) |
| `VITE_API_BASE_URL` | `http://localhost:8000` (the API as the browser reaches it) |
| `CAMERA_ID`, `CAMERA_DEVICE_TOKEN` | filled in step 3 (read by the scripts in `Clients/`) |

The server logs which file it read at startup (`Config: …`). An old `CameraServer/.env` is used only when
there is no repo-root `.env`.

### 3. Server stack

```bash
docker compose up --build
```

This starts `api` (:8000), `mediamtx` (RTSP :8554, LL-HLS :8888, WebRTC :8889 + ICE :8189, playback :9996),
`redis`, `worker`, `event-consumer`, `prometheus` (:9090) and `grafana` (:3000, login `admin` /
`GRAFANA_ADMIN_PASSWORD`, default `admin`: change it for anything shared). To run only the pipeline:
`docker compose up --build mediamtx redis api worker event-consumer`. Check `http://localhost:8000/healthz`
and `http://localhost:8000/readyz` (also checks Supabase and Redis). Viewers on other machines need
`MEDIAMTX_WEBRTC_ADDITIONAL_HOSTS=<server LAN IP>` for WebRTC (otherwise they fall back to LL-HLS).

### 4. Website

```bash
cd Website/pi-cam-dash   # reads the VITE_* keys of the repo-root .env
npm install
npm run dev              # http://localhost:8080
```

Sign up, then **Dashboard → add a camera**. Open the camera: its UUID is the last part of the URL
(`/camera/<uuid>`). Edit the camera:

1. **"Tạo token thiết bị"** (create a device token): the token is shown **once**; put it and the camera
   UUID into `.env` as `CAMERA_DEVICE_TOKEN` / `CAMERA_ID`.
2. Turn on **"Bật Chế độ Giám sát"** (person detection; **off by default**: the worker only runs
   pipelines for cameras that have it on) and save. Face recognition is the switch below it.
3. Optional: add notification accounts under Profile, and draw a restricted zone on the camera page.

### Deploying the website (Vercel)

`Website/pi-cam-dash/vercel.json` builds the Vite app and rewrites every path to `index.html` (SPA routes).
From `Website/pi-cam-dash/`: `vercel link`, add `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`
(type *config*: it is public) and `VITE_API_BASE_URL` with `vercel env add`, then `vercel deploy --prod`.
Afterwards add the site's origin to `CORS_ORIGINS` in `.env` (restart the API), and in Supabase →
Authentication → URL Configuration set the Site URL to the site and allow `<site>/**` as a redirect URL
(sign-up confirmation and password reset links). `VITE_API_BASE_URL` must be an address the *browser* can
reach: `http://localhost:8000` only works on the machine that runs the server; for other devices publish the
API over HTTPS (reverse proxy or tunnel) and redeploy with that URL.

### 5. Start a camera

```bash
python Clients/camera_rtsp.py --source path/to/video.mp4        # looped file; or --source 0 for a webcam
# CAMERA_ID / CAMERA_DEVICE_TOKEN come from .env (or --camera-id / --token)
```

The client needs `ffmpeg` on PATH (details, Raspberry Pi hardware encoder: [`Clients/README.md`](Clients/README.md)).
The camera turns online in the dashboard within a few seconds, the live view starts over WebRTC, and the
worker starts drawing boxes. Walk into a zone for `INTRUSION_HOLD_SECONDS` (2 s) and the event appears under
"Sự kiện gần đây" and in your notification accounts.

### Without MediaMTX (legacy mode)

`PIPELINE_MODE=legacy_ws` (the default in `.env.example`) needs no Redis, worker or consumer: the API
receives JPEG frames over WebSocket, runs the AI itself and serves MJPEG. Run it with
`cd CameraServer && uvicorn app.main:app --port 8000` (Python 3.11 +
`pip install -r requirements.txt`; on Linux read the PyTorch note at the top of that file) and feed it with `python Clients/camera1_video.py --video clip.mp4`
(camera id and token from `.env`). It is kept as a fallback and as the baseline of the
benchmarks below.

### Tests

```bash
cd CameraServer && pip install -r requirements-dev.txt && pytest -m "not models and not integration" && ruff check .
cd Website/pi-cam-dash && npm ci && npm run lint && npm run build
```

## Results (one laptop, CPU only)

Ryzen 5 5500U (6 cores / 12 threads), 16 GB, no GPU, 640x360 at 15 fps, 1 restricted zone. "baseline" is the
original design (one FastAPI process, JPEG over WebSocket, MJPEG, per-camera YOLO, DeepSORT); "legacy_ws
now" is the same mode after the Phase 1 fixes; "media_server" is the docker compose stack above. Full
tables, method, raw JSON and caveats: [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).

| Scenario | baseline | legacy_ws now | media_server |
|---|---|---|---|
| 1 camera, 1 viewer, AI off: CPU | 102 % | 11 % | 10 % |
| 1 camera, AI on: FPS per camera | 11.6 | 15.0 | 14.9 |
| 1 camera, AI on: total CPU | 842 % | 118 % | 382 % (detects every frame, 14.9/s instead of 7.5/s) |
| Ingest bandwidth per camera | 3.18 Mbit/s | 3.21 Mbit/s | **0.69 Mbit/s** |
| Viewer latency, 1 viewer (p50 / p95) | 94 / 369 ms (MJPEG, end to end) | 99 / 134 ms (MJPEG, glass to glass) | **61 / 78 ms** (WebRTC, glass to glass) |
| 4 cameras, 2 viewers each, AI on: FPS per camera | 3.4 | 13.4 | 5.2 (no viewers; 3.5 with 8 headless browsers on the same machine) |
| 4 cameras: RAM | 1998 MB | 672 MB | 940 MB |
| Cameras at >= 10 fps | not measured (S4: 3.4 fps with 4) | 4 (YOLO every 2nd frame) | 2 (YOLO every frame), 4 with `WORKER_FRAME_SKIP=2` |
| 20 WebRTC viewers of one camera | n/a | n/a | MediaMTX 43 % of one core, AI unaffected |
| Event to notification (p50) | n/a | 2.12 s | 2.29 s (2 s of it is the zone hold time) |

![FPS per camera vs number of cameras](docs/img/bench_fps_vs_cameras.png)

The ceiling is one detector (~21 detections/s in the container); the machine is not CPU-bound (~60 %), and
neither RAM, MediaMTX nor Redis is the limit. Not measured: GPU, several machines, real Gmail/Telegram latency
(stubs at 50 ms), a real Supabase round trip.

## Repository layout

| Path | What |
|---|---|
| `CameraServer/` | FastAPI API (`app.main`), AI worker (`python -m app.worker`), event consumer (`python -m app.event_consumer`) from one codebase |
| `Clients/` | Camera simulators and the RTSP client (webcam, file, Raspberry Pi) |
| `Website/pi-cam-dash/` | React dashboard, Supabase migrations and the `admin-users` Edge Function |
| `infra/` | MediaMTX, Prometheus (alerts) and Grafana (dashboard) configuration |
| `tools/bench/` | Load simulators, full-stack benchmarks, detector and face evaluations |
| `ssd-pytorch/` | Standalone SSD-MobileNetV2 training project, not used at runtime |
| `docs/` | `ARCHITECTURE.md`, `adr/`, `BENCHMARKS.md`, `INTERVIEW.md` (Vietnamese), `SECURITY_CHECKLIST.md`, `REVIEW.md`, `PLAN.md` |

## Known limits

Single-machine tested; one detector process (no camera sharding yet); WebRTC has no TURN, so viewers outside
the LAN use LL-HLS; Redis is a single node; MediaMTX recordings cannot be deleted from the website (only by
retention); TLS needs a reverse proxy in front. The list with IDs is in [`docs/REVIEW.md`](docs/REVIEW.md).
Secrets that were committed early in the history must be rotated and purged: see
[`docs/SECURITY_CHECKLIST.md`](docs/SECURITY_CHECKLIST.md). There is no `LICENSE` file yet.
