# Architecture

How Camera-AI is put together in its default `PIPELINE_MODE=media_server` form, and where the older
`legacy_ws` mode differs. Numbers come from [`BENCHMARKS.md`](BENCHMARKS.md); the reasons for each choice are
in the ADRs ([`adr/`](adr/README.md)). Operational detail per module is in `CLAUDE.md`.

## 1. Components

```mermaid
flowchart TB
    subgraph Edge["Camera side"]
        CAM["camera_rtsp.py<br/>webcam, file or Raspberry Pi"]
    end
    subgraph Stack["docker compose"]
        MTX["mediamtx<br/>RTSP :8554, WebRTC :8889, LL-HLS :8888, playback :9996"]
        API["api<br/>FastAPI :8000"]
        WRK["worker<br/>python -m app.worker"]
        CON["event-consumer<br/>python -m app.event_consumer"]
        RED[("redis<br/>streams + pub/sub")]
        PROM["prometheus :9090"]
        GRAF["grafana :3000"]
        VOL[["storage volume<br/>snapshots, known faces, embeddings, recordings"]]
    end
    subgraph Cloud["External"]
        SB[("Supabase<br/>Postgres + RLS, Auth, Edge Function")]
        NOTIF["Gmail, Telegram"]
        CLAUDE["Claude API, optional"]
    end
    WEB["Browser<br/>React dashboard"]

    CAM -->|"H.264, RTSP/TCP"| MTX
    MTX -->|"auth hook"| API
    MTX -->|"RTSP read"| WRK
    MTX --- VOL
    WRK --> RED
    API <--> RED
    RED --> CON
    WRK --- VOL
    CON --- VOL
    CON --> SB
    CON --> NOTIF
    CON -.-> CLAUDE
    API --> SB
    WEB --> API
    WEB --> MTX
    WEB --> SB
    PROM -.->|"scrape"| API
    PROM -.-> WRK
    PROM -.-> CON
    PROM -.-> MTX
    GRAF --> PROM
```

| Component | Process / entry point | Responsibility |
|---|---|---|
| Camera client | `Clients/camera_rtsp.py` | Encodes (or passes through) H.264 and publishes to `rtsp://camera:<device token>@host:8554/cam/<camera uuid>` over TCP; reconnects with backoff; a refused token stops it |
| MediaMTX | `bluenviron/mediamtx:1.23.0`, `infra/mediamtx/mediamtx.yml` | Accepts only `cam/<uuid>` paths, records 60 s fMP4 segments, serves WebRTC (WHEP/WHIP), LL-HLS, RTSP and the playback API. Every publish/read/playback is decided by the API's auth hook |
| API | `uvicorn app.main:app` | REST + websockets: auth, camera/zone/feature management, tokens, status, recordings list, playback URLs, overlay relay `/ws/detections/{id}`, event search, `/metrics`, `/healthz`, `/readyz`. In `media_server` mode it runs no AI and holds no recorder |
| AI worker | `python -m app.worker` | Discovers cameras that are online in MediaMTX, reads each over RTSP, runs detect → track → zones → intrusion → faces, publishes every processed frame to `detections:<camera>` and every intrusion event to `events` |
| Event consumer | `python -m app.event_consumer` | Consumer group `notifier` on `events`: stores the row, sends alerts, logs each send, ACKs; retries, then dead-letters. Can be scaled with `--scale event-consumer=N` |
| Redis | `redis:8.10.2-alpine`, AOF on | Streams `detections:<camera>`, `events`, `events:dlq`; pub/sub `control` (API → worker) |
| Supabase | hosted | Control plane: users, cameras (+ device token hash), zones, notification accounts, events, notification log, recordings index, AI usage. RLS by `auth.uid()` for the website; the server uses the service-role key |
| Website | `Website/pi-cam-dash` | Live view (WebRTC → LL-HLS → MJPEG), canvas overlay, timeline playback, zone editor, known faces, event search, admin |
| Observability | `infra/prometheus`, `infra/grafana` | Scrapes `api`, `worker`, `event-consumer`, `mediamtx`; alerts for stalled cameras, low FPS, failing notifications, non-empty DLQ; JSON logs with `request_id` / `camera_id` / `event_id` |

Shared `storage/` volume (api, worker, event-consumer, mediamtx recordings): intrusion snapshots are written by
the worker and read by the consumer; known-face embeddings are written by the API and read by the worker
([ADR 0002](adr/0002-shared-volume-for-snapshots.md)).

In `legacy_ws` mode the same API process also ingests JPEG frames over `/ws_camera/{id}`, runs the whole AI
pipeline per camera, records with PyAV and serves MJPEG; no MediaMTX, Redis, worker or consumer is needed.
The AI pipeline code (`app/pipeline/camera_pipeline.py`) is shared by both modes.

