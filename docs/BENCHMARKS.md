# Benchmarks

Số liệu đo bằng `tools/bench` (xem `tools/bench/README.md`). S0 là kịch bản tham chiếu thêm (không viewer) để tách riêng chi phí MJPEG. Mọi số liệu phải ghi kèm máy đo (CPU/GPU/RAM), commit, kịch bản (số camera, số viewer, độ phân giải, bật hay tắt AI) và thời lượng đo.

## Môi trường đo

| Mục | Giá trị |
|---|---|
| Máy | Laptop AMD Ryzen 5 5500U (6 nhân / 12 luồng), RAM 16 GB (15.4 GiB khả dụng), không GPU rời, chạy bằng CPU |
| OS / Python | Windows 10 Home 10.0.19045 · Python 3.11.17 · torch 2.10.0 (CPU) · opencv-python 4.13.0.92 · ultralytics 8.3.200 |
| ONNX Runtime | 1.23.2, provider thực dùng: `CPUExecutionProvider` (YOLO `best.onnx`; RetinaFace/ArcFace của uniface cũng CPU) |
| Video nguồn | `Clients/storage/ronaldo_video_1.mp4` (1280x720, 25 fps, bắt đầu tại 50 s, đoạn lặp 20 s), resize 640x360, JPEG q80, gửi 15 fps/camera |
| Công cụ | `tools/bench/run_bench.py --duration 60 --warmup 10` (server offline: Supabase và gửi thông báo bị stub, 1 vùng cấm giữa khung hình, face DB rỗng nên mọi người đều "Unknown") |
| Cách đọc cột | **CPU %** = tổng trên mọi nhân của cây tiến trình server (100 = 1 nhân đầy, máy tối đa 1200), trung bình trong cửa sổ đo. **RAM** = RSS đỉnh. **Inference** = stage `detect` (YOLO ONNX, mỗi 5 frame). **Độ trễ** = từ lúc camera giả lập gắn timestamp đến lúc viewer nhận frame (p50 / p95). Simulator chạy cùng máy nên tranh CPU với server (vài % của 1 nhân mỗi camera). |

## Kết quả

Báo cáo cuối của kế hoạch (P4-3): cùng một máy, cùng video, cùng công cụ `tools/bench`, đo lại toàn bộ trên kiến trúc mới và đặt cạnh baseline P0-6. Số liệu thô (một JSON mỗi lượt chạy, gồm cả CPU từng container và tải nền) nằm trong `docs/bench-results/`; biểu đồ sinh lại bằng `python tools/bench/make_charts.py`. Các bảng chi tiết theo từng task (A/B của P1-x, P2-x, P3-1) vẫn ở mục "Nhật ký đo theo task" bên dưới.

**Ba cấu hình được so sánh** (cùng 640x360, 15 fps, 1 vùng cấm giữa khung hình, detection + face bật, gallery rỗng, offline: Supabase và gửi thông báo bị stub, không dùng `.env` thật):

| Tên | Là gì | Công cụ |
|---|---|---|
| **baseline** | `e0a2df9` + đo đạc P0-6: một process FastAPI làm mọi thứ, ingest JPEG qua WebSocket, MJPEG cho viewer, YOLO ONNX riêng mỗi camera, DeepSORT | số trong bảng "Nhật ký" (P0-6) |
| **legacy_ws nay** | cùng chế độ `PIPELINE_MODE=legacy_ws` nhưng có P1-x và P3-1 (FrameHub, ByteTrack, FaceWorker, InferenceEngine dùng chung, OpenVINO, `frame_skip` 2), chạy trực tiếp trên Windows | `run_bench.py` |
| **media_server** | MediaMTX + Redis + `api` + AI `worker` + `event-consumer` trong docker compose (`tools/bench/compose.bench.yml`), camera đẩy H.264/RTSP, viewer xem WebRTC, worker chạy YOLO **mỗi frame** (`WORKER_FRAME_SKIP=1`, mặc định) | `run_stack_bench.py` |

Máy đo như ở "Môi trường đo" (Ryzen 5 5500U, 6 nhân / 12 luồng, CPU only; Docker Desktop cấp 12 vCPU / 7.4 GiB). Mã đang đo là `origin/main` `c738920` (đã có P1-x, P2-x, P3-x) cộng công cụ P4-3. Các lượt đo từ 17:03 đến 18:52 ngày 2026-12-23; trước mỗi lượt máy yên (CPU hệ thống 2-7 %, đo 8 s trước khi chạy; mỗi JSON ghi `idle_system_cpu_before_pct` và `bg_other_cores_pct` = CPU hệ thống trừ stack và các process của bench, tức Docker Desktop + chương trình khác, khoảng 70-165 % của một nhân và tăng theo tải). Lặp lại hai điểm để biết độ nhiễu: S5 2 camera 10.24 / 10.30 fps, 4 camera 5.16 / 5.17 fps, nên sai số giữa các lượt dưới 1 %; riêng các lượt có viewer Edge nhiễu hơn vì trình duyệt tranh CPU với server (xem S4, S6). Mỗi lượt 60 s sau warmup 10 s; "CPU" là tổng trên mọi nhân (100 = 1 nhân, máy tối đa 1200), media_server là tổng 5 container theo `docker stats`.

### Trước / sau (S1-S4)

Viewer của baseline và legacy là MJPEG (đo ở sim_viewers, "e2e" = từ lúc camera đóng dấu tới lúc viewer nhận xong frame); viewer của media_server là Edge headless qua WebRTC (đo **glass-to-glass**: tới lúc frame được trình duyệt hiển thị, nên khắt khe hơn e2e). Để so cùng một thước, S3 có thêm dòng MJPEG glass-to-glass bằng Edge trên legacy_ws (99 / 134 ms).

| Kịch bản | Chỉ số | baseline (P0-6) | legacy_ws nay | media_server (compose) |
|---|---|---|---|---|
| **S1** 1 cam, 1 viewer, AI tắt | CPU | 102 % | 11 % | **10 %** (mediamtx 2.5, api 2.1, worker 2.2, consumer 2.4, redis 0.3) |
| | RAM | 546 MB | 602 MB | 817 MB (tổng 5 container, worker đã nạp model) |
| | độ trễ | 41 / 71 ms (e2e) | 37 / 64 ms (e2e) | 69 / 80 ms (glass-to-glass) |
| **S2** 1 cam, 5 viewer, AI tắt | CPU | 101 % | 10 % | **19 %** (mediamtx 10.4) |
| | độ trễ | 54 / 84 ms | 35 / 64 ms | 82 / 95 ms (glass) |
| **S3** 1 cam, 1 viewer, AI bật | FPS / camera | 11.6 | 15.0 | **14.9** |
| | YOLO p50 / p95 | 72.2 / 122.3 ms | 27.6 / 47.4 ms | 40.8 / 65.1 ms (mỗi frame, không bỏ frame) |
| | CPU | 842 % | 118 % | 382 % (worker 366; phát hiện 14.9 lần/s thay vì 7.5) |
| | RAM | 998 MB | 605 MB | 781 MB |
| | băng thông vào | 3.18 Mbit/s | 3.21 Mbit/s | **0.69 Mbit/s** |
| | độ trễ tới người xem | 94 / 369 ms (e2e) | 48 / 65 ms (e2e); **99 / 134 ms** glass (Edge) | **61 / 78 ms** glass (WebRTC) |
| **S4** 4 cam, 2 viewer/cam, AI bật | FPS / camera | 3.4 | **13.4** (tổng 53.8) | 3.5 (tổng 14.2) với 8 Edge; **5.2** (tổng 20.6) không có viewer (= S5) |
| | YOLO p50 / p95 | 306.0 / 608.9 ms | 75.3 / 144.0 ms | 135.5 / 270.8 ms (batch trung bình 2.0) |
| | CPU | 894 % | 580 % | 598 % trong container + 218 % của 8 Edge và 4 ffmpeg trên host |
| | RAM | 1998 MB | 672 MB | 940 MB |
| | độ trễ tới người xem | 436 / 2381 ms (e2e) | 187 / 226 ms (e2e) | 84 / 102 ms (glass) |

Đọc bảng cho đúng:

- **legacy_ws nay so với baseline** là phần cải thiện lớn nhất: S3 CPU 842 → 118 %, S4 FPS mỗi camera 3.4 → 13.4 và RAM 1998 → 672 MB, S1/S2 CPU 101 → 10 % (P1-1 encode MJPEG một lần, P1-3 ByteTrack, P1-4/P1-5 face và detector dùng chung, P3-1 OpenVINO).
- **media_server không nhanh hơn legacy về AI, và cố ý chạy việc nhiều hơn**: worker phát hiện trên mọi frame (14.9 lần/s ở S3) còn legacy chỉ trên 1/2 số frame (7.5 lần/s), nên CPU cao hơn và với nhiều camera FPS mỗi camera thấp hơn (S4: 5.2 so với 13.4). Cùng khối lượng (`WORKER_FRAME_SKIP=2`) thì 4 camera cho 10.3 fps so với 12.8 fps (xem S5); phần chênh còn lại là detector chạy chậm hơn trong container: ~21 so với ~26 lần/s ở 4 camera, và 40.8 so với 27.6 ms mỗi lần gọi ở 1 camera. Chưa tách được nguyên nhân giữa overhead Docker Desktop/WSL2 và việc detector chạy liên tục (laptop hạ xung khi tải kéo dài, legacy chỉ chiếm ~20 % thời gian).
- Cái media_server **đổi lấy**: băng thông vào ÷4.6 (3.21 → 0.69 Mbit/s mỗi camera, ghi hình do MediaMTX không cần encode lại), độ trễ tới người xem giảm (WebRTC glass 61 ms so với MJPEG glass 99 ms trên cùng máy, p95 78 so với 134 ms), AI tách khỏi API (API 2-6 % CPU thay vì 118-580 %; worker sập hay chậm không làm đứng video, đã kiểm ở P2-4), và viewer không tốn CPU AI. S1/S2 nhỉnh hơn legacy về CPU chủ yếu vì MediaMTX nhận H.264 thẳng (2.5-10 %) trong khi legacy decode JPEG + ghi hình; độ trễ glass-to-glass của S1/S2 (69-82 ms) cao hơn S3 (61 ms) vì không có tải AI nên Edge chỉ xử lý video nhưng jitter buffer của Chrome vẫn cộng ~40-50 ms.
- S4 media_server trong bảng **bị méo bởi chính bài đo**: 8 Edge headless dùng 218 % nhân trên cùng máy (toàn hệ thống 80 % bận) nên worker chỉ được 3.5 fps/camera. Con số sạch của kiến trúc là S5 (không viewer).

![FPS theo số camera](img/bench_fps_vs_cameras.png)

### S5: tăng dần số camera (không viewer, AI bật)

Thêm N camera cho tới khi FPS mỗi camera < 10. "FPS" = số frame/s mỗi camera mà pipeline lấy ra xử lý (nguồn RTSP / hàng đợi chỉ giữ frame mới nhất, frame cũ bị thay chứ không xếp hàng). media_server chạy với `WORKER_FRAME_SKIP=1` (mặc định, mọi frame lấy ra đều qua YOLO nên FPS cũng là số lần phát hiện) và `=2` (như legacy). legacy_ws dùng `frame_skip` 2 mặc định.

