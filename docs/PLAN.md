# Kế hoạch cải tiến Camera-AI

Mục tiêu là biến project thành một hệ thống camera AI có kiến trúc rõ ràng, an toàn, đo đạc được, để trình bày khi phỏng vấn. Danh sách lỗi gốc nằm ở `docs/REVIEW.md`, số liệu đo trước/sau ở `docs/BENCHMARKS.md`.

## Cách dùng

- Mỗi phiên làm **một task**: chạy `/next-task` (tự chọn task `TODO` đầu tiên đã đủ phụ thuộc) hoặc `/task P1-3`.
- Brief chi tiết của từng task nằm ở `docs/prompts/<ID>.md`, quy trình chung ở `docs/prompts/README.md`.
- Trạng thái: `TODO` → `IN PROGRESS` → `DONE` (hoặc `BLOCKED: <lý do>`). Cuối phiên ghi một dòng vào Changelog.

## Kiến trúc đích

```
Camera (Pi/Webcam) ──H.264 RTSP/WHIP──▶ MediaMTX ──WebRTC/LL-HLS──▶ Browser (live)
                                          │  └─ ghi fMP4 segment ──▶ Playback (HLS)
                                          └─RTSP─▶ AI Worker: decode → YOLO (ORT/OpenVINO/TRT, batch)
                                                     → ByteTrack → Zone → FaceRec (async)
                                                     └─▶ Redis Streams ─┬─▶ API ──WS──▶ canvas overlay
                                                                        └─▶ Event consumer → snapshot + DB + notify
FastAPI: Supabase JWT auth · REST · metrics (Prometheus) · health
```

Phase 0–1 sửa trên kiến trúc hiện tại (WS JPEG + MJPEG) để có số liệu trước/sau. Phase 2 chuyển sang kiến trúc đích, khi đó MJPEG chỉ còn là fallback.

## Danh sách task

| ID | Task | Đóng các lỗi | Phụ thuộc | Trạng thái |
|---|---|---|---|---|
| **Phase 0 — Nền móng & bảo mật** |||||
| P0-1 | Secrets & vệ sinh repo (.gitignore, gỡ khỏi git index, hướng dẫn rotate + purge history) | SEC-1, OPS-1 | — | DONE |
| P0-2 | Dependencies, cấu hình typed, logging, đường dẫn đa nền tảng, Docker | OPS-2, OPS-3 (một phần), OPS-5 | P0-1 | DONE |
| P0-3 | An toàn đường dẫn file cho mọi endpoint lưu trữ | SEC-2, BUG-11 | P0-2 | DONE |
| P0-4 | Xác thực: Supabase JWT cho user, device token cho camera, token stream gắn camera | SEC-3, SEC-4, SEC-5, SEC-6, SEC-8 | P0-3 | DONE |
| P0-5 | Chuyển thao tác admin sang Supabase Edge Function | SEC-7 | P0-4 | DONE |
| P0-6 | Đo baseline: `/metrics` Prometheus + script giả lập N camera + ghi BENCHMARKS | OPS-3 (một phần) | P0-2 | DONE |
| **Phase 1 — Sửa pipeline hiện tại** |||||
| P1-1 | Frame broadcast hub: mỗi frame encode 1 lần, viewer async chờ frame mới | PERF-1 | P0-6 | DONE |
| P1-2 | Ingest không chặn event loop + vòng đời recorder (idle timeout, lifespan shutdown) | PERF-2, BUG-2, BUG-12 | P1-1 | TODO |
| P1-3 | Tracking: chuyển sang ByteTrack, sửa logic frame skip | BUG-3, PERF-6 | P0-6 | DONE |
| P1-4 | Face recognition: model dùng chung, gallery ma trận, worker async, voting | PERF-3, PERF-4 | P1-3 | TODO |
| P1-5 | Inference engine dùng chung, batch nhiều camera | PERF-5 | P1-4 | TODO |
| P1-6 | Ghi video đúng timestamp, ghi frame gốc, metadata đoạn video vào DB | BUG-1, BUG-8 | P1-2 | TODO |
| P1-7 | Events & notification: bảng events, snapshot không trùng, retry, dedupe, reload tài khoản | BUG-4, BUG-5, BUG-6, BUG-7, BUG-9 | P1-2 | TODO |
| **Phase 2 — Kiến trúc media & message queue** |||||
| P2-1 | MediaMTX + camera đẩy H.264 (RTSP), ghi hình bằng MediaMTX | PERF-7 | P1-6 | TODO |
| P2-2 | AI Worker tách process: đọc RTSP, publish detections lên Redis Streams | — | P2-1, P1-5 | TODO |
| P2-3 | Event pipeline qua Redis Streams consumer group (at-least-once, idempotent) | — | P2-2, P1-7 | TODO |
| P2-4 | Frontend: live bằng WebRTC (WHEP) + overlay bbox trên canvas qua WS | PERF-7 | P2-2 | TODO |
| P2-5 | Playback từ bản ghi MediaMTX + timeline từ DB, thống nhất URL server | BUG-10 | P2-1 | TODO |
| **Phase 3 — Tối ưu model** |||||
| P3-1 | Benchmark & chọn runtime detector (ORT CPU/GPU, OpenVINO INT8, TensorRT FP16) | — | P1-5 | TODO |
| P3-2 | Đánh giá & tinh chỉnh face recognition (threshold, quality filter, eval set) | — | P1-4 | TODO |
| **Phase 4 — Production readiness** |||||
| P4-1 | pytest + CI GitHub Actions (ruff, pytest, npm lint/build) | OPS-4 | P0-2 | DONE |
| P4-2 | Observability: Grafana dashboard, structured logs, healthcheck | OPS-3 | P0-6 | DONE |
| P4-3 | Load test cuối & báo cáo trước/sau | — | P2-4 | TODO |
| P4-4 | README showcase + ARCHITECTURE.md + ADR (trade-off) cho phỏng vấn | — | P4-3 | TODO |
| **Phase 5 — Điểm cộng (tuỳ chọn)** |||||
| P5-1 | Tìm kiếm sự kiện bằng ngôn ngữ tự nhiên (Claude API trên bảng events + snapshot) | — | P2-3 | TODO |