## 2. Sequence diagrams

### (a) Camera → AI → overlay in the browser

```mermaid
sequenceDiagram
    autonumber
    participant Cam as Camera client
    participant M as MediaMTX
    participant A as API
    participant W as AI worker
    participant R as Redis
    participant B as Browser

    Cam->>M: RTSP ANNOUNCE/RECORD cam/id (device token as password)
    M->>A: POST /internal/mediamtx/auth (publish)
    A-->>M: 200 if the token hash matches the camera
    loop every WORKER_DISCOVERY_INTERVAL_SECONDS (2 s)
        W->>M: GET /v3/paths/list (internal credential)
        M-->>W: cameras that are ready
    end
    W->>M: RTSP read cam/id (internal credential)
    Note over W: newest frame only (older ones replaced), detect (OpenVINO), ByteTrack, zones, faces
    W->>R: XADD detections:id {ts, tracks: bbox_norm, label, identity, zones}
    B->>A: POST /cameras/id/stream-token (user JWT)
    A-->>B: token (60 s) + WHEP, HLS and overlay URLs
    B->>M: WHEP offer (Bearer stream token)
    M->>A: POST /internal/mediamtx/auth (read)
    A-->>M: 200
    M-->>B: WebRTC video (untouched H.264)
    B->>A: WS /ws/detections/id?token=
    loop each new entry
        A->>R: XREAD BLOCK (latest only)
        R-->>A: entry
        A-->>B: detections message (+ age_ms)
        Note over B: canvas draws zones and boxes over the video
    end
```

Video and AI results travel separately: stopping the worker leaves the video running and only the boxes
disappear ([ADR 0009](adr/0009-client-side-overlay.md)). Every queue on this path keeps only the newest item
([ADR 0010](adr/0010-latest-frame-backpressure.md)).

### (b) Intrusion → event → notification (with retry and dead letters)

```mermaid
sequenceDiagram
    autonumber
    participant W as AI worker
    participant V as storage volume
    participant R as Redis
    participant C as Event consumer
    participant S as Supabase
    participant P as Gmail / Telegram

    Note over W: person inside a zone for INTRUSION_HOLD_SECONDS (2 s)
    W->>W: EventDeduper: skip if camera+zone+identity fired within 30 s
    W->>V: save raw-frame snapshot saved_images/cam/day/HHMMSS_mmm_id8.jpg
    W->>R: XADD events {event_id, camera_id, user_id, snapshot_path, payload}
    R-->>C: XREADGROUP notifier (delivery 1)
    C->>S: upsert events row (ON CONFLICT id DO NOTHING)
    C->>S: select notification_log where status = sent (already delivered recipients)
    loop each channel and recipient not yet sent
        C->>P: send alert + snapshot (up to 3 attempts, backoff)
        C->>S: upsert notification_log (event_id, channel, recipient) = sent
        C->>R: XCLAIM JUSTID (reset idle time, keep entry mine)
    end
    alt every channel done
        C->>R: XACK
    else a channel failed or a transient DB error
        Note over C,R: entry stays pending, no ACK
        R-->>C: XAUTOCLAIM after 30 s idle (delivery 2 .. 5), only unsent recipients are retried
        C->>R: delivery 5 still failing: XADD events:dlq + XACK in one MULTI
    end
    Note over R: dlq_size gauge and DeadLetterQueueNotEmpty alert, fix the cause, then python -m app.event_consumer --replay-dlq
```

Semantics ([ADR 0005](adr/0005-event-consumer-delivery-semantics.md), [ADR 0008](adr/0008-redis-streams-for-messaging.md)):
at-least-once delivery with an idempotency key per recipient (`UNIQUE (event_id, channel, recipient)`); a
consumer that dies mid-way has its entries taken over after 30 s; an undecodable entry goes to the DLQ at
once. The only window that can repeat a message is a crash between the provider accepting it and the log
write. Measured: 2 × 300 events with 4 hard kills each gave 600/600 sends, 0 lost, 0 duplicate. After the alert,
an optional describer (per-camera opt-in, Claude) adds `events.ai_description`; it never delays an alert.
In `legacy_ws` mode the API process does the same steps in-process (`LocalEventSink`) without Redis.