| Camera | legacy_ws: FPS/cam (tổng), CPU, RSS | worker skip 1: FPS/cam (tổng), phát hiện/s, YOLO p50, CPU stack, RSS stack | worker skip 2: FPS/cam (tổng), phát hiện/s |
|---|---|---|---|
| 1 | 15.0 (15.0), 112 %, 604 MB | 14.9 (14.9), 14.9, 40 ms, 346 %, 771 MB | - |
| 2 | 15.0 (30.0), 247 %, 625 MB | **10.2** (20.5), 20.5, 48 ms, 547 %, 824 MB | 15.0 (30.0), 15.0 |
| 4 | 12.8 (51.4), 559 %, 654 MB | **5.2** (20.6), 20.6, 92 ms, 588 %, 842 MB | **10.3** (41.2), 20.6 |
| 8 | 6.5 (52.2), 566 %, 711 MB | 2.4 (19.0), 19.0, 231 ms, 584 %, 911 MB | 4.8 (38.4), 19.2 |
| 16 | 3.1 (49.5), 559 %, 818 MB | 1.0 (16.6), 16.6, 253 ms, 627 %, 1004 MB | 2.1 (33.2), 16.6 |

- **Ngưỡng 10 fps mỗi camera**: media_server với YOLO mỗi frame giữ được **2 camera** (10.2), với `WORKER_FRAME_SKIP=2` được **4 camera** (10.3); legacy_ws (cũng mỗi 2 frame) được **4 camera** (12.8). Từ 8 camera trở đi cả ba cấu hình đều dưới 10.
- Máy **không** bão hòa CPU: ở trạng thái đứng đầu tải (4-8 camera) CPU hệ thống 59-63 % (container 588 %, thêm 2-4 ffmpeg giả lập camera và Docker). Ở 16 camera CPU hệ thống 72 %, 16 ffmpeg giả lập camera ngốn 109 % nhân trên host và vài frame của simulator trễ (20-25 frame trên 14400): điểm 16 hơi bị méo về phía thấp.
- Số `phát hiện/s` phẳng ở ~20.5 lần/s (khi 16 camera tụt xuống 16.6 vì tranh CPU với các ffmpeg): đó là **trần của một detector**. Batch không giúp: `best_dynamic.onnx` batch 4 (trung bình 2.0-4.0 frame mỗi lần gọi) cho 20.6 lần/s, y hệt `best.onnx` batch 1 mà compose đặt cho worker (20.8 lần/s, nhưng RAM stack 541 MB thay vì 842-910 MB, OPS-13).

### Nút thắt hiện tại

1. **Throughput của một detector (OpenVINO FP32, ~43 ms mỗi frame, ~21 lần/s trong container; ~26 lần/s trên Windows)**. Bằng chứng: tổng phát hiện/s phẳng ~20.5 khi tăng 2 → 8 camera, thời gian chờ trong engine p50 tăng 19 → 89 → 191 → 648 ms (2 / 4 / 8 / 16 camera), `source_replaced` (frame bị thay trước khi tới tay detector) 565 → 2340 → 6018 → 13254, độ trễ frame → Redis p50 142 → 249 → 427 → 984 ms. Batch lớn hơn không giúp trên CPU (P3-1: thời gian mỗi frame giữ nguyên khi batch 1 → 8).
2. **Không phải băng thông, RAM, MediaMTX, Redis hay consumer**: ở 16 camera MediaMTX 29 % nhân, Redis 3 %, API 6 %, consumer 7 %, stack 1004 MB RAM, ingest 11 Mbit/s.
3. Worker đang dùng ~5.5 nhân (OpenVINO cấu hình LATENCY chỉ chạy một luồng yêu cầu), nên còn dư ~4-6 nhân logic của máy: đó là chỗ để mở rộng bằng cách thêm process worker, nhưng hiện chưa làm được vì worker không chia camera (PERF-12).
4. Phía người xem: WebRTC tốn ~2.1 % nhân MediaMTX cho mỗi viewer và không đụng tới AI; MJPEG legacy gần như không tốn thêm CPU nhưng mỗi viewer 3.2 Mbit/s thay vì 0.7.

### S6: 1 camera, 20 viewer WebRTC, và CPU theo số viewer

20 trình duyệt Edge headless trên cùng laptop **không dùng được làm phép đo server**: lượt "20 Edge" (`stack-S6.json`) cho glass-to-glass 751 / 855 ms và mỗi viewer chỉ 5.4 fps, toàn bộ vì 20 renderer ngốn 287 % nhân và 85 % hệ thống bận (worker tụt còn 9.7 fps). Vì vậy S6 chuẩn dùng **1 Edge đo độ trễ + 19 viewer WebRTC không trình duyệt** (`tools/bench/whep_viewers.py`, aiortc, giải mã H.264 bằng phần mềm): worker giữ 14.2 fps, viewer Edge glass p50 / p95 **116 / 137 ms**, cả 19 viewer nhận 15.0 fps; server: mediamtx 43 %, api 6 %, worker 461 %, redis 2 %, consumer 4 %, RSS stack 875 MB. Băng thông ra 20 × 0.7 ≈ 14 Mbit/s.

CPU phía server theo số viewer của **một camera** (AI bật). WebRTC dùng viewer aiortc (không méo CPU của Edge), MJPEG dùng `sim_viewers.py` (`MJPEG_MAX_VIEWERS=0`):

| Viewer | MJPEG legacy_ws: CPU, độ trễ e2e p50 / p95 | WebRTC: CPU stack (mediamtx / api / worker), FPS worker |
|---|---|---|
| 0 | 112 % | 346 % (1.8 / 3.5 / 336), 14.9 |
| 1 | 118 % (S3), 48 / 65 ms | 359 % (3.6 / 4.3 / 345), 15.0 |
| 5 | 118 %, 48 / 65 ms | 387 % (12.3 / 3.5 / 365), 15.0 |
| 10 | 121 %, 48 / 65 ms | 434 % (22.8 / 3.8 / 400), 14.9 |
| 20 | 117 %, 47 / 63 ms | 504 % (43.3 / 4.6 / 449), 14.5 |

- MJPEG legacy gần như **không tốn thêm CPU theo viewer** (112 → 117 % ở 20 viewer): FrameHub (P1-1) encode một lần mỗi frame. Nhưng nó gánh luôn AI (118 %) trong API, và mỗi viewer nhận 3.2 Mbit/s.
- WebRTC tốn **~2.1 % nhân MediaMTX mỗi viewer** (tuyến tính: 3.6 / 12.3 / 22.8 / 43.3 % ở 1 / 5 / 10 / 20), cộng **~1.6 % nhân của API** nếu viewer là trình duyệt vì overlay relay (PERF-11; đo với 5 và 10 Edge: api 11.9 và 20.3 %). Phần tăng của worker (336 → 449 %) không phải chi phí viewer mà là tranh CPU với các client aiortc cùng máy (FPS vẫn 14.5 so với 14.9).
- Độ trễ: WebRTC giữ **61 / 78 ms (1 Edge), 87 / 106 (5), 121 / 157 (10)**, tăng theo số trình duyệt vì chúng cùng giải mã trên một CPU; với 20 viewer mà chỉ 1 là Edge: 116 / 137 ms. Phía server không phải nút thắt ở mức 20 viewer (mediamtx 43 % một nhân).

![CPU theo số viewer](img/bench_cpu_vs_viewers.png)
![Độ trễ tới người xem](img/bench_latency.png)

### Độ trễ từ sự kiện tới thông báo

`events.started_at` (người vào vùng cấm) → lúc nhà cung cấp nhận tin (stub gửi mất 50 ms mỗi kênh, 2 kênh gmail + telegram mỗi sự kiện), 4 camera, `EVENT_COOLDOWN_SECONDS=0` để có nhiều sự kiện, `INTRUSION_HOLD_SECONDS=2`. Công cụ: `tools/bench/event_latency.py` (SQLite của consumer + file send, hoặc log của `run_server_offline.py --event-log`).

| Kiến trúc | Số sự kiện | started_at → gửi xong (cả 2 kênh) p50 / p95 / max | Phần ngoài thời gian giữ 2 s (p50) |
|---|---|---|---|
| legacy_ws (gửi trong tiến trình API) | 35 | 2.12 / 2.15 / 2.16 s | ~0.12 s |
| media_server (worker → Redis Streams → event-consumer) | 60 | 2.29 / 2.40 / 2.46 s | ~0.29 s |

Consumer tự đo từ lúc phát hiện (`ts` của entry) tới khi ACK: p50 / p95 **186 / 400 ms** (24 sự kiện trong cửa sổ 60 s). Vậy media_server chậm hơn **~0.17 s** ở p50 so với gửi trực tiếp trong API, và phần lớn không nằm ở Redis: khoảng giữ 2 s chỉ kết thúc ở frame được phát hiện tiếp theo, mà mỗi camera chỉ được xử lý 5.2 fps (khoảng cách frame ~190 ms) so với 12.8 fps của legacy (~78 ms); phần Redis + consumer (XADD → ACK, gồm 2 lần gửi stub 50 ms và ghi SQLite) là ~0.19 s ở p50, trong đó ~0.1 s là chính 2 lần gửi stub. Đổi lại có at-least-once, idempotent, DLQ và scale-out consumer (P2-3: 0 mất, 0 trùng khi kill consumer giữa chừng). Cộng thời gian gửi thật của Gmail/Telegram (thường 0.5-2 s) ở cả hai. Mốc "hold 2 s" chiếm gần hết con số; đây không phải điểm nghẽn.

![Độ trễ sự kiện](img/bench_event_latency.png)

### Băng thông vào

| Đường ingest | Băng thông / camera | 16 camera |
|---|---|---|
| JPEG q80 / WebSocket (baseline, legacy_ws) | 3.18-3.26 Mbit/s | ~52 Mbit/s |
| H.264 800k / RTSP (media_server) | **0.69-0.70 Mbit/s** (mọi lượt media_server: 0.69 hoặc 0.70) | ~11 Mbit/s |

Ghi hình do MediaMTX ghi nguyên H.264 (không encode lại): 0.69 Mbit/s ≈ 5.2 MB/phút ≈ **7.5 GB/ngày mỗi camera** (`MEDIAMTX_RECORD_DELETE_AFTER` mặc định 7 ngày ≈ 52 GB mỗi camera).

### Giới hạn của một máy và ước tính tài nguyên cho mỗi camera

Trên laptop này (6 nhân / 12 luồng, CPU only, 640x360@15 fps, `best_dynamic.onnx`/OpenVINO FP32):

| Khối lượng | Giới hạn đo được |
|---|---|
| AI, phát hiện mọi frame (`WORKER_FRAME_SKIP=1`) | **2 camera** ở ≥ 10 fps (10.2 fps); tổng ~20.5 phát hiện/s |
| AI, phát hiện mỗi 2 frame (`=2`, hoặc legacy_ws) | **4 camera** ở ≥ 10 fps (10.3 / 12.8 fps) |
| Chỉ xem / ghi hình (AI tắt) | chưa đo tới giới hạn; ngoại suy từ MediaMTX 1.8 % nhân mỗi camera (ghi + chuyển tiếp, đo 1-16 camera với AI bật): hàng chục camera |
| Viewer WebRTC | ~2.1 % nhân MediaMTX mỗi viewer (+~1.6 % API nếu có overlay): 20 viewer = 43 %, ước tính hàng chục viewer mỗi nhân; băng thông ra 0.7 Mbit/s mỗi viewer |

