# Code Review — Camera-AI (baseline 2026-10-26, commit 3505bde)

Review tĩnh toàn bộ repo. Mỗi vấn đề có ID để `docs/PLAN.md` tham chiếu. Khi một task sửa xong, đổi cột **Trạng thái** thành `FIXED (<task-id>)`.

Mức độ: 🔴 nghiêm trọng · 🟠 cao · 🟡 trung bình · ⚪ thấp

## Bảo mật (SEC)

| ID | Mức | Vấn đề | Vị trí | Trạng thái |
|---|---|---|---|---|
| SEC-1 | 🔴 | `.env` chứa Gmail app password và Telegram bot token, đã commit vào git (nằm trong history). | `CameraServer/.env` | FIXED (P0-1) |
| SEC-2 | 🔴 | Path traversal: `camera_id`, `day`, `image_name`, `album_name`, `file.filename` không được kiểm tra. `/videos/delete` có thể `rmtree` thư mục bất kỳ, `/known_faces/delete` xoá file bất kỳ, `/known_faces/upload` ghi file ra chỗ bất kỳ, `/get_images/...` zip thư mục bất kỳ. `Helper.datetime_safe` chỉ xoá chuỗi `..`, không đủ. | `api/video_routes.py:46,63,78` · `api/image_routes.py:50,78,122,152,164,201` · `utils/helper.py:12` | FIXED (P0-3) |
| SEC-3 | 🔴 | Không có auth trên các REST endpoint và trên `/ws_camera`: ai cũng đẩy được frame giả, bật/tắt AI, xoá video, upload khuôn mặt. Tạo recorder cho id tuỳ ý thì server sẽ load model, dễ bị DoS. | toàn bộ `api/*` · `api/ws_routes.py:16` | FIXED (P0-4) |
| SEC-4 | 🟠 | Token stream không gắn với `camera_id`, không hết hạn, và được ghi vào dict mà không có lock. | `api/stream_routes.py:18` · `api/auth_routes.py:35` | FIXED (P0-4) |
| SEC-5 | 🟠 | Luồng "camera password": browser tự sinh mật khẩu, ghi SHA-256 không salt vào DB rồi gửi bản gốc lên server. Cách này không chứng minh được quyền sở hữu, và bị race khi 2 người xem cùng lúc. | `Website/.../CameraView.tsx:122-145` · `utils/helper.py:6` | FIXED (P0-4) |
| SEC-6 | 🟠 | Server dùng publishable (anon) key trong khi RLS chặn đọc theo `auth.uid()`. Hoặc RLS đã bị tắt ngoài migration, hoặc các truy vấn `.single()` sẽ lỗi. Backend cần key service-role riêng, không mang tiền tố `VITE_`. | `core/config.py:7` · `database/repositories/*` | FIXED (P0-4) |
| SEC-7 | 🟠 | `Admin.tsx` gọi `supabase.auth.admin.*` từ browser, việc này cần service_role key. Nghĩa là hoặc trang Admin hỏng, hoặc key đã bị lộ. | `Website/.../Admin.tsx:176,344,386,429` | FIXED (P0-5) |
| SEC-8 | 🟡 | CORS `*`; WS/HTTP không có TLS; client camera không xác thực. (P0-4: CORS từ settings, client gửi device token; TLS qua reverse proxy để dành cho P2, xem CLAUDE.md) | `main.py:15` · `Clients/*` | FIXED (P0-4) |
| SEC-9 | 🟡 | Token trong query string bị ghi vào access log của uvicorn/reverse proxy: `?token=` của `/video_stream`, `/play_video` (ngắn hạn, gắn camera) và nhất là fallback `?token=` của `/ws_camera` (device token dài hạn). Nên tắt access log cho query hoặc lọc `token=`, và bỏ fallback query của WS khi mọi client đã gửi header. Phát hiện khi làm P0-4. | `api/ws_routes.py` (`_device_token`) · `api/stream_routes.py` · `api/video_routes.py` | OPEN |
| SEC-10 | ⚪ | Với `LOG_LEVEL=DEBUG`, logger `urllib3.connectionpool` ghi dòng `POST /bot<token>/sendPhoto` cho mỗi request Telegram, tức bot token nằm trong log. P1-7 chỉ redact token trong thông báo lỗi của sender. Nên đặt `urllib3` ở mức WARNING trong `setup_logging` (hoặc filter thay token bằng `***`). Phát hiện khi làm P1-7. | `app/core/logging.py` · `app/utils/notification.py` (`TelegramSender`) | OPEN |

## Bug logic / flow (BUG)