### (c) Authentication: user JWT, device token, stream token

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant SB as Supabase Auth
    participant A as API
    participant M as MediaMTX
    participant Cam as Camera

    B->>SB: sign in
    SB-->>B: access token (JWT)
    B->>A: POST /cameras/id/device-token (Bearer JWT)
    A->>A: owner or admin of the camera? (cameras.user_id, user_roles)
    A-->>B: random 32-byte token, shown once, only its SHA-256 is stored
    Note over B,Cam: owner copies the token to the camera
    Cam->>M: publish cam/id with the device token
    M->>A: POST /internal/mediamtx/auth (hook secret as Basic password)
    A->>A: SHA-256(token) == cameras.device_token_hash for that camera
    A-->>M: 200
    B->>A: POST /cameras/id/stream-token (Bearer JWT)
    A-->>B: HMAC token: scope stream, camera id, user, jti, 60 s
    B->>M: WHEP / HLS read with the stream token
    M->>A: POST /internal/mediamtx/auth (read)
    A->>A: signature, expiry, scope and camera id must match the path
    A-->>M: 200 (wrong camera 403, bad or expired 401)
```

Three identities, each with its own secret and lifetime ([ADR 0011](adr/0011-three-token-auth-model.md)):
Supabase JWTs (HS256 or JWKS-verified RS256/ES256) for people; a per-camera device token for publishing; HMAC
stream (60 s), playback (15 min) and snapshot (15 min) tokens for players that cannot hold a session and are
valid for one camera only. The worker and the playback proxy use a separate internal credential that can read
but never publish. The hook is the single decision point for MediaMTX.

### (d) Playback

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant A as API
    participant M as MediaMTX playback :9996
    participant S as Supabase

    B->>A: GET /cameras/id/recordings?from=&to= (Bearer JWT)
    A->>M: GET /list?path=cam/id (short-lived internal playback token)
    M-->>A: segments with start and duration
    A-->>B: ranges (merged across gaps up to 2 s), mode, chunk_max_seconds
    B->>S: select events for the day (RLS)
    S-->>B: events, drawn as red markers on the 24 h timeline
    Note over B: user clicks a marker or the timeline
    B->>A: GET /cameras/id/playback-url?start=&duration=
    A-->>B: MediaMTX /get URL with a 15 min playback token, cut at start, at most 600 s
    B->>M: GET /get?path=cam/id&start=&duration=&format=fmp4&token=
    M->>A: POST /internal/mediamtx/auth (playback)
    A-->>M: 200
    M-->>B: fMP4 stitched across segment boundaries
```

The website calls the same two endpoints in both modes; in `legacy_ws` the API answers from day folders and the
`recordings` table and returns a `/play_video` URL with an offset instead. MediaMTX's `/get` has no `Range`, so a
seek asks for a new URL and playback re-requests at the end of each chunk (BUG-25).

## 3. Data model

### Supabase (Postgres, RLS on every table)

```mermaid
erDiagram
    AUTH_USERS ||--o{ CAMERAS : owns
    AUTH_USERS ||--o{ USER_ROLES : has
    AUTH_USERS ||--o| PROFILES : has
    AUTH_USERS ||--o{ NOTIFICATION_ACCOUNTS : configures
    CAMERAS ||--o{ RESTRICTED_ZONES : defines
    CAMERAS ||--o{ EVENTS : raises
    CAMERAS ||--o{ RECORDINGS : indexes
    EVENTS ||--o{ NOTIFICATION_LOG : "one row per recipient"
    AUTH_USERS ||--o{ AI_USAGE : "daily cost"

    CAMERAS {
        uuid id PK
        uuid user_id FK
        text name
        text device_token_hash
        bool person_detection_enabled
        bool face_recognition_enabled
        bool ai_descriptions_enabled
        bool is_online
    }
    RESTRICTED_ZONES {
        uuid id PK
        uuid camera_id FK
        text name
        jsonb polygon_points "normalized 0 to 1"
    }
    NOTIFICATION_ACCOUNTS {
        uuid id PK
        uuid user_id FK
        text type "gmail, telegram, sms"
        text value
    }
    EVENTS {
        uuid id PK "event_id, idempotency key"
        uuid camera_id FK
        uuid user_id
        text type
        uuid_array zone_ids
        text identity_name "null means unknown"
        timestamptz started_at
        text snapshot_path
        jsonb notify_status
        jsonb ai_description
    }
    NOTIFICATION_LOG {
        bigint id PK
        uuid event_id FK
        text channel
        text recipient
        text status "sent, failed, skipped"
    }
    RECORDINGS {
        uuid id PK
        uuid camera_id FK
        timestamptz started_at
        timestamptz ended_at
        text path "legacy_ws segments only"
    }
```

Only the columns that matter are shown. `notification_log` has `UNIQUE (event_id, channel, recipient)`. Writers:
the website (cameras, zones, notification accounts, flags) under RLS; the server with the service-role key
(`events`, `notification_log`, `recordings`, `cameras.is_online`, `ai_usage`). `recordings` is the segment
index of the legacy recorder; in `media_server` mode MediaMTX is the source of truth for recordings. The
website's older `videos`, `images`, `conversations` and `messages` tables are not used by the server.