Ước tính mỗi camera (từ các lượt S5 và viewer ở trên, tuyến tính trong khoảng đã đo):

- **Ingest**: 0.69 Mbit/s vào, 7.5 GB/ngày ghi hình.
- **MediaMTX + Redis + API + consumer**: ~2 % nhân và ~15 MB RAM mỗi camera (MediaMTX 1.8 % ở 1 camera, 29 % ở 16; RAM stack 771 → 1004 MB).
- **AI**: ~0.22-0.28 nhân·giây mỗi lần phát hiện (worker 336 % ở 14.9 lần/s, 567 % ở 20.6 lần/s; legacy 559 % ở 25.7 lần/s). Với tốc độ phát hiện r mỗi camera: r = 15 → ~3.7 nhân, r = 7.5 → ~1.9 nhân, r = 2 → ~0.5 nhân. Số camera tối đa ≈ 21 / r (r = 5 → 4 camera, r = 2 → ~10 camera) cho tới khi detector đầy; RAM worker 550 MB (1 camera) → 750 MB (16 camera).
- Viewer thêm: xem bảng trên.

### Bước tiếp theo nếu cần scale

1. **Giảm chi phí mỗi camera trước khi thêm máy**: tăng `WORKER_FRAME_SKIP` (2 → 4 camera, 3 → ~6), chỉ phát hiện khi có chuyển động (chưa làm, chưa đo), dùng INT8 (P3-1: 31 ms thay vì 43 ms mỗi frame, +~40 % throughput, mất ~5 % precision, chưa bật mặc định).
2. **Nhiều worker, chia camera theo shard**: mỗi worker nhận `hash(camera_id) % N == i` (biến `WORKER_SHARD=i/N`, hiện chưa có: worker nào cũng nhận mọi camera online và sẽ xử lý trùng, PERF-12). Một worker chỉ dùng ~5.5/12 luồng của laptop này nên 2 worker trên cùng máy có thể nâng trần lên (ước tính 1.5-2×, **chưa đo**); trên nhiều máy thì tuyến tính theo số máy, vì mọi thứ còn lại đã tách rời: MediaMTX đọc RTSP độc lập, Redis Streams gom detections/events, consumer scale bằng `docker compose up --scale event-consumer=N` (consumer group).
3. **GPU hoặc NPU** cho detector (P3-1 đã chuẩn bị `DETECTOR_BACKEND`; chưa có phần cứng để đo): một GPU thường cho hàng trăm lần phát hiện/s với batch lớn, khi đó trần chuyển sang decode RTSP (PyAV software, ~1-2 % nhân mỗi camera) và MediaMTX.
4. Phía viewer: MediaMTX scale ngang bằng nhiều instance sau load balancer (hoặc CDN cho LL-HLS); gộp overlay relay thành một reader mỗi camera (PERF-11) khi quá vài chục viewer; cần TURN cho người xem ngoài LAN (OPS-12).

### Những gì chưa đo / hạn chế

- Máy đo duy nhất; container (Docker Desktop, WSL2) cho detector 21 phát hiện/s so với 26 của tiến trình native Windows ở 4 camera, chưa tách nguyên nhân; trên Linux thật số có thể khác.
- Viewer và camera giả lập chạy cùng máy với server nên tranh CPU (đã tách riêng trong bảng khi ảnh hưởng đáng kể). 16 camera đã làm 16 ffmpeg libx264 + Python trên host.
- Gallery khuôn mặt rỗng (như baseline), nên face recognition không có job; chi phí face đã đo ở P1-4 (chạy ngoài pipeline). Cùng một video lặp 20 s cho mọi camera.
- Độ trễ WebRTC dùng Edge headless cùng máy (đồng hồ chung), không gồm cảm biến camera và scan-out màn hình; viewer aiortc đo "giải mã xong trong Python" (không dùng làm glass-to-glass).
- Thời gian gửi thông báo thật (Gmail/Telegram) không đo; stub 50 ms mỗi kênh.
- Supabase thật không tham gia (round-trip tới Supabase của consumer và worker sẽ cộng thêm vào độ trễ sự kiện).

### Tái hiện

Lệnh trong `tools/bench/README.md`, mục "Full-stack runs (P4-3)". Tên file kết quả: `legacy-S1..S4`, `legacy-S5-cams{1,2,4,8,16}`, `legacy-viewers-{5,10,20}`, `legacy-events`, `legacy-edge-mjpeg-1`, `stack-S1..S4`, `stack-S6`, `stack-S6light`, `stack-S5-cams{1,2,4,8,16}` (+ `-r2` lặp lại), `stack-S5skip2-cams{2,4,8,16}`, `stack-S5b1-cams4` (best.onnx, batch 1), `stack-viewers-{1,5,10,20}light`, `stack-viewers-{5,10}` (Edge), `stack-events`, `events-{legacy,stack}`.

## Nhật ký đo theo task