| ID | Mức | Vấn đề | Vị trí | Trạng thái |
|---|---|---|---|---|
| BUG-1 | 🟠 | Video ghi với fps cố định 15, trong khi tốc độ xử lý thật dao động, nên video phát nhanh hoặc chậm sai thực tế và mỗi đoạn không đúng 60s. Timeline của VideoPlayback dựa trên giờ hệ thống nên bị lệch với video. | `services/streamming_service.py:85-87,401-403` | OPEN |
| BUG-2 | 🟠 | Camera ngắt kết nối thì writer không được release (`finally` của WS không làm gì, `stop_all()` không bao giờ được gọi khi shutdown). Kết quả: mp4 cuối thiếu moov atom nên không phát được, `meta.end = null` nên UI ẩn đoạn đó, và thread của recorder chạy mãi. | `api/ws_routes.py:50` · `services/camera_service.py:30` | FIXED (P1-2) |
| BUG-3 | 🟠 | DeepSORT nhận detection cũ trên 4/5 frame nên box bị dính ở vị trí cũ. Khi không có detection, wrapper không gọi `update_tracks`, nên track không già đi theo `max_age`. | `services/streamming_service.py:153-157` · `ai/trackers/deepsort_tracker.py:30` | FIXED (P1-3) |
| BUG-4 | 🟠 | Profile gọi `POST /update_noti_accounts` nhưng endpoint này không tồn tại. Tài khoản thông báo chỉ được load một lần khi tạo recorder. | `Website/.../Profile.tsx:384` · `services/streamming_service.py:31` | FIXED (P1-7) |
| BUG-5 | 🟡 | Ảnh sự kiện đặt tên theo `HHMMSS`, nên 2 sự kiện trong cùng 1 giây ghi đè nhau. | `services/file_service.py:54-60` | FIXED (P1-7) |
| BUG-6 | 🟡 | `event_queue.put(e)` là lệnh chặn, nên worker sự kiện chậm sẽ treo pipeline chính. | `services/streamming_service.py:195` | FIXED (P1-7) |
| BUG-7 | 🟡 | Lỗi khi gửi thông báo bị nuốt bằng `except: pass`, không log, không retry. Chống spam theo `track_id`, nên DeepSORT đổi ID là spam lại. | `services/notification_service.py:56-75` | FIXED (P1-7) |
| BUG-8 | 🟡 | Video ghi kèm box và FPS đã vẽ lên frame, không phải frame gốc, nên mất giá trị làm bằng chứng. | `services/streamming_service.py:264` | OPEN |
| BUG-9 | ⚪ | Intrusion dùng tâm box (`bbox_to_center`), trong khi zone vẽ trên sàn thì nên dùng điểm chân. | `services/intrusion_service.py:27` | FIXED (P1-7) |
| BUG-10 | ⚪ | Cột `person_detection_enabled` / `face_recognition_enabled` không có trong migration. URL server xử lý không thống nhất giữa các trang (VideoPlayback cắt `/stream...`, các trang khác thì không). | `supabase/migrations` · `VideoPlayback.tsx:62` | OPEN |
| BUG-11 | ⚪ | `zip_folder` cache file zip ngay trong thư mục dữ liệu và xoá bằng background task, nên 2 request đồng thời bị race. | `services/file_service.py:68-95` | FIXED (P0-3) |
| BUG-12 | ⚪ | `get_state_of_camera` trả về `""` khi không có dữ liệu, `.single()` sẽ ném lỗi nếu camera không tồn tại, và `stop()` không join thread. | `database/repositories/camera_repository.py:43` | FIXED (P1-2) |
| BUG-13 | 🟡 | Xoá một ảnh known face không xoá file `.npy` tương ứng: `FaceEmbeddingService.embedding` chỉ ghi lại embedding cho ảnh còn lại và chỉ dọn thư mục khi không còn ảnh nào, nên khuôn mặt đã xoá vẫn được nhận diện (cả sau khi restart). Phát hiện khi làm P0-3. | `services/face_embedding_service.py:16-71` · `api/image_routes.py` (`/known_faces/delete`) | OPEN |
| BUG-14 | ⚪ | `/videos/delete` cho xoá cả thư mục của ngày hôm nay trong khi recorder đang ghi vào đó: `VideoWriter` ghi vào file đã xoá và `_update_meta_end` lỗi khi mở `meta.json`. Nên từ chối (409) với ngày đang ghi hoặc dừng segment trước. Phát hiện khi làm P0-3. | `api/video_routes.py` (`/videos/delete`) · `services/streamming_service.py:394-440` | OPEN |
| BUG-15 | 🟡 | `CameraView` tự ghi `cameras.is_online = true/false` từ browser khi mở/rời trang xem live, nên "trực tuyến" phản ánh người xem chứ không phải camera đang gửi frame; tab thứ hai rời trang thì camera bị đánh dấu offline dù tab kia vẫn xem. Server mới biết camera có kết nối WS hay không (nên do server cập nhật, service-role). Phát hiện khi làm P0-4. | `Website/.../CameraView.tsx` (`fetchCamera`, cleanup, `handleBack`) | FIXED (P1-2) |
| BUG-16 | ⚪ | ByteTrack đánh lại ID từ 1 sau `tracker.reset()` (khi tắt rồi bật person detection). Khoá chống spam thông báo `camera:track_id` trong `NotificationService` và `IntrusionManager.tracking_state` (trong 1 s) không được xoá theo, nên người mới mang ID cũ có thể bị nuốt cảnh báo trong thời gian cooldown. | `services/streamming_service.py` (`_worker_loop`, nhánh `not pd_enabled`) · `services/notification_service.py` | FIXED (P1-7) |
| BUG-17 | ⚪ | Từ P1-2 `cameras.is_online` do server ghi (watchdog, theo trạng thái ACTIVE của recorder) và chỉ được đặt lại `false` khi server tắt sạch (lifespan `stop_all`) hoặc camera ngắt. Server bị kill/crash thì các camera đang online giữ `is_online = true` cho tới khi camera kết nối rồi ngắt lại. Có thể reset lúc khởi động (cần biết camera nào thuộc server này khi có nhiều server) hoặc thêm `last_seen_at` và coi quá hạn là offline. Phát hiện khi làm P1-2. | `services/camera_service.py` (`_sync_online`) | OPEN |
| BUG-18 | ⚪ | Bảng `events` và thư mục `saved_images` không liên kết hai chiều: xoá ảnh ở trang Images (`/images/delete`) để lại `events.snapshot_path` trỏ tới file không còn, và danh sách "Sự kiện gần đây" chưa xem được ảnh (`snapshot_path` là đường dẫn tương đối trên server; cần endpoint ảnh theo event có auth, hoặc dùng URL ảnh ký ngắn hạn như playback token). Phát hiện khi làm P1-7. | `api/image_routes.py` · `Website/.../components/RecentEvents.tsx` | OPEN |