### Redis

| Key | Type | Producer → consumer | Content | Retention |
|---|---|---|---|---|
| `detections:<camera_id>` | stream | worker → API overlay relay | one entry per processed frame: `ts`, `w`, `h`, `seq`, `detect`, `fps`, `tracks` (JSON: id, `bbox_norm`, score, label, identity, identity_score, zones) | `MAXLEN ~ 500` |
| `events` | stream + group `notifier` | worker → event consumer(s) | `event_id`, `type`, `camera_id`, `user_id`, `ts`, `snapshot_path`, `payload` (JSON) | `MAXLEN ~ 10000`; pending entries tracked per consumer |
| `events:dlq` | stream | consumer | the original fields + `dlq_reason`, `dlq_deliveries`, `dlq_error`, `dlq_notify_status` | `MAXLEN ~ 10000` |
| `control` | pub/sub | API → worker | `zones_updated` (rows carried), `embeddings_updated`, `features_changed` | none; the worker re-reads state from the DB after every (re)subscribe |

Every message carries `v` = 1 and readers ignore unknown fields (schema docstring in
`CameraServer/app/messaging/schemas.py`). Detections are disposable, events are not.

### Disk (`CameraServer/storage/`, git-ignored)

`media_recordings/cam/<id>/<day>/<HH-MM-SS-ffffff>_Z.mp4` (MediaMTX), `recordings/<id>/<day>/record_HHMMSS.mp4`
+ `meta.json` (legacy recorder), `saved_images/<id>/<day>/HHMMSS_mmm_<id8>.jpg` (snapshots),
`known_faces/` and `known_face_embeddings/` (face gallery photos and their ArcFace embeddings).

## 4. Inside the AI pipeline

`CameraPipeline` (`app/pipeline/`) is framework-free and identical in the worker and in the legacy recorder:
`FrameSource` (RTSP reader that keeps the newest frame, or the websocket queue) → shared `InferenceEngine`
(one OpenVINO model for all cameras, latest-only per camera, optional batching) → ByteTrack per camera
([ADR 0012](adr/0012-bytetrack-instead-of-deepsort.md)) → zone test (foot point, hold time) →
`IntrusionManager` → `EventDeduper` / `EventSink`; in parallel the `FaceWorker` thread pool recognises faces
asynchronously, with a per-track 2-of-3 vote, so the video pipeline never waits for it
([ADR 0001](adr/0001-face-gallery-no-faiss.md)). Detector runtime choice and measurements:
[ADR 0003](adr/0003-detector-runtime.md).

## 5. Failure behaviour

| Failure | What happens |
|---|---|
| Camera disconnects | MediaMTX path goes not-ready; the API marks the camera offline (polls `/v3/paths/list`, 3 failed polls); the worker stops its pipeline; the open recording segment is finalized by MediaMTX; the camera client retries with backoff |
| Worker crashes or is stopped | Live video and recordings continue; overlay stops after 1.5 s ("AI: không có dữ liệu"); on restart it rediscovers cameras (model load ~9 s) |
| Redis down | Worker and consumer back off (0.5-10 s) and retry; overlay sockets stay open and report `redis:false`; detections in the publisher buffer are dropped; events wait in the worker's sink until Redis returns |
| Event consumer down | Events accumulate in the stream (AOF-backed); delivered-but-unacked entries are taken over after 30 s; `EventsPendingTooLong` alert |
| Gmail or Telegram failing | Retried inside the delivery, then by redelivery; after 5 deliveries the entry goes to the DLQ while healthy channels were already sent exactly once |
| Supabase down | The auth hook answers 503 (nothing new can publish or be read), `/readyz` fails; running sessions continue; alerts are still sent from the consumer's cached accounts (cache kept when refresh fails) |
| Detector too slow for the load | Frames are replaced, never queued: lower FPS per camera, bounded latency and memory (S5: 21 detections/s shared by all cameras) |

## 6. Scaling notes

One worker process, one detector: about 21 detections/s in the container on the benchmark laptop, so 2 cameras
at 10 fps with YOLO on every frame, 4 with every 2nd frame (`WORKER_FRAME_SKIP`). The worker does not shard
cameras yet (PERF-12), so a second worker would process the same cameras twice; the planned fix is
`hash(camera_id) % N`. Everything else already separates: MediaMTX reads are independent, Redis collects
detections and events, consumers scale with the consumer group. More detail: `BENCHMARKS.md`, "Bước tiếp theo nếu cần scale".