| Ngày | Commit / Task | Kịch bản | Pipeline FPS / cam | Inference p50 / p95 (ms) | CPU % | RAM (MB) | Băng thông vào / cam | Độ trễ end-to-end | Ghi chú |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-23 | baseline (e0a2df9 + P0-6 instrumentation) | S0 (tham chiếu: 1 cam, 0 viewer, AI tắt) | 14.1 | - | 4 | 546 | 3.18 Mbit/s | - | record p50 1.9 ms; 41/847 frame bị bỏ ở `worker_drain` (5%) |
| 2026-12-23 | baseline (e0a2df9 + P0-6 instrumentation) | S1 | 14.2 | - | 102 | 546 | 3.18 Mbit/s | 41 / 71 ms | 1 viewer; encode_mjpeg p50/p95 0.5/1.0 ms; viewer nhận **1303 fps thô nhưng chỉ 14.1 fps frame khác nhau** (server gửi lại cùng một frame liên tục); 38/847 frame bỏ ở `worker_drain` |
| 2026-12-23 | baseline (e0a2df9 + P0-6 instrumentation) | S2 | 14.2 | - | 101 | 547 | 3.18 Mbit/s | 54 / 84 ms | 5 viewer; mỗi viewer 256 fps thô (tổng 1279 frame/s, bằng S1) / 14.1 fps duy nhất; 33/846 frame bỏ ở `worker_drain` |
| 2026-12-23 | baseline (e0a2df9 + P0-6 instrumentation) | S3 | 11.6 | 72.2 / 122.3 | 842 | 998 | 3.18 Mbit/s | 94 / 369 ms | 60 s; face p50/p95 118/149 ms; track p50/p95 0.8/107 ms; viewer 666 fps thô / 11.3 duy nhất; 178/839 frame rơi (21%); 3 thông báo |
| 2026-12-23 | baseline (e0a2df9 + P0-6 instrumentation) | S4 | 3.4 | 306.0 / 608.9 | 894 | 1998 | 3.22 Mbit/s | 436 / 2381 ms | 60 s, 4 cam, 8 viewer; face p50/p95 252/493 ms; track p95 1097 ms; viewer 57 fps thô / 2.2 duy nhất; **2153/2936 frame rơi (73%)**; 7 thông báo |
| 2026-12-23 | A/B "trước" P1-3 (origin/main 4e50f46, DeepSORT, frame_skip 5) | S3 | 11.4 | 73.2 / 128.8 | 811 | 882 | 3.19 Mbit/s | 107 / 382 ms | 60 s; **đo cùng lúc với 2-3 agent khác đang dùng CPU** (chạy ngay trước dòng dưới); track p50/p95 0.7/117.1 ms; face p50/p95 120/149 ms; viewer 657 fps thô / 11.1 duy nhất; 185/834 frame rơi (22%); 3 thông báo |
| 2026-12-23 | P1-3 (ByteTrack, frame_skip 2) | S3 | 14.2 | 88.8 / 147.2 | 983 | 576 | 3.18 Mbit/s | 103 / 260 ms | 60 s, ngay sau dòng trên, cùng tải nền; track p50/p95 0.9/2.0 ms; face p50/p95 150/195 ms; viewer 529 fps thô / 13.4 duy nhất; **46/856 frame rơi (5%)**; 2 thông báo. YOLO chạy mỗi 2 frame thay vì 5 nên CPU cao hơn và inference p50 tăng (tranh CPU), nhưng tracker không còn embedder MobileNet (track p95 117 → 2 ms, RAM −300 MB) |
| 2026-12-23 | A/B: origin/main 4e50f46 (trước P1-1) | S1 | 14.0 | - | 97 | 516 | 3.20 Mbit/s | 42 / 74 ms | chạy ngay trước dòng dưới; **57943 encode / 800 frame xử lý** (72 encode/frame); viewer 1020 fps thô / 14.0 duy nhất, 380 Mbit/s; MJPEG 1011 frame/s gửi; GET /openapi.json p50/max 3/13 ms; 59/860 frame bỏ ở `worker_drain` |
| 2026-12-23 | P1-1 (task/P1-1) | S1 | 14.2 | - | **5** | 515 | 3.20 Mbit/s | 40 / 68 ms | **810 encode / 810 frame xử lý**; encode_mjpeg p50/p95 0.5/1.0 ms (q80); viewer 14.1 fps thô = 14.1 duy nhất, 3.2 Mbit/s; GET /openapi.json p50/max 2/9 ms; 47/858 bỏ ở `worker_drain` (PERF-8, chưa sửa) |
| 2026-12-23 | A/B: origin/main 4e50f46 (trước P1-1) | S2 | 14.3 | - | 102 | 516 | 3.20 Mbit/s | 66 / 106 ms | 5 viewer; **52292 encode / 824 frame**; mỗi viewer 179 fps thô / 14.2 duy nhất, 67 Mbit/s; MJPEG 905 frame/s gửi; GET /openapi.json p50/max **12/37 ms** |
| 2026-12-23 | P1-1 (task/P1-1) | S2 | 14.1 | - | **6** | 513 | 3.20 Mbit/s | 38 / 69 ms | 5 viewer; **809 encode / 809 frame** (không nhân theo số viewer); mỗi viewer 14.1 fps thô = duy nhất, 3.2 Mbit/s; MJPEG 71 frame/s gửi (= 5 × 14.1); GET /openapi.json p50/max 2/8 ms |
| 2026-12-23 | P1-2 (task/P1-2) | S1 | 14.6 | - | 5 | 389 | 3.23 Mbit/s | 31 / 65 ms | **30 s** (không phải 60 s); decode chuyển sang worker, p50 1.3 ms; 394 encode / 394 frame; **13/407 frame bỏ (3%)**, trước 5% (PERF-8 giảm: nhánh AI tắt chỉ ngủ phần còn lại của 1/15 s); GET /openapi.json p50/max 2/14 ms |
| 2026-12-23 | P1-2 (task/P1-2) | S3 | 14.8 | 65.8 / 96.6 | 992 | 584 | 3.23 Mbit/s | 79 / 198 ms | **30 s**; decode p50 1.4 ms (trên worker, không còn trên event loop); track p50/p95 1.1/1.9 ms; face p50/p95 121/147 ms; 6/406 frame rơi; 1 thông báo; GET /openapi.json p50/max 2/16 ms |
| 2026-12-23 | A/B "trước" P1-4 (origin/main 8aab80a, face đồng bộ trong worker) | S3 + gallery, face bật | 15.0 | 64.9 / 97.0 | 1037 | 581 | 3.18 Mbit/s | 79 / 157 ms | 60 s; gallery tổng hợp (3 người thật cắt từ video + 17 người ngẫu nhiên, 60 embedding); máy chỉ chạy bench lúc bắt đầu (CPU hệ thống < 25 %, các agent khác lúc đó có bench riêng chạy xen kẽ); face p50/p95 100/145 ms **chạy trong pipeline** (10 crop); 2/857 frame rơi. Lượt lặp lại: 14.8 fps, 12/858 rơi, độ trễ p95 203 ms |
| 2026-12-23 | P1-4 trên nền 8aab80a (FaceEngine dùng chung, FaceGallery, FaceWorker async + voting, `FACE_ORT_THREADS`=2) | S3 + gallery, face bật | 15.0 | 66.1 / 99.8 | 1013 | 592 | 3.20 Mbit/s | 80 / 110 ms | 60 s, ngay sau dòng trên; face p50/p95 174/197 ms **trên thread FaceWorker** (18 crop: voting cần ≥ 2 kết quả/track), pipeline không chờ; **0/859 frame rơi**; viewer 15.0 fps duy nhất. Lượt trước đó (cùng code, tải nền khác): 12.9 fps, 119 rơi, YOLO p50 97 ms (máy bận). Trước khi giới hạn luồng ORT của face (ORT mặc định = 1 luồng spin/nhân): 14.7 fps ×2, 16-19 rơi, YOLO p95 137-144 ms |
| 2026-12-23 | A/B "trước" P1-4 (origin/main 8aab80a) | S3, face tắt (tham chiếu) | 15.6 | 69.9 / 136.0 | 980 | 484 | 3.18 Mbit/s | 83 / 156 ms | 60 s; detection bật, face tắt; 43/936 frame rơi |
| 2026-12-23 | P1-4 trên nền 8aab80a | S3, face tắt (tham chiếu) | 15.0 | 63.1 / 75.0 | 1047 | 452 | 3.20 Mbit/s | 76 / 87 ms | 60 s, ngay sau dòng trên; 0/859 frame rơi. Face bật (dòng P1-4 ở trên) ≈ face tắt: 15.0 vs 15.0 fps, RSS +140 MB (model face) |
| 2026-12-23 | P1-4 rebase lên main có P1-2 (8692236) | S3 + gallery, face bật | 14.9 | 65.6 / 110.3 | 1014 | 576 | 3.20 Mbit/s | 77 / 130 ms | 60 s, kiểm tra lại sau rebase, máy yên; face p50/p95 181/275 ms trên worker (15 crop); 2/859 frame rơi; upload gallery giữa stream: khựng dài nhất 172 / 234 ms (nền 125 ms) |
| 2026-12-23 | A/B "trước" P1-5 (origin/main ae1ed2b, mỗi camera 1 YOLO) | S4 | 2.9 | 657.5 / 981.4 | 824 | 734 | 3.24 Mbit/s | 746 / 1062 ms | 60 s, 4 cam, 8 viewer, face bật, gallery rỗng (không có face job); **FPS từng camera 2.6–3.4, tổng 11.6 fps**; 2786/3460 frame rơi; 8 dòng `Loading … best.onnx` (4 model × 2); viewer 2.7 fps duy nhất; có agent khác chạy song song (xem mục P1-5) |
| 2026-12-23 | P1-5 (InferenceEngine dùng chung, round-robin, batch 1) | S4 | 6.2 | 78.0 / 116.9 | 1037 | **492** | 3.24 Mbit/s | **352 / 449 ms** | 60 s, ngay sau dòng trên; **FPS từng camera 6.2–6.2, tổng 24.8 fps**; inference wait p50/p95 250/300 ms; batch size 1 (100 %, 710 lần gọi detector); 2017/3436 frame rơi; 2 dòng `Loading …` (1 model); viewer 6.2 fps duy nhất; CPU hệ thống ~98 % lúc bắt đầu (tải nền) |
| 2026-12-23 | P1-5 (lượt 2, chạy trước main) | S4 | 5.5 | 90.1 / 142.8 | 831 | 490 | 3.24 Mbit/s | 385 / 507 ms | 60 s; FPS từng camera 5.5–5.5, tổng 22.0 fps; wait p50/p95 264/454 ms; batch 1 (630 lần gọi); 2181/3442 rơi; CPU hệ thống 40–56 % lúc bắt đầu |
| 2026-12-23 | A/B "trước" P1-5 (lượt 2, ngay sau dòng trên) | S4 | 4.0 | 441.3 / 943.1 | 1085 | 735 | 3.24 Mbit/s | 584 / 809 ms | 60 s; FPS từng camera 2.5–5.4, tổng 15.8 fps; 2532/3440 rơi; 8 dòng `Loading …` |
| 2026-12-23 | A/B "trước" P1-5 (origin/main ae1ed2b) | S3 | 14.4 | 82.8 / 187.8 | 795 | 450 | 3.20 Mbit/s | 100 / 243 ms | 60 s, gallery rỗng; 36/859 frame rơi; 2 thông báo |
| 2026-12-23 | P1-5 | S3 | 15.0 | 88.1 / 141.1 | 812 | 456 | 3.20 Mbit/s | 100 / 162 ms | 60 s, ngay sau dòng trên; inference wait p50/p95 0.5/1.0 ms (1 camera: gần như không chờ); batch 1; 1/859 frame rơi; 3 thông báo. Không thụt lùi với 1 camera |
| 2026-12-23 | P2-2 (AI worker, chạy trực tiếp trên Windows, `WORKER_FRAME_SKIP=2`) | S3 tương đương: 1 cam RTSP H.264 800k (`sim_cameras --mode rtsp`), detection + face bật, gallery rỗng, 0 viewer | 14.6 | 88.2 / 143.6 | 888 | 444 | 0.70 Mbit/s | - | 60 s; worker offline (`run_worker_offline.py`) đọc MediaMTX 1.23 + Redis 8.10 trong Docker; 878 entry `detections` (439 frame detect = 7.3 detection/s), 0 lỗi publish; RTSP 15.0 fps vào, 24 frame bị thay trước khi lấy (`source_replaced`); 1 event (XADD + gửi local); có agent khác chạy song song. Độ trễ đo ở dòng compose bên dưới (lượt này đo trước khi sửa cách neo PTS) |
| 2026-12-23 | P2-2 (AI worker, Windows, `WORKER_FRAME_SKIP=1` mặc định) | như trên | 9.7 | 96.4 / 147.5 | 856 | 447 | 0.70 Mbit/s | - | 60 s; mọi frame lấy ra đều chạy YOLO: **9.7 detection/s** (frame_skip 2: 7.3/s), nguồn RTSP tự bỏ frame cũ (320 `source_replaced`) thay vì vẽ lại box cũ; zone update: worker áp dụng sau 64–158 ms (10 lần) |
| 2026-12-23 | P2-2 (compose: `mediamtx redis api worker`, container Linux, `WORKER_FRAME_SKIP=2`) | 1 cam `Clients/camera_rtsp.py` (file → H.264 800k), detection + face bật, gallery rỗng, 0 viewer | 13.2 | 90.3 / 201.2 | ~1100–1180 (docker stats) | 368 | 0.70 Mbit/s | frame → XADD 87 / 199 ms; người đọc Redis 85 / 198 ms | 60 s; 792 entry (396 detect), 0 lỗi, `XLEN` giữ ~500 (MAXLEN ~); API 0.2–1 % CPU, 133 MB (không còn AI); **sửa zone → worker áp dụng 96–121 ms, box mang zone mới xuất hiện trong `detections` sau 97–226 ms (6/6 lần < 1 s)**; kill worker: API `/healthz` 200 và RTSP live vẫn đọc được, chạy lại thì có detections sau 17 s (load model 9 s) |

### Nhận xét baseline (chưa tối ưu gì)

- **PERF-1 xác nhận bằng số.** Không viewer: server dùng 4% CPU. Thêm 1 viewer: 102% (một nhân đầy), và thêm 5 viewer vẫn 101%, vì toàn bộ viewer dùng chung một event loop đã bão hòa: tổng ~1300 frame/s được encode lại từ cùng một `last_drawn_frame`, trong khi camera chỉ tạo 15 frame/s. Băng thông MJPEG mỗi viewer ~95-495 Mbit/s (S2/S1) so với 3.2 Mbit/s đi vào. Event loop dùng chung với WS ingest, nên độ trễ p50 tăng 41 → 54 ms khi có 5 viewer.
- **Pipeline AI không theo kịp.** S3: 11.6 fps/15 (rơi 21% frame ở `ingest_queue`), YOLO p50 72 ms, face recognition p50 118 ms chạy đồng bộ trong vòng lặp. S4 (4 camera): 3.4 fps/camera, rơi 73% frame, độ trễ p95 2.4 s, RAM 2 GB (4 bộ model riêng, PERF-5).
- CPU của S3/S4 ~8-9 nhân do onnxruntime/torch dùng hết luồng, nên 4 camera tranh nhau CPU chứ không scale tuyến tính.
- "Pipeline FPS" ở S0-S2 (14.1-14.2) thấp hơn 15 vì nhánh AI tắt còn `time.sleep(1/15)` sau mỗi frame rồi vứt các frame đang chờ (stage `worker_drain`, ~5% frame, PERF-8).
- Cửa sổ đo thực tế là 57 s của lượt chạy 60 s (3 s đầu để viewer kết nối); mọi số trong bảng là delta `/metrics` trong 57 s đó.

### P1-1 — FrameHub (A/B ngay liền nhau, 2026-12-23)

