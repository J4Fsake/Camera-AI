# ADR 0010 — Backpressure kiểu "latest-frame, drop-oldest": thà bỏ frame cũ còn hơn xếp hàng

- **Trạng thái:** Chấp nhận (áp dụng dần từ P1-1 đến P2-4, ghi lại ở P4-4, 2026-12-23)
- **Bối cảnh:** Đây là hệ thống thời gian thực: một cảnh báo xâm nhập dựa trên frame của 5 giây trước ít giá trị hơn một cảnh báo dựa trên frame hiện tại. Camera luôn gửi 15 fps, trong khi detector (CPU) chỉ làm được ~21 lần/s cho **tất cả** camera cộng lại (S5). Mọi hàng đợi không giới hạn giữa hai tầng sẽ phình tới khi hết RAM hoặc độ trễ tăng vô hạn. Baseline: ở S4 (4 camera) 73 % frame bị bỏ nhưng độ trễ p95 vẫn 2.4 s vì frame bỏ là frame ngẫu nhiên chứ không phải frame cũ.
- **Quyết định:** mỗi chỗ có hai tốc độ khác nhau đều dùng hàng đợi **nhỏ, giới hạn, và khi đầy thì bỏ cái cũ giữ cái mới**, có metric đếm:
  | Chỗ | Cơ chế | Metric |
  |---|---|---|
  | WS ingest legacy → worker | `in_queue(maxsize=2)`, bỏ cũ; chỉ decode frame được giữ | `camera_frames_dropped_total{stage}` |
  | RTSP → pipeline (worker) | một luồng đọc, chỉ giữ frame mới nhất | `stage="source_replaced"` |
  | Pipeline → detector | `InferenceEngine.submit`: mỗi camera có tối đa một yêu cầu chờ, yêu cầu mới thay yêu cầu cũ (giữ vị trí trong hàng) | `inference_replaced_total{camera}` |
  | Detector → viewer MJPEG | `FrameHub`: một frame mới nhất, viewer chậm bỏ frame | - |
  | Pipeline → Redis | buffer 512, đầy thì bỏ cũ | `redis_publish_dropped_total` |
  | Redis → overlay WS | hộp thư một ô; trễ ≥ 50 entry thì nhảy tới entry mới nhất | `detections_ws_skipped_total` |
  | Pipeline → ghi hình / face / event | hàng đợi giới hạn, đầy thì bỏ bản mới (không được chặn pipeline) | `record_queue`, `face_dropped_total`, `events_dropped_total` |
  Quy tắc ngược lại cho thứ không được mất: **events** không đi qua đường drop này mà qua Redis Streams có ACK và DLQ (ADR 0005, 0008).
- **Phương án đã cân nhắc:**
  - *Hàng đợi lớn, xử lý hết.* Độ trễ tăng không giới hạn khi tải vượt công suất (baseline: p95 2.4 s ở S4). Không có lợi cho một hệ thống phát hiện thời gian thực.
  - *Chặn producer (backpressure cứng).* Camera RTSP/WebRTC không chờ được; chặn đọc làm đầy buffer của MediaMTX hoặc làm đứt kết nối.
  - *Sample đều (mỗi frame thứ N).* Có (`FRAME_SKIP`, `WORKER_FRAME_SKIP`) nhưng là núm điều chỉnh tải, không thay được cơ chế bảo vệ khi tải vượt.
- **Hệ quả:**
  - Độ trễ có biên: S5 cho thấy khi thêm camera, FPS mỗi camera giảm (14.9 → 10.2 → 5.2 → 2.4 → 1.0 fps ở 1/2/4/8/16 camera) nhưng frame được xử lý luôn là frame mới; thời gian chờ trong engine p50 19 → 648 ms (2 → 16 camera) chứ không tăng vô hạn. Bộ nhớ không đổi theo tải (RAM stack 771 → 1004 MB từ 1 tới 16 camera).
  - Cái giá là **phát hiện thưa hơn** khi quá tải, nên hệ thống nói rõ giới hạn: 2 camera ở ≥ 10 fps (YOLO mỗi frame), 4 camera (mỗi 2 frame) trên laptop đo.
  - Tracker và `IntrusionManager` chỉ bước trên frame có kết quả detector (`detect=1`), nên không "già đi" nhầm khi frame bị bỏ.
  - Quan sát được: mọi chỗ bỏ frame đều có metric và panel Grafana (`docs/BENCHMARKS.md`, "Nút thắt hiện tại" dùng chúng để chỉ ra detector là nút thắt).
- **Khi nào xem lại:** khi có một loại dữ liệu mà mất frame là không chấp nhận (ví dụ phân tích cả đoạn video): thêm đường xử lý theo lô ngoài thời gian thực, không đổi đường này.