## Hiệu năng / queue / truyền video (PERF)

| ID | Mức | Vấn đề | Vị trí | Trạng thái |
|---|---|---|---|---|
| PERF-1 | 🔴 | `generate_frames` chạy vòng lặp bận: encode lại cùng một frame liên tục, không chờ frame mới, không giới hạn tốc độ, và mỗi viewer encode riêng. Đây là generator đồng bộ chạy trong hàm async, nên `imencode` và `time.sleep` **chặn event loop**. | `services/streamming_service.py:457-468` · `api/stream_routes.py:38` | FIXED (P1-1) |
| PERF-2 | 🟠 | WS handler `imdecode` trên event loop và decode cả những frame mà queue sẽ bỏ. `get_or_create` (truy vấn Supabase và load 4 model) chạy trong hàm async, nên server đứng vài giây. | `api/ws_routes.py:16,28-31` · `api/zones_routes.py:18` | FIXED (P1-2) |
| PERF-3 | 🟠 | Mỗi lần cập nhật embedding, code tạo mới `FaceRecognizer`, tức load lại RetinaFace và ArcFace ngay trong vòng xử lý (lúc khởi động đã 2 lần). | `services/streamming_service.py:58,178-183` · `ai/recognizers/uniface_recognizer.py:12` | FIXED (P1-4) |
| PERF-4 | 🟠 | Face recognition chạy đồng bộ trong pipeline (khoảng 50–100ms mỗi crop trên CPU). Phép so khớp là vòng for O(N·M) bằng Python. | `services/streamming_service.py:225` · `ai/recognizers/uniface_recognizer.py:55` | FIXED (P1-4) |
| PERF-5 | 🟠 | Mỗi camera tự load một bộ model riêng (YOLO, DeepSORT, RetinaFace, ArcFace), nên RAM tăng tuyến tính và không batch được giữa các camera. | `services/streamming_service.py:40-43` | OPEN |
| PERF-6 | 🟡 | `frame_skip` tiết kiệm được YOLO nhưng embedder của DeepSORT vẫn chạy mỗi frame. | `ai/trackers/deepsort_tracker.py:13` | FIXED (P1-3) |
| PERF-7 | 🟡 | Truyền video bằng JPEG từng frame qua WS (khoảng 1–1.5 MB/s mỗi camera ở 640x360), không có timestamp hay seq, client sleep cố định `1/30`. MJPEG cho viewer có độ trễ cao và không scale. | `Clients/*.py` · `api/stream_routes.py` | OPEN |
| PERF-8 | 🟡 | Khi `person_detection_enabled` tắt, worker `time.sleep(1/fixed_fps)` sau mỗi frame rồi **vứt toàn bộ frame đang chờ** trong `in_queue`. Với camera 15 fps, pipeline chỉ ra ~14.1 fps và ~5% frame bị bỏ im lặng (đo ở P0-6, S0-S2; metric `camera_frames_dropped_total{stage="worker_drain"}`). Frame đã decode rồi mới bị vứt. | `services/streamming_service.py` `_worker_loop` (nhánh `not pd_enabled`) | OPEN (giảm ở P1-2: ngủ phần còn lại của `1/fixed_fps` thay vì ngủ cả chu kỳ → S1 14.6 fps, 3% frame bỏ; vẫn còn bỏ frame khi lệch nhịp) |
| PERF-9 | 🟠 | `/known_faces/upload` là `async def` nhưng gọi `FaceEmbeddingService.embedding` (RetinaFace + ArcFace trên mọi ảnh của album, lần đầu còn load model) và `update_known_faces` ngay trên event loop, nên trong lúc đó mọi WS ingest và MJPEG viewer đứng hình. Phát hiện khi làm P1-4; sửa luôn (bọc `run_in_threadpool`) vì là tiêu chí hoàn thành của P1-4 (upload không làm khựng stream). | `api/image_routes.py` (`upload_known_faces`) | FIXED (P1-4) |