- Đo A/B liên tiếp, cùng máy, cùng cổng, cùng bộ `tools/bench` (bản của nhánh P1-1, chép sang một worktree tạm của `origin/main`): S1 main → S1 P1-1 → S2 main → S2 P1-1, mỗi lượt 60 s + warmup 10 s, 11:16–11:23. **Có tải song song**: các agent P0-4 và P1-3 đang chạy pytest/benchmark trên cùng máy, nên số tuyệt đối dao động vài % (baseline P0-6: S1 102 %, S2 101 %; lượt A/B này: 97 % / 102 %).
- **CPU 97-102 % → 5-6 %** (S1/S2), tức gần bằng S0 (không viewer, 4 %): chi phí MJPEG giờ chỉ là 1 lần `imencode` (~0.5 ms) mỗi frame xử lý, chia sẻ cho mọi viewer. Số encode = số frame xử lý (810/810, 809/809), trước đó 72 encode/frame (S1) và 63/frame (S2).
- Viewer nhận đúng 14.1 fps = fps của pipeline, không còn frame lặp; băng thông mỗi viewer 380 / 67 Mbit/s → 3.2 Mbit/s (≈ băng thông vào, JPEG q80 thay cho mặc định q95 của OpenCV).
- Event loop không còn bị chặn: `GET /openapi.json` trong lúc stream 5 viewer p50/max 12/37 ms → 2/8 ms; độ trễ end-to-end S2 66/106 → 38/69 ms (S1 42/74 → 40/68).
- Số đo trên nhánh P1-1 trước khi rebase lên P0-4 (auth) và P1-3 (ByteTrack): S1/S2 tắt AI nên P1-3 không ảnh hưởng; P0-4 chỉ đổi cách lấy stream token lúc kết nối.
- "Pipeline FPS" ~14.1 vẫn < 15 vì PERF-8 (nhánh AI tắt ngủ `1/15` s và bỏ frame), ngoài phạm vi P1-1.
- Công cụ đo đổi theo: `sim_viewers.py` cắt part theo `Content-Length` (server gửi từ P1-1) và dừng đúng hạn cả khi không có byte nào tới (server mới không gửi gì khi camera ngừng); `sim_cameras` chạy dư 20 s để không tắt trước khi cửa sổ đo kết thúc; `run_bench.py` in thêm số encode/số frame và độ trễ `GET /openapi.json`.

### P1-4: cập nhật gallery giữa lúc stream (khựng hình)

Đo bằng script tạm (không commit): server offline S3 face bật + gallery trên, camera 15 fps, poll `/metrics` ~20 Hz, rồi upload 1 ảnh mặt vào `person_01` qua `POST /known_faces/upload` hai lần (lần 1 "lạnh", lần 2 "ấm"). "Khựng" = khoảng dài nhất giữa hai lần poll thấy `camera_frames_processed_total` tăng (nền khi không upload: 170-250 ms do chu kỳ poll). Chạy liền nhau, máy yên.

| Code | Upload | Thời gian request | Khựng dài nhất | FPS trong [bắt đầu, kết thúc + 5 s] |
|---|---|---|---|---|
| origin/main 8aab80a | lần 1 / lần 2 | 703 / 547 ms | **703 / 594 ms** | 13.0 / 12.7 |
| P1-4 | lần 1 / lần 2 | 969 / 1000 ms | **172 / 235 ms** (= nền) | 15.1 / 14.5 |

Trước P1-4 upload chạy embedding ngay trên event loop (PERF-9: WS ingest và `/metrics` đứng suốt request) rồi worker tạo lại `FaceRecognizer` (load lại RetinaFace + ArcFace, PERF-3). Sau P1-4 embedding chạy trong threadpool, gallery mới được gán nguyên tử, không load model; request dài hơn một chút vì tranh CPU với pipeline đang chạy tiếp. Cùng process chỉ có 1 bộ model face: kiểm tra trong process với 2 camera + 1 upload → `RetinaFace`/`ArcFace` mỗi loại khởi tạo 1 lần, 1 dòng log `Face models loaded … (load #1)`; track được xác nhận `person_01` sau 2 phiếu.

## Kịch bản chuẩn

- **S1** — 1 camera, 1 viewer, AI tắt
- **S2** — 1 camera, 5 viewer, AI tắt (lộ rõ PERF-1)
- **S3** — 1 camera, 1 viewer, detection + face bật
- **S4** — 4 camera, 2 viewer mỗi camera, detection + face bật
- **S5** (P4-3) — tăng dần 1, 2, 4, 8, 16 camera (không viewer, AI bật) cho tới khi FPS mỗi camera < 10
- **S6** (P4-3) — 1 camera, 20 viewer WebRTC, AI bật

### P1-2 — Ingest không chặn + vòng đời recorder (2026-12-23)

- **Latency event loop khi camera kết nối lần đầu** (server offline `--ai on`, poll `GET /openapi.json` mỗi 50 ms, cửa sổ 15 s kể từ lúc chạy `sim_cameras`; script tạm, 2 lượt A/B xen kẽ trên cùng máy, có agent khác chạy song song): origin/main (P4-2 đã merge) max **451 / 393 ms**, P1-2 max **120 / 157 ms**; p50 cả hai ~3 ms. Trên main `get_or_create` (Supabase + load model) chạy ngay trên event loop; với Supabase thật (vài round-trip mạng) khoảng đứng còn dài hơn, ở đây Supabase bị stub nên chỉ còn thời gian load model. Phần ~100-150 ms còn lại ở P1-2 là tranh GIL khi load model trong thread.
- **Tắt client giữa chừng / tắt server**: `sim_cameras` bị kill (TerminateProcess, không có close handshake) sau ~15 s, chạy lại 10 s, rồi gửi Ctrl+Break cho server đang nhận frame: 2 file mp4 (80 và 20 frame), `ffprobe -v error -count_frames` không báo lỗi, `meta.json` có `end` cho cả hai; server thoát sau 0.4 s.
- S1/S3 ở bảng trên đo 30 s (không phải 60 s như baseline) nên chỉ dùng để kiểm tra không thụt lùi.

### P1-5 — InferenceEngine dùng chung (A/B, 2026-12-23)

- **Model có batch cố định.** `best.onnx` export với `batch=1, dynamic=False` (input `[1, 3, 640, 640]`, metadata Ultralytics `'batch': 1`), và repo/máy không có file `.pt` của model YOLO11n này (chỉ có `.pth` của SSD). Vì vậy engine chạy **round-robin trên 1 session dùng chung**: `max_batch` đọc từ input shape = 1, `inference_batch_size` luôn = 1 (100 % lần gọi). Muốn batch thật cần người dùng cung cấp `.pt` để `yolo export model=best.pt format=onnx dynamic=True` (PERF-10); engine tự nhận batch động, không cần sửa code.
- Đo A/B liên tiếp trên cùng máy, cùng cổng (8115), cùng bộ `tools/bench` của nhánh P1-5 (chép sang worktree tạm của `origin/main` ae1ed2b): S4 main → S4 P1-5 → S3 main → S3 P1-5, rồi lượt 2 đảo thứ tự S4 P1-5 → S4 main; mỗi lượt 60 s + warmup 10 s, 12:26–12:38. Gallery rỗng nên không có face job: chỉ so phần detector. **Có tải song song**: các agent P1-6 và P1-7 chạy pytest/bench trên cùng máy (CPU hệ thống trước lượt chạy dao động 1–98 %), nên số tuyệt đối dao động; hai lượt S4 cho cùng kết luận.
- **S4 (4 camera)**: RAM đỉnh **734–735 → 490–492 MB** (−245 MB, bớt 3 bản YOLO + ORT session); tổng throughput **11.6–15.8 → 22.0–24.8 fps** (≈ ×1.6–2.1); FPS từng camera **2.5–5.4 (lệch) → 5.5–6.2 (bằng nhau từng camera)**; YOLO p50 441–658 ms → 78–90 ms (4 session song song, mỗi session spin 1 luồng/nhân, tranh nhau hết CPU; nay 1 session chạy tuần tự); độ trễ end-to-end p50/p95 584–746 / 809–1062 → 352–385 / 449–507 ms. Thời gian chờ trong engine p50 250–264 ms ≈ 3 camera × 1 lần infer: 4 camera với frame_skip 2 cần ~30 lần infer/s, 1 session chỉ làm được ~11/s, nên pipeline vẫn bão hòa (FPS < 15, frame rơi ở `ingest_queue`), nhưng chia đều cho mọi camera.
- **S3 (1 camera)**: không thụt lùi (14.4 → 15.0 fps, 36 → 1 frame rơi, RAM 450 → 456 MB); thời gian chờ engine p50 0.5 ms.
- **Một lần load model**: log server (`run_bench` không lọc stdout) có 8 dòng `Loading …best.onnx for ONNX Runtime inference` với 4 camera trên main (Ultralytics in 2 dòng cho mỗi model), 2 dòng trên P1-5; với `--log-level INFO` engine log đúng 1 dòng `Inference engine ultralytics-onnx: detector loaded … (load #1)`, sau đó 4 dòng `recorder created`.

### P2-1 — Băng thông vào mỗi camera: JPEG/WS vs H.264/RTSP (2026-12-23)

Cùng nguồn và cùng nội dung: `tools/bench/sim_cameras.py`, video `ronaldo_video_1.mp4` từ 50 s, đoạn lặp 20 s, resize 640x360, 15 fps, timestamp burn-in giống nhau, 1 camera, 60 s mỗi lượt. Đo **payload video** phía camera (WS: tổng byte JPEG đã gửi; RTSP: tổng byte H.264 do ffmpeg mã hoá, đếm qua output `tee` ra stdout). Đích: server offline (`run_server_offline.py --pipeline-mode media_server`, AI tắt) cho WS; MediaMTX 1.23.0 trong Docker Desktop cho RTSP.

| Đường ingest | Mã hoá | FPS gửi | Băng thông vào / cam | Byte / frame | Ghi chú |
|---|---|---|---|---|---|
| JPEG / WebSocket (`--mode ws`, như `Clients/camera*.py`) | JPEG q80 từng frame | 15.00 | **3.23 Mbit/s** | 26.9 KB | 898 frame / 24.2 MB |
| H.264 / RTSP (`--mode rtsp`, như `Clients/camera_rtsp.py`) | libx264 ultrafast, zerolatency, GOP 15 (1 s), 800k | 15.01 | **0.70 Mbit/s** | 5.9 KB | 900 frame / 5.3 MB; segment fMP4 MediaMTX ghi được: 59.93 s, 5.29 MB = 0.706 Mbit/s (ghi không re-encode) |

- **Giảm ×4.6** băng thông vào (và dung lượng ghi) mỗi camera; 10 camera: ~32 → ~7 Mbit/s. Ở 800k chất lượng H.264 thấp hơn JPEG q80 một chút ở cảnh nhiều chuyển động; nếu cần nét hơn, `--bitrate 1500k` vẫn chỉ bằng ~½ JPEG (bitrate mục tiêu, chưa đo chất lượng).
- Trên dây còn overhead RTP/RTSP-interleaved (12 + 4 byte mỗi gói ~1.4 KB, ≈ 1 % payload); MediaMTX báo số byte thật ở metric `rtsp_sessions_inbound_bytes` / `paths_inbound_bytes` (Prometheus job `mediamtx`).
- MediaMTX ghi segment đúng 60.0 s (`recordSegmentDuration: 60s`, cắt ở keyframe; segment đầu/cuối ngắn hơn theo lúc camera bắt đầu/ngừng), `ffprobe` đọc được, `/get` của playback server ghép 30 s qua ranh giới hai segment ra đúng 30.06 s.
- Encode H.264 chuyển sang phía camera (ffmpeg libx264 ultrafast; trên Raspberry Pi dùng encoder phần cứng, xem `Clients/README.md`). Server không còn decode JPEG từ WS khi AI đọc RTSP (P2-2).

### P2-2 — AI worker tách process, đọc RTSP, publish lên Redis Streams (2026-12-23)