P4-1 có thể làm xen kẽ bất cứ lúc nào sau P0-2. Các task sau đó viết test cho phần mình chạm vào.

## Nguyên tắc chung

- Mỗi task giữ hệ thống chạy được end-to-end (server + client giả lập + website). Không để nhánh hỏng giữa chừng.
- Task hiệu năng phải đo trước và sau bằng script của P0-6, rồi ghi vào `docs/BENCHMARKS.md`.
- Ưu tiên đổi nhỏ, dễ review. Khi task đổi hợp đồng API giữa website và server, sửa cả hai phía trong cùng task.
- Commit chỉ khi người dùng yêu cầu. Mỗi task nên là một commit hoặc PR riêng, message có ID task.

## Changelog

<!-- Mỗi dòng: YYYY-MM-DD · <ID> · <tóm tắt thay đổi> · <số liệu nếu có> -->
- 2026-10-26 · INIT · Tạo CLAUDE.md, REVIEW.md, PLAN.md, prompts và slash commands.
- 2026-12-22 · P0-1 · Root `.gitignore`, `CameraServer/.env.example`, `docs/SECURITY_CHECKLIST.md`; untracked `.env`, 31 `__pycache__`, `Clients/.vs`, `CameraServer/storage` (recordings, snapshots, known faces + embeddings) and `Clients/storage` videos (436 files, kept on disk); test_notifications reads recipients from env; model weights kept in git (option b). Rotate + history purge left to user · pack still 1.73 GiB until purge
- 2026-12-23 · P0-2 · `requirements.txt` (pinned, Py 3.11, CPU torch) + `requirements-dev.txt`; typed `pydantic-settings` config (paths resolved from `CameraServer/`, legacy `.env` keys still accepted, `.env.example` renamed keys); `app/core/logging.py`, all `print`/`verbose` in `app/` → `logging`; `lifespan` instead of `on_event`; model/test paths via `settings`/`Path`; lazy `twilio` (dropped from requirements); deleted `Website/package-lock.json`; `CameraServer/Dockerfile` (python:3.11-slim, non-root, uniface weights pre-fetched) + `.dockerignore` + root `docker-compose.yml` (`api`); shared venv `C:/Users/n21dc/.venvs/camera-ai`. New: OPS-6 (no H.264 encoder in Linux/Docker → no recordings). Not verified: real Supabase / real camera (stubbed repos + synthetic WS frames used) · uv install of requirements-dev ≈ 41 s; server startup ≈ 6 s (local and container); image `camera-ai-api` 3.34 GB
- 2026-12-23 · P4-1 · pytest config in `CameraServer/pyproject.toml` (markers `models`/`integration` skipped by default), `tests/` (PolygonUtils, zone scaling, IntrusionManager with fake clock, settings, API smoke via TestClient; auth/FrameHub/FaceGallery/dedupe/safe_join tests left to the tasks that add them); `FaceEmbeddingService` models now lazy so the app starts without models; `unit_test/` → `scripts/manual/`; ruff check (E4/E7/E9/F, E701/E722/E741 ignored; `ruff format` NOT applied yet to avoid conflicts); `.github/workflows/ci.yml` (server: ruff+pytest, web: lint+build); eslint `no-explicit-any` etc. downgraded to warnings (84 warnings, 0 errors) · 15 tests in ~5 s
- 2026-12-23 · P0-3 · `app/core/storage.py`: `safe_join` (resolve + `is_relative_to`, rejects absolute/drive/NUL parts) and validators (UUID `camera_id`, `YYYY-MM-DD` day, `record_HHMMSS.mp4`, image name, Unicode `album_name` ≤64) → HTTP 400 on every video/image/known-face route incl. list endpoints; `Helper.datetime_safe` removed; known-face upload ignores `file.filename` (sanitized stem + magic-byte ext, random suffix on collision), ≤20 files × 5 MB, `cv2.imdecode` check, all-or-nothing; zips are per-request temp files outside storage sent with `FileResponse` (Content-Length, deleted after send); `/play_video` validates `<day>/record_HHMMSS.mp4`, Range works (206). New: BUG-13 (stale known-face `.npy` after delete), BUG-14 (deleting the day being recorded). Website call sites unchanged (checked, not exercised: no Supabase) · `tests/test_storage.py` 180 passed in 1.6 s; curl traversal on `/videos/delete`, `/play_video`, `/get_images`, `/known_faces/images` → 400/404, sentinel dir outside storage intact
- 2026-12-23 · P0-6 · `GET /metrics` (prometheus-client; `app/core/metrics.py`, `app/api/metrics_routes.py`, optional `METRICS_TOKEN` bearer, empty = open until P0-4) instrumenting ws ingest, worker stages (decode/detect/track/face/draw/record/encode_mjpeg), MJPEG viewers/bytes, event queue, notifications; `tools/bench/` (offline server launcher with stubbed Supabase/notifications, `sim_cameras.py` with burned-in timestamp, `sim_viewers.py`, `run_bench.py`, README); baseline S1-S4 in BENCHMARKS.md. New: PERF-8, OPS-7 · baseline: 1 viewer = 102% CPU (one full core) vs 4% with none, 5 viewers still 101%, MJPEG 1303 raw fps vs 14.1 unique (PERF-1); S3 11.6 fps, YOLO p50 72 ms, face p50 118 ms; S4 3.4 fps/cam, 73% frames dropped, latency p95 2.4 s
- 2026-12-23 · P0-4 · `app/core/auth.py` (Supabase JWT: HS256 via `SUPABASE_JWT_SECRET` and RS256/ES256 via cached JWKS, picked by header `alg`/`kid` from an allow-list, `none`/HS-with-public-key refused; `current_user`, `camera_owner`, `camera_guard`; owner/admin lookups cached 30 s) + `app/core/tokens.py` (stateless HMAC stream token 60 s / playback token 15 min bound to camera+user, separate `STREAM_TOKEN_SECRET`; device token = 32 random bytes, DB keeps SHA-256); every REST route needs a JWT and camera ownership (401/403), public: `/healthz` + docs (`ENABLE_DOCS`); `POST /cameras/{id}/stream-token|playback-token|device-token`; `/auth_video`, `active_tokens`, `utils/helper.py` removed, `/close_stream` = stop own viewer; `/ws_camera` checks the device token (header or `?token=`) before `accept()` → close 4401 (HTTP 403 on the wire), no recorder; backend uses `SUPABASE_SERVICE_ROLE_KEY`; CORS from settings (default `http://localhost:8080`). Website: `src/lib/api.ts` (`apiFetch`/`apiPost`, one base-URL rule, bearer from session), all server calls migrated, live view/editor/playback use short-lived tokens, `cameras.password` flow removed, "Tạo token thiết bị" in the camera dialog. Migrations `20261223090000_p0_4_camera_device_token.sql`, `20261223090100_p0_4_drop_camera_password.sql` (NOT applied) + hand-edited `types.ts`. Clients: `camera_common.py`, `--server/--camera-id/--token` (env `CAMERA_SERVER`/`CAMERA_ID`/`CAMERA_DEVICE_TOKEN`), bearer header, stop on 401/403. `tools/bench`: UUID bench camera ids, offline server stubs owner/device token and trusts a bench HS256 secret, `sim_cameras` sends the device token, `sim_viewers` mints a JWT (or `--access-token`) → stream token per viewer; README documents test camera + token creation. User steps: apply migrations, set `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET` (if HS256), `STREAM_TOKEN_SECRET`, `CORS_ORIGINS`. New: SEC-9, BUG-15, OPS-8 (Supabase project in config.toml is NXDOMAIN, JWKS vs HS256 not verifiable). Not verified: real login end-to-end · 278 tests (83 new in `tests/test_auth.py`) in ~6 s; real uvicorn WS: valid token accepted, wrong token → HTTP 403, 0 recorders; offline `run_bench.py --scenario S2` (8 s) runs end to end through the new auth
- 2026-12-23 · P1-3 · DeepSORT → `supervision.ByteTrack` (0.27.0.post2) behind `app/ai/trackers/bytetrack_tracker.py` (`update(dets) -> list[Track]`, `reset()`, one per camera, independent of the detector; `lost_track_buffer` counted in updates ≈ 2 s); shared `Track` dataclass (`app/ai/trackers/track.py`) used by IntrusionManager, face loop and `FrameDrawer.draw_track`; tracker stepped only on detection frames (also with 0 detections), skipped frames redraw the last tracks, intrusion + face attempts only on detection frames; `FRAME_SKIP` setting (default 2, was hardcoded 5); YOLO filters class `person` (from model metadata `{0: 'person'}`) and conf 0.15 inside the YOLO call; deleted `deepsort_tracker.py`, dropped `deep-sort-realtime` + `setuptools` pins; `tests/test_bytetrack.py`. New: BUG-16 · S3 A/B back to back under concurrent agent load: 11.4 → 14.2 fps (P0-6 baseline 11.6), frames dropped 22% → 5%, track p95 117 → 2.0 ms, RSS 882 → 576 MB, latency p95 382 → 260 ms; YOLO p50 73 → 89 ms and CPU 811 → 983% (YOLO now every 2nd frame instead of 5th)
- 2026-12-23 · P0-5 · Edge Function `Website/pi-cam-dash/supabase/functions/admin-users/` (Deno; `index.ts` wiring + `handler.ts` pure request handling + `validate.ts` input validation): verifies the caller's JWT (`auth.getUser`), then `has_role(uid,'admin')` → 401/403 otherwise; actions `list`/`create`/`update` (email, password, metadata, role) with the injected service-role client; CORS + OPTIONS preflight answered before auth; `verify_jwt=false` in `config.toml` (preflight has no JWT, auth is done in the function); admin cannot demote themselves; failed role assignment on create rolls back the new account. `Admin.tsx` now uses `src/lib/adminUsers.ts` (`supabase.functions.invoke`), `grep auth.admin src` is empty. 8 unit tests (`handler.test.ts`, pass under Node 22 `--experimental-strip-types` and `deno test`; `deno check index.ts` OK). NOT deployed (user steps in CLAUDE.md). Key role check done: result reported to the repo owner out of band, deliberately NOT recorded in this public repo (see `docs/SECURITY_CHECKLIST.md` Supabase key item to re-run it) · lint 0 errors/84 warnings, build OK
- 2026-12-23 · P1-1 · `app/services/frame_hub.py` (`FrameHub`: latest `(seq, part, ts)`, per-viewer `asyncio.Event` woken via `loop.call_soon_threadsafe`, closed-loop waiters dropped, stale frame dropped on first viewer, `close()` on recorder stop); worker `_publish(frame)` encodes once per frame only while viewers > 0 (`MJPEG_QUALITY`=80) — `generate_frames` removed; `/video_stream` is an async generator over the hub (`?max_fps=` per viewer, `MJPEG_MAX_VIEWERS`=10 → 503, parts carry `Content-Length`, token check kept as `_acquire/_release_stream_token`); `mjpeg_viewers` gauge reads `hub.viewer_count`; `tests/test_frame_hub.py` (seq order across threads, slow viewer memory bounded, no encode without viewers, route cleanup); bench: Content-Length parser, viewer deadline without bytes, cams +20 s, encode count + `/openapi.json` probe. · A/B vs origin/main (concurrent agents on the machine): S1 CPU 97→5 %, S2 102→6 %; encodes 57943/800 → 810/810 frames (S1), 52292/824 → 809/809 (S2); viewer 1020 raw/14 unique fps → 14.1/14.1, 380→3.2 Mbit/s; S2 latency p50/p95 66/106→38/69 ms; `/openapi.json` while streaming p50/max 12/37→2/8 ms
- 2026-12-23 · P4-2 · `docker compose up` now runs `api` + `prometheus` (v3.5.0, :9090, `infra/prometheus/prometheus.yml` scrapes `api`, worker/mediamtx/event-consumer jobs commented for P2-1/2-2/2-3, `alerts.yml`: camera stalled 60 s, FPS < 5, notifications failing, DLQ > 0, target down) + `grafana` (12.1.0, :3000, admin password from `GRAFANA_ADMIN_PASSWORD`, default `admin` for local dev; datasource + dashboard `infra/grafana/dashboards/camera-ai.json` provisioned: FPS, drops by stage, latency p50/p95 per stage, queues, viewers/bandwidth, notifications, CPU/RAM; batch size / Redis pending / DLQ / events / face-queue panels are placeholders until P1-4, P1-5, P2-3); `app/core/logging.py` JSON formatter (stdlib, `LOG_FORMAT=json|text`, json in compose, text default) with `request_id`/`camera_id`/`event_id` contextvars; `X-Request-ID` middleware; `/readyz` (Supabase query with 3 s timeout cached 5 s + YOLO weights file; 503 when not ready; Redis check comes with P2-x); compose `healthcheck` on `/healthz`; `tests/test_observability.py`
