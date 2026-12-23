# Architecture Decision Records

Mỗi ADR ghi một quyết định kiến trúc: bối cảnh, quyết định, phương án đã loại, hệ quả (kèm số đo khi có) và khi nào nên xem lại. Số liệu lấy từ `docs/BENCHMARKS.md` (máy đo: laptop Ryzen 5 5500U, CPU only). ADR đã hiện thực không bị sửa lại khi code đổi, trừ khi sai sự thật; quyết định mới thì thêm ADR mới.

| # | Quyết định | Task |
|---|---|---|
| [0001](0001-face-gallery-no-faiss.md) | Gallery khuôn mặt là ma trận brute-force, chưa dùng FAISS | P1-4 |
| [0002](0002-shared-volume-for-snapshots.md) | Snapshot sự kiện và gallery khuôn mặt: volume dùng chung, chưa dùng MinIO | P2-2 |
| [0003](0003-detector-runtime.md) | Runtime detector: OpenVINO FP32 mặc định, INT8 tuỳ chọn | P3-1 |
| [0004](0004-api-base-url.md) | Một biến `VITE_API_BASE_URL` cho địa chỉ server, không phải cột theo camera | P2-5 |
| [0005](0005-event-consumer-delivery-semantics.md) | Event consumer: at-least-once, thông báo idempotent, không giữ thứ tự theo camera | P2-3 |
| [0006](0006-nl-event-search.md) | Tìm sự kiện bằng ngôn ngữ tự nhiên: mô tả ảnh bất đồng bộ, filter có cấu trúc, full-text | P5-1 |
| [0007](0007-mediamtx-instead-of-custom-streaming.md) | MediaMTX thay vì tự stream JPEG qua WebSocket/MJPEG | P2-1 |
| [0008](0008-redis-streams-for-messaging.md) | Redis Streams thay vì Kafka, RabbitMQ hay hàng đợi trong RAM | P2-2, P2-3 |
| [0009](0009-client-side-overlay.md) | Overlay vẽ ở trình duyệt, không vẽ lên video | P2-4 |
| [0010](0010-latest-frame-backpressure.md) | Backpressure "latest-frame, drop-oldest" | P1-1 … P2-4 |
| [0011](0011-three-token-auth-model.md) | Xác thực ba loại: JWT người dùng, device token, stream token | P0-4 |
| [0012](0012-bytetrack-instead-of-deepsort.md) | ByteTrack thay vì DeepSORT | P1-3 |

Mẫu: `Trạng thái` · `Bối cảnh` · `Quyết định` · `Phương án đã cân nhắc` · `Hệ quả` · `Khi nào xem lại`. Trước khi đặt số cho ADR mới, xem số lớn nhất trong thư mục này trên `origin/main`.