- Cách đo: `tools/bench/worker_bench.py` (delta `/metrics` của worker trong 60 s + một consumer `XREAD BLOCK` trên `detections:<id>` như relay của P2-4 sẽ làm; `--zone-test` đổi zone trong file stub, gọi `POST /update_zone`, đo tới khi worker đếm message là đã áp dụng và tới entry đầu tiên có box nằm trong zone mới). Stub Supabase/thông báo giống `run_server_offline.py` (`tools/bench/offline_stubs.py`); compose chạy api + worker bằng các script offline đó qua một file override tạm (không dùng `.env` thật).
- **Pipeline FPS** của worker = số frame nó lấy ra khỏi nguồn RTSP mỗi giây. Nguồn chỉ giữ frame mới nhất, nên khi detector chậm thì frame cũ bị bỏ ở nguồn (`source_replaced`) thay vì xếp hàng. So với S3 legacy (P1-5: 15.0 fps, YOLO p50 88 ms) thì cùng tầm: 14.6 fps (Windows) / 13.2 fps (container) với frame_skip 2. Mặc định của worker là `WORKER_FRAME_SKIP=1`: 9.7 detection/s thay vì 7.3/s và không có box "cũ" nào trên overlay; đổi lại không còn frame xen giữa (overlay của P2-4 vẽ entry mới nhất).
- **Độ trễ** ở đây là từ lúc frame tới worker (PTS quy về giờ máy, neo theo frame tới sớm nhất của kết nối) tới lúc entry vào Redis / tới tay người đọc: p50 85–87 ms, p95 ~200 ms ≈ thời gian YOLO. Không gồm encode H.264 ở camera và truyền RTSP, nên không so thẳng được với cột "độ trễ end-to-end" (MJPEG tới viewer) của các dòng legacy; độ trễ glass-to-glass của WebRTC + overlay đo ở P2-4.
- Lúc đầu worker neo PTS theo frame đầu tiên: frame đầu tới trễ (probe/GOP đệm) nên mọi `ts` sau đó nằm *trong tương lai* ~0.2 s (đo được độ trễ âm). Đã sửa: neo theo `min(arrival − pts)` (`app/pipeline/rtsp_source.py`), nên `ts ≤ lúc tới` luôn đúng.
- CPU: worker dùng gần hết các nhân (ORT của YOLO + 2 luồng face), như pipeline trong API trước đây; API ở media_server chỉ còn ~0.5 % CPU, 133 MB.
- Control plane: zone mới tới worker trong ~0.1 s (pub/sub + `set_zones`, phần lớn là chính request HTTP), hiện trên output ≤ 0.23 s khi có người trong khung hình; tiêu chí < 1 s đạt.

### P2-4 — Live view: glass-to-glass MJPEG vs WebRTC, CPU theo số viewer (2026-12-23)

- **Cách đo** (tự động, không chụp màn hình tay): `tools/bench/live_latency.mjs` (playwright-core + Edge 159 đã cài, headless) mở N trang `Website/pi-cam-dash/bench/live.html` (dev server Vite) — trang này render đúng component `LiveVideo` của website, mỗi viewer một browser context riêng (như N người dùng). Với mỗi frame được hiển thị (`requestVideoFrameCallback`, lấy `expectedDisplayTime`; MJPEG `<img>` thì lấy mẫu theo `requestAnimationFrame`) trang đọc 32 ô đen/trắng mà `sim_cameras.py` đốt vào góc dưới (ms lúc gửi, ngay trước khi encode) và lấy **thời điểm hiển thị − stamp** (simulator và Edge cùng máy nên chung đồng hồ). Gồm: encode H.264 (hoặc JPEG), RTSP/WS tới server, MediaMTX → WebRTC/HLS (hoặc pipeline legacy + MJPEG), jitter buffer, decode, hiển thị; không gồm cảm biến camera và scan-out màn hình. Mỗi lượt warmup 10–12 s + đo 30 s. CPU = `docker stats` (100 % = 1 nhân), trung bình ~15 mẫu.
- **Hệ thống**: compose tạm (scratch, `.env` thật không dùng) `mediamtx` 1.23.0 + `redis` 8.10.2 + `api` + `worker` (image hiện tại, server/worker chạy bằng `run_server_offline.py` / `run_worker_offline.py`, stub Supabase), worker mặc định OpenVINO (`best_dynamic.onnx`, P3-1), `WORKER_FRAME_SKIP=1`, detection bật, gallery rỗng. 1 camera `sim_cameras.py --mode rtsp` 640x360@15 fps H.264 800k. Legacy: cùng image, `api` ở `PIPELINE_MODE=legacy_ws` + `sim_cameras.py --mode ws` (JPEG q80), viewer là `<img>` MJPEG. Máy laptop ở mục "Môi trường đo"; Edge chạy cùng máy nên N trình duyệt tranh CPU với worker.

| Live view | Viewer | Glass-to-glass p50 / p95 | FPS / viewer | Overlay msg/s / viewer | CPU api | CPU mediamtx | CPU worker |
|---|---|---|---|---|---|---|---|
| MJPEG legacy, AI bật (box vẽ sẵn trong API) | 1 | 100 / 142 ms | 13.9 | – | 185 % | – | – |
| MJPEG legacy, AI bật | 10 | 95 / 144 ms | 13.9 | – | 186 % | – | – |
| MJPEG legacy, AI tắt (chỉ truyền hình) | 1 | 113 / 140 ms | 15.5 | – | 16 % | – | – |
| MJPEG legacy, AI tắt | 10 | 114 / 145 ms | 15.5 | – | 19 % | – | – |
| **WebRTC (WHEP) + overlay canvas** | 0 | – | – | – | 0.2 % | 0.9 % | 290–470 % |
| **WebRTC (WHEP) + overlay canvas** | 1 | **52 / 66 ms** | 15.3 | 15.3 | 1.8 % | 2.9 % | 351 % |
| **WebRTC (WHEP) + overlay canvas** | 10 | **125 / 165 ms** | 15.2–15.4 | 12.9–13.0 | 14.4 % | 25.9 % | 474 % |
| WebRTC, overlay tắt | 10 | 108 / 130 ms | (*) | – | 0.8 % | 23.1 % | 462 % |
| LL-HLS (fallback, `only=hls`) | 1 | 887 / 898 ms (lượt 90 s: 857 / 2119) | 14.8–15.0 | 14.8 | – | – | – |

(*) lượt này chạy cả 10 trang trong một browser context (trước khi sửa tool), fps mỗi trang 4.7–15 do trình duyệt thiếu CPU; chỉ lấy số CPU server.

- **1 viewer: glass-to-glass 100–113 → 52 ms (p50), p95 140–142 → 66 ms.** MJPEG legacy phải qua decode JPEG + pipeline + encode JPEG trong API (với AI bật còn chờ YOLO cho frame có box), WebRTC đi thẳng MediaMTX → trình duyệt; box đến riêng qua overlay (từ frame tới tay trình duyệt p50/p95 65/102 ms, tức chậm hơn hình ~13 ms ở p50 nên "bù trễ" mặc định 0 là đúng cho WebRTC; với LL-HLS hình trễ ~0.9 s nên box chạy trước hình, cần chỉnh bù trễ ~800 ms).
- **10 viewer**: phía server WebRTC tốn mediamtx 26 % + api 14 % (overlay relay: 0.8 % khi tắt overlay → ~1.4 % một nhân mỗi viewer, PERF-11) và không đụng tới worker; MJPEG legacy tốn ít hơn ở phía API vì FrameHub encode 1 lần cho mọi viewer (P1-1), nhưng cần API làm cả AI (185 %). Độ trễ WebRTC 10 viewer 125 ms p50 vì 10 bộ decode H.264 trong cùng một Edge chạy chung laptop với worker (~4.7 nhân); MJPEG decode nhẹ hơn với trình duyệt. Trên máy viewer riêng thì mỗi viewer giống dòng 1 viewer.
- **CPU worker** (~3.5–4.7 nhân) độc lập với số viewer; nó chạy detection trên mọi frame (≈15 detection/s với OpenVINO) nên không so trực tiếp được với API legacy (frame_skip 2, ONNX Runtime).
- **Tắt worker giữa lượt** (`docker compose stop worker` ở giây 12 của cửa sổ 30 s): video vẫn 15 fps suốt lượt, overlay dừng (5.7 msg/s trung bình = chỉ phần trước khi tắt), badge chuyển "AI: không có dữ liệu"; `GET /cameras/{id}/status` vẫn `online: true` (từ MediaMTX) với `ai.active: false`. Bật lại worker thì overlay trở lại.
- **Mất kết nối**: `docker compose restart mediamtx` giữa lượt 75 s → WebRTC báo "connection lost", player lấy token mới và kết nối lại WebRTC sau ~12 s (gồm camera publish lại); 12.6 fps trung bình cả lượt. Lượt LL-HLS 90 s (> TTL 60 s của stream token) chạy liên tục, hook không từ chối request nào (token được làm mới mỗi 20 s cho các request playlist/part).
- MJPEG với nhiều tab trong **cùng một trình duyệt** chỉ được 6 kết nối HTTP/1.1 mỗi host: lượt đầu (10 trang một context) chỉ 6 trang chạy (1.5 fps), 4 trang treo. WebRTC không bị giới hạn này.

## Face recognition (P3-2)

Công cụ: `python tools/bench/face_eval.py` (seed 0, tái lập được; embedding được cache nên chạy lại chỉ mất ~2 phút, lần đầu 30-40 phút trên CPU vì chạy RetinaFace + ArcFace thật trên 2 × 9164 ảnh). Biểu đồ: `docs/img/face_roc.png`, `docs/img/face_score_hist.png`, `docs/img/face_quality.png` (chỉ đường cong và histogram, không có ảnh mặt).

### Dữ liệu và giao thức

- **Tập chính: LFW** ("Labeled Faces in the Wild", bản *funneled*, Huang et al., UMass Amherst; tải bằng scikit-learn vào thư mục cache **ngoài git**, không commit ảnh nào). LFW công bố cho mục đích nghiên cứu, không kèm giấy phép mã nguồn mở rõ ràng; repo chỉ chứa mã và số liệu tổng hợp, không chứa ảnh. Dùng 9164 ảnh của 1680 người có ≥ 2 ảnh. Cả hai model (RetinaFace + ArcFace mnet của uniface 1.5.3) là model thật của server, chạy CPU.
- **Mô phỏng tình huống thật**: mỗi trial enroll 30 người ngẫu nhiên × 3 ảnh sạch (như upload), 100 trial. Probe "genuine" = các ảnh còn lại của người đã enroll (tối đa 5/người, 8 969 probe), probe "impostor" = 2 000 ảnh/trial của người **không** enroll (200 000 probe), tức là đúng ca "người lạ bị gọi nhầm tên".
- Hai biến thể probe: **clean** (ảnh gốc 250×250, mặt ~95 px) và **degraded** (giả camera giám sát: làm mờ Gaussian σ 0-2.5, thu nhỏ ×0.12-0.7 nên mặt còn ~12-70 px, JPEG q25-70; RetinaFace vẫn tìm thấy mặt ở 99.8 % ảnh). Ảnh gallery luôn là ảnh sạch.
- Quyết định giống `FaceWorker`: lấy người có điểm cao nhất; **FAR** = tỉ lệ probe impostor có điểm cao nhất ≥ t; **FRR** = 1 − tỉ lệ probe genuine mà người điểm cao nhất đúng là người thật *và* ≥ t. Số liệu gộp qua 100 trial (độ lệch chuẩn giữa các trial ghi trong JSON: FAR ±0.8-1.2 điểm % ở mức 1 %, ±0.2-0.3 điểm % ở mức 0.1 %).
- Kiểm tra thêm trên dữ liệu cục bộ của chủ máy (chỉ ghi số tổng hợp, **không** có tên hay ảnh): 2 người có ≥ 2 ảnh (8 ảnh), leave-one-out: điểm genuine nhỏ nhất 0.57, trung vị 0.62, FRR tại t = 0.37 là 0; điểm cao nhất giữa hai người khác nhau 0.11. Một video mẫu (1 frame/giây, 1 246 frame): tìm thấy mặt ở 1 145 frame, 633 frame khớp gallery tại t = 0.37 (không có nhãn, chỉ để kiểm tra "có chạy và có khớp").