## Vận hành / repo (OPS)

| ID | Mức | Vấn đề | Trạng thái |
|---|---|---|---|
| OPS-1 | 🟠 | Git pack nặng 1.7GB do commit mp4, npy, `.pth`, `.vs/`, `__pycache__`. Không có `.gitignore` ở root. | FIXED (P0-1) |
| OPS-2 | 🟠 | Không có `requirements.txt`, Dockerfile, hay cấu hình typed. Đường dẫn model là kiểu Windows và tính theo cwd. | FIXED (P0-2) |
| OPS-3 | 🟡 | Logging chỉ dùng `print` và `verbose`. Không có metrics hay healthcheck. | FIXED (P4-2) (logging P0-2 + JSON/request_id P4-2, metrics P0-6, /readyz + healthcheck + Grafana P4-2; worker/Redis probes come with P2-x) |
| OPS-4 | 🟡 | `unit_test/` là script chạy tay. Không có pytest, CI, hay load test. (pytest + CI done; load test thuộc P4-3; `ruff format` và rule set rộng hơn còn hoãn) | FIXED (P4-1) |
| OPS-5 | ⚪ | Code chết: `mobilenet_detector`, `twilio`/SMS chưa nối vào đâu, `Website/package-lock.json` thừa. | FIXED (P0-2) |
| OPS-6 | 🟠 | Ghi video dùng FourCC `avc1`, nhưng wheel `opencv-python` trên Linux không có encoder H.264: trong Docker `cv2.VideoWriter` không mở được (log `Could not open codec h264_v4l2m2m`), `write()` im lặng bỏ frame, nên **không có recording** khi chạy bằng `docker compose` (Windows dùng OpenH264 nên vẫn chạy). `mp4v` thì mở được. Phát hiện khi làm P0-2. Vị trí: `services/streamming_service.py` `_init_writer`. | OPEN |
| OPS-7 | ⚪ | `NotificationService._worker_loop` bọc gửi mail/Telegram bằng `except: pass` (P0-6 chỉ đếm vào `notifications_total{status="error"}`, vẫn không log lý do), và `_last_sent` (cooldown theo `camera:track_id`) không bao giờ được dọn nên tăng vô hạn theo số track. | `services/notification_service.py` | FIXED (P1-7) |
| OPS-8 | 🟡 | `Website/pi-cam-dash/supabase/config.toml` trỏ tới project `eegxeeyltxbtxhbhbpps`, nhưng `eegxeeyltxbtxhbhbpps.supabase.co` không phân giải DNS (NXDOMAIN, kiểm tra 2026-12-23): project đã bị xoá/đổi, hoặc config.toml cũ. Vì vậy P0-4 không xác minh được project đang dùng JWKS (RS256/ES256) hay HS256, server hỗ trợ cả hai. Cần cập nhật `config.toml`/`.env` của website theo project thật. Phát hiện khi làm P0-4. | OPEN |
| OPS-9 | 🟡 | uniface 1.5.3 in ký tự `✓` ra console khi load model. Trên Windows, nếu stdout/stderr bị chuyển hướng (pipe, file log, service) với code page cp1252, `UnicodeEncodeError` bị uniface bọc thành `RuntimeError: Failed to initialize model session` → face models không load được. Cách tránh: chạy với `PYTHONUTF8=1` (hoặc `PYTHONIOENCODING=utf-8`); nên đặt sẵn trong Dockerfile/script chạy dịch vụ. Phát hiện khi làm P1-4. | OPEN |