### Chiến lược gallery (max / mean / top-2 mean)

Ngưỡng chọn riêng cho từng chiến lược để FAR ≤ 1 %, rồi so FRR; hàng cuối so TAR ở FAR 0.1 %.

| Chiến lược | clean: t @ FAR ≤ 1 % | clean: FRR | clean: TAR @ FAR 0.1 % | degraded: t @ FAR ≤ 1 % | degraded: FRR | degraded: TAR @ FAR 0.1 % |
|---|---|---|---|---|---|---|
| max (cũ) | 0.295 | 0.4 % | 98.0 % | 0.28 | 11.8 % | 79.2 % |
| **mean** | 0.28 | 0.4 % | **99.5 %** | 0.27 | 10.8 % | **82.5 %** |
| top-2 mean | 0.265 | 0.4 % | 99.4 % | 0.25 | 10.7 % | 82.7 % |

Ở FAR 1 % ba chiến lược gần như bằng nhau (rank-1 99.8 % clean, 96.5-96.7 % degraded). Ở vùng FAR thấp (0.1 %) `mean` và `top-2` hơn `max` rõ (+1.5 điểm % clean, +3.3 điểm % degraded), vì một ảnh gallery lạ (góc, ánh sáng) làm `max` bắt nhầm người lạ giống ảnh đó. Chọn `mean` (đơn giản hơn top-2, tương đương): `FACE_GALLERY_STRATEGY=mean`. Với người chỉ có 1 ảnh `mean` = `max`.

### Quality filter (probe degraded, chiến lược mean)

TAR/FRR tính **trên các probe được giữ lại**: probe bị loại không phải là phiếu "Unknown" mà là phiếu thiếu, track thử lại (tối đa 10 lần, mỗi 2 s) khi người tới gần hơn. Vì vậy phải đọc kèm tỉ lệ bị loại.

| Bộ lọc | Bị loại | FRR @ FAR ≤ 1 % | FRR @ FAR ≤ 0.1 % |
|---|---|---|---|
| không lọc | 0 % | 10.8 % | 17.5 % |
| mặt ≥ 16 px (mặc định cũ) | 8 % | 5.6 % | 11.3 % |
| **mặt ≥ 32 px (mới)** | 36 % | **0.9 %** | **2.5 %** |
| + yaw ≤ 0.5 | 36 % | 0.9 % | 2.5 % |
| + độ nét ≥ 100 + yaw ≤ 0.5 | 50 % | 0.8 % | 2.2 % |

- **Kích thước mặt** là tín hiệu duy nhất đáng giá: TAR @ FAR 0.1 % tăng 82 % → 97.5 % khi lọc 32 px, bão hòa ở 40-48 px (98 %) nhưng khi đó bỏ 50-65 % probe. Chọn **`FACE_MIN_FACE_PX=32`**. Camera nhìn xa (mặt thường < 32 px) cần hạ xuống 24 (loại 22 %, TAR 95 %) hoặc chấp nhận kết quả Unknown.
- **Độ nét (phương sai Laplacian)** không giúp: lọc ≥ 100 loại 16 % probe nhưng TAR không tăng (89.2 % → 87.9 %), lọc mạnh hơn còn làm tệ đi. Lý do: ảnh nhỏ bị nén JPEG có các khối 8×8 làm phương sai Laplacian cao giả, nên số đo này không phân biệt được mờ với nén. Tín hiệu có sẵn (`FACE_MIN_SHARPNESS`, mặc định **tắt**).
- **Góc mặt (yaw từ landmark)**: LFW gần như toàn mặt thẳng (phân vị 95 % của `|mũi − giữa hai mắt| / khoảng cách mắt` chỉ ~0.3), nên lọc không đổi TAR. Có sẵn `FACE_MAX_YAW` (mặc định **tắt**; ~0.5 ≈ nghiêng 45°). Tập đánh giá hiện tại không đủ mặt nghiêng để chứng minh lợi ích, cần đo lại với video thật có nhãn.

### Threshold mặc định

| Điểm làm việc (mean, mặt ≥ 32 px) | t | clean FAR / FRR | degraded + lọc FAR / FRR | degraded không lọc FAR / FRR |
|---|---|---|---|---|
| FAR ≤ 1 % | 0.28 | 0.95 % / 0.4 % | 0.79 % / 0.9 % | 0.60 % / 11.6 % |
| **FAR ≤ 0.1 %** | **0.37** | 0.09 % / 0.5 % | 0.06 % / 3.3 % | 0.04 % / 20.7 % |
| ngưỡng cũ 0.5 | 0.50 | 0.01 % / 2.9 % | (track-FRR 12.8 % sau voting) | 0 % / 42.4 % |

Quyết định: **`FACE_THRESHOLD=0.37`** (cho FAR ≤ 0.1 %/frame, thỏa luôn mục tiêu ≤ 1 %), thay vì 0.28 (đúng 1 %). Lý do: gọi nhầm người lạ thành người quen là lỗi đắt nhất của hệ thống cảnh báo xâm nhập, ảnh giả CCTV vẫn chưa bao phủ hết khác biệt miền (ánh sáng, chuyển động), và FAR tăng theo số người trong gallery (BUG-21; đo ở 30 người). Ngưỡng cũ 0.5 quá chặt: bỏ sót 3 % mặt sạch và 42 % mặt kiểu CCTV mà gần như không giảm thêm FAR.

Sau voting 2-trên-3 (`IdentityPolicy`, 3 ảnh khác nhau của một người = một track): tại t = 0.37 track-FAR 0 / 3 144 track người lạ (clean) và 0 / 2 261 (degraded + lọc 32 px), track-FRR 0.06 % và 0.4 %. Tại t = 0.28 track-FAR vẫn 0.25-0.4 %, tức voting chỉ giảm FAR ~3×, nên không nên dựa vào voting để hạ ngưỡng. Voting không cần sửa: không có dữ liệu cho thấy đổi 2/3 sẽ tốt hơn.

### Giới hạn

- LFW là ảnh báo chí, phần lớn mặt thẳng, ánh sáng tốt; "degraded" là mô phỏng (mờ + thu nhỏ + JPEG), chưa có chuyển động, ngược sáng, hồng ngoại, mặt bị che. FAR/FRR thật trên camera của bạn sẽ khác; nên đo lại bằng ảnh thật có nhãn nếu có thể.
- Ba ảnh enroll sạch cho mỗi người; ảnh enroll xấu (BUG-20) sẽ tệ hơn nhiều.
- Voting mô phỏng bằng các ảnh *độc lập* của cùng một người, trong khi các frame liền nhau của một track tương quan mạnh: lợi ích thật của voting nhỏ hơn số trên, và FAR một track có thể cao hơn nếu một khuôn mặt lạ giống người quen ở mọi frame.
- Chỉ đo gallery 30 người; FAR/ngưỡng phụ thuộc quy mô gallery (BUG-21). Dữ liệu cục bộ chỉ có 2 người / 8 ảnh nên chỉ để kiểm tra "chạy được".
- CPU, một cấu hình model (uniface RetinaFace mnet-v2 + ArcFace mnet); đổi model phải đo lại bằng `face_eval.py`.

### Quyền riêng tư

Ảnh và embedding khuôn mặt là dữ liệu sinh trắc, nhạy cảm. Repo này công khai: không commit ảnh mặt, tên người hay embedding (`storage/` bị git ignore); công cụ đánh giá chỉ tải dữ liệu công khai vào thư mục cache ngoài repo và chỉ in số tổng hợp cho dữ liệu cục bộ. Người dùng có quyền yêu cầu xoá: cần xoá cả ảnh trong `known_faces/<camera>/<người>/` lẫn `.npy` trong `known_face_embeddings/` và gallery đang chạy trong bộ nhớ. Hiện endpoint xoá ảnh để lại `.npy` cũ nên khuôn mặt đã xoá vẫn được nhận diện (**BUG-13**, chưa sửa); phải sửa BUG-13 trước khi cam kết "xoá theo yêu cầu". Cần thêm chính sách lưu trữ và sự đồng ý của người được enroll trước khi dùng thật.

### P3-1 — Detector runtime (2026-12-23)

Công cụ: `python tools/bench/model_bench.py --video Clients/storage/ronaldo_video_1.mp4 --frames 500 --bench-frames 64 --rounds 3` (model, 500 frame 640x360 trích đều từ 50 s đến 700 s của video mẫu, đo xen kẽ 3 vòng, mỗi vòng 64 frame cho từng (runtime, batch), latency p50/p95 gộp cả 3 vòng, throughput = median của 3 vòng; mỗi lần gọi gồm letterbox + inference + decode/NMS). Calibration INT8: 300 frame từ 700 s đến hết video (tách rời tập đánh giá).

- **Tải nền**: lúc đo, các agent khác (face eval, build, trình duyệt) giữ hệ thống ở 50-65 % CPU, nên số tuyệt đối dao động (xem các lượt lặp lại); thứ hạng giữa các runtime ổn định qua 3 vòng (xem cột throughput trong JSON: ORT 14.4-18.1, OpenVINO FP32 21.8-27.3, INT8 24.7-33.9 fps).
- **Độ chính xác là PROXY**: máy không có tập nhãn (dataset COCO của `ssd-pytorch` không có trên đĩa). Tham chiếu = `ultralytics-onnx` trên `best.onnx` (cái server chạy trước P3-1). P/R = precision/recall khớp IoU ≥ 0.5 với detection của tham chiếu ở ngưỡng confidence 0.15 (ngưỡng vận hành) và 0.4; AP50 = AP tại IoU 0.5 coi detection tham chiếu có conf ≥ 0.4 là "nhãn". Không phải mAP thật. 873 box tham chiếu trên 500 frame.
- Cột "Batch = per-frame": % frame mà kết quả khi chạy batch lớn nhất trùng (±2 px) kết quả chạy từng frame.

| Runtime / config | Input | Batch | Latency p50 / p95 per call (ms) | Per frame p50 (ms) | Throughput (fps, median of rounds) | P / R @0.15 (proxy) | P / R @0.4 | AP50 (proxy) | Batch = per-frame |
|---|---|---|---|---|---|---|---|---|---|
| ultralytics-onnx · best.onnx (batch 1) · status quo | 640 | 1 | 71.6 / 75.8 | 71.6 | 13.7 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| ultralytics-onnx · best_dynamic.onnx | - | - | N/A: AttributeError: 'AutoBackend' object has no attribute 'io' | | | | | | |
| onnxruntime FP32 · best.onnx (batch 1) | 640 | 1 | 67.6 / 73.0 | 67.6 | 14.5 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| onnxruntime FP32 · best_dynamic.onnx | 640 | 1 | 65.9 / 72.2 | 65.9 | 15.1 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | 100 |
|  |  | 4 | 275.5 / 308.0 | 68.9 | 14.4 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
|  |  | 8 | 551.3 / 605.8 | 68.9 | 14.7 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| onnxruntime FP32 · dynamic · 4 threads | 640 | 1 | 63.9 / 79.0 | 63.9 | 15.5 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | 100 |
|  |  | 4 | 266.2 / 359.4 | 66.5 | 14.5 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
|  |  | 8 | 534.7 / 1488.7 | 66.8 | 14.9 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| onnxruntime FP32 · dynamic · 6 threads | 640 | 1 | 70.0 / 153.8 | 70.0 | 14.2 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | 100 |
|  |  | 4 | 287.1 / 321.1 | 71.8 | 13.5 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
|  |  | 8 | 539.5 / 601.0 | 67.4 | 15.3 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| onnxruntime FP32 · dynamic · graph opt basic | 640 | 1 | 70.1 / 77.8 | 70.1 | 14.3 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| onnxruntime FP32 · dynamic · graph opt off | 640 | 1 | 69.8 / 77.4 | 69.8 | 14.2 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| OpenVINO FP32 · dynamic · LATENCY | 640 | 1 | 43.0 / 52.7 | 43.0 | 22.2 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | 100 |
|  |  | 4 | 175.1 / 219.3 | 43.8 | 22.2 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
|  |  | 8 | 338.8 / 377.3 | 42.3 | 23.4 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| OpenVINO FP32 · dynamic · THROUGHPUT | 640 | 1 | 50.5 / 60.7 | 50.5 | 19.8 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | 100 |
|  |  | 4 | 212.9 / 249.0 | 53.2 | 19.0 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
|  |  | 8 | 422.7 / 473.1 | 52.8 | 18.9 | 100.0 / 100.0 | 100.0 / 100.0 | 100.0 | - |
| OpenVINO INT8 (NNCF, performance preset) · LATENCY | 640 | 1 | 30.9 / 46.1 | 30.9 | 32.2 | 94.3 / 97.7 | 93.2 / 96.7 | 98.1 | 100 |
|  |  | 4 | 128.6 / 159.4 | 32.1 | 30.3 | 94.3 / 97.7 | 93.2 / 96.7 | 98.1 | - |
|  |  | 8 | 276.1 / 334.5 | 34.5 | 28.4 | 94.3 / 97.7 | 93.2 / 96.7 | 98.1 | - |
| OpenVINO INT8 (NNCF, DFL head kept FP32) · LATENCY | 640 | 1 | 30.8 / 45.6 | 30.8 | 32.4 | 94.8 / 97.7 | 93.4 / 96.7 | 98.0 | 100 |
|  |  | 4 | 125.0 / 161.1 | 31.3 | 31.9 | 94.8 / 97.7 | 93.4 / 96.7 | 98.0 | - |
|  |  | 8 | 273.7 / 335.6 | 34.2 | 29.1 | 94.8 / 97.7 | 93.4 / 96.7 | 98.0 | - |
| OpenVINO INT8 (NNCF, mixed preset) · LATENCY | 640 | 1 | 30.8 / 46.5 | 30.8 | 32.3 | 93.8 / 98.2 | 94.4 / 97.3 | 99.0 | 100 |
|  |  | 4 | 122.6 / 162.7 | 30.7 | 31.9 | 93.8 / 98.2 | 94.4 / 97.3 | 99.0 | - |
|  |  | 8 | 278.5 / 337.1 | 34.8 | 29.0 | 93.8 / 98.2 | 94.4 / 97.3 | 99.0 | - |
| TFLite FP32 · best_float32.tflite (XNNPACK) | 640 | 1 | 179.5 / 224.0 | 179.5 | 5.6 | 76.1 / 83.6 | 99.2 / 89.8 | 89.9 | - |
| TFLite INT8 · best_int8.tflite (320x320 export) | 320 | 1 | 31.3 / 40.6 | 31.3 | 32.1 | 98.1 / 83.5 | 99.6 / 89.8 | 89.8 | - |

| N/A | Lý do |
|---|---|
| ORT CUDA / TensorRT (FP16) | máy không có GPU NVIDIA / driver CUDA (`nvidia-smi` không tồn tại; ORT chỉ có `CPUExecutionProvider`). Khi có GPU: thêm backend trong `create_detector`, chạy lại `model_bench.py`. |
| `ultralytics-onnx` + `best_dynamic.onnx` | Ultralytics 8.3.200 lỗi `AttributeError: 'AutoBackend' object has no attribute 'io'` với model batch động; dùng backend `onnxruntime`/`openvino` cho model động. |
| TFLite FP32 / INT8 độ chính xác | file `.tflite` trong repo không phải cùng trọng số với `best.onnx` (OPS-10), nên P/R thấp ở FP32 không phải do lượng tử hoá; INT8 là bản 320x320. Chỉ có giá trị tham chiếu tốc độ. |
| OpenVINO trên GPU/NPU | máy AMD, không có thiết bị Intel (`Core().available_devices == ["CPU"]`). |

Đọc bảng:

- **OpenVINO FP32 ×1.67 so với status quo** (43.0 vs 71.6 ms ở batch 1) với kết quả giống hệt FP32 của ORT (P/R 100/100, 100 % trùng giữa batch và từng frame); **INT8 ×2.3** (30.9 ms) với AP50 proxy 98.0-99.0, precision 94-95 % / recall 97.7-98.2 % và IoU trung bình 0.94-0.98 (biến thể "đầu DFL giữ FP32" có IoU cao nhất, 0.977, nên là bản được commit). Mất độ chính xác tập trung ở độ tin cậy/ranh giới box, không làm mất người.
- **ORT trần chỉ nhanh hơn Ultralytics ~5 %**; số luồng (4/6/mặc định = 12) và mức tối ưu đồ thị (`all`/`basic`/`none`) nằm trong nhiễu đo (±5 %): ORT đã tối ưu sẵn graph của model này.
- **Batch trên CPU không làm nhanh hơn**: thời gian mỗi frame giữ nguyên khi tăng batch 1 → 8 (ORT 66 → 69 ms, OpenVINO FP32 43 → 42 ms, INT8 31 → 34 ms); lợi ích chỉ thấy ở server (xem dưới), và dự kiến trên GPU. THROUGHPUT hint của OpenVINO chậm hơn LATENCY (50.5 vs 43.0 ms) vì chỉ có một luồng yêu cầu.
- **TFLite** FP32 (XNNPACK, x86) 180 ms: chậm nhất; INT8 320x320 31 ms là bản cho thiết bị edge (ARM NEON), không cùng độ phân giải nên không so công bằng.
- Thời gian nạp model: ORT ~0.1 s; OpenVINO FP32 6 s (compile 8 cỡ batch trong bench; server chỉ compile 1..`INFERENCE_BATCH_SIZE`); INT8 18 s (idem).

**Trong server (`tools/bench/run_bench.py`, 60 s + warmup 10 s, face bật, gallery rỗng)**, backend `openvino` + `best_dynamic.onnx`, `INFERENCE_BATCH_SIZE=4`, so với P1-5 (`ultralytics-onnx` + `best.onnx`):

| Kịch bản | Backend | Pipeline FPS / cam | Inference p50 / p95 (ms) | CPU % | RAM (MB) | Độ trễ end-to-end p50 / p95 | Ghi chú |
|---|---|---|---|---|---|---|---|
| S3 (1 cam) | P1-5: ultralytics-onnx (số P1-5, bảng trên) | 15.0 | 88.1 / 141.1 | 812 | 456 | 100 / 162 ms | 1/859 rơi |
| S3 | **openvino FP32** (nền ~60 % CPU) | **15.0** | **43.8 / 70.6** | **198** | **287** | **54 / 64 ms** | batch 1 (1 camera), 0/859 rơi, face p50 nằm ngoài pipeline |
| S4 (4 cam) | P1-5: ultralytics-onnx (số P1-5) | 6.2 (tổng 24.8) | 78.0 / 116.9 | 1037 | 492 | 352 / 449 ms | 2017/3436 rơi |
| S4 | **openvino FP32, batch 4** (nền ~60 %) | **11.1 (tổng 44.3)** | 100.2 / 146.6 | 553 | 666 | 218 / 272 ms | batch trung bình 2.0; 895/3443 rơi |
| S4 | openvino FP32, batch 1 (cùng lượt) | 8.9 (tổng 35.4) | 59.0 / 74.9 | 533 | 331 | 260 / 342 ms | 1411/3440 rơi; wait p50 156 ms |
| S4 | ultralytics-onnx, batch 4 (lượt lại, nền ~25-95 %) | 5.1-5.7 (tổng 20.6-22.8) | 88.4-92.5 / 138.7-143.6 | 872-973 | 510 | 368-419 / 505-531 ms | 2262/3440 rơi |
| S4 | openvino FP32, batch 4 (lượt lại, nền ~25-95 %) | 8.1 | 129.4 / 199.2 | 512 | 654 | 275 / 396 ms | 1582/3440 rơi |
| S4 | openvino **INT8**, batch 4 (nền ~95 %, **máy bão hoà**) | 1.8 | 277.8 / 615.6 | 97 | 699 | 606 / 926 ms | không dùng được để so sánh: lượt này máy bị tranh chấp nặng (cả OpenVINO FP32 ở cùng lúc chỉ đạt 1.5) |
| S3 | openvino INT8 (nền ~60 %) | 14.9 | 46.6 / 138.0 | 206 | 325 | 53 / 162 ms | nền nhiễu, p95 cao |

- Kết luận ở server: cùng pipeline, OpenVINO cho **S3 CPU 812 → 198 %, RAM 456 → 287 MB** (OpenVINO dùng ít luồng hơn, không spin như ORT) và **S4 +30-80 % FPS mỗi camera** (6.2 → 8.1-11.1; lượt lặp lại dao động theo tải nền, ultralytics cùng lượt 5.1-5.7). Dưới tải nền rất cao (≥ 95 % CPU hệ thống), OpenVINO nhường nhiều CPU hơn ORT vì dùng ít luồng (S3: 13.0 vs 13.9 fps ở ~98 % tải nền), nên mặc định này tối ưu cho máy dành riêng cho server.
- Batch 4 > batch 1 trong server (S4: 11.1 vs 8.9 fps/camera) dù micro-benchmark không thấy lợi: một lần gọi gom việc của nhiều camera, giảm chuyển ngữ cảnh giữa scheduler/worker/face; `INFERENCE_BATCH_SIZE=4` giữ nguyên.
- Đo trên commit `89ed771` + thay đổi chưa commit của P3-1; mọi lượt chạy bằng bản server offline (`run_server_offline.py`), Supabase và thông báo bị stub.
