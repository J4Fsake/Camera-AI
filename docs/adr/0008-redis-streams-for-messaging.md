# ADR 0008 — Redis Streams cho detections và events, không dùng Kafka, RabbitMQ hay hàng đợi trong RAM

- **Trạng thái:** Chấp nhận (quyết định ở P2-2/P2-3, ghi lại ở P4-4, 2026-12-23)
- **Bối cảnh:** Khi AI tách ra worker (P2-2), cần hai kênh: (1) **detections**: kết quả mỗi frame (box, nhãn, vùng) để API chuyển cho trình duyệt vẽ overlay: lượng lớn (~15 entry/s mỗi camera), chỉ giá trị trong vài trăm ms, mất vài entry không sao; (2) **events**: sự kiện xâm nhập cần lưu và thông báo: lượng nhỏ, **không được mất**, cần retry và không gửi trùng (ADR 0005). Thêm một kênh điều khiển API → worker (cập nhật vùng cấm, gallery, bật/tắt tính năng).
- **Quyết định:** một Redis (`redis:8.10.2-alpine`, AOF bật) với:
  - stream `detections:<camera_id>` (`XADD MAXLEN ~ 500`): người đọc dùng `XREAD` theo con trỏ riêng và luôn nhảy tới entry mới nhất (ADR 0010);
  - stream `events` (`MAXLEN ~ 10000`) + consumer group `notifier`: `XREADGROUP`, `XACK` sau khi xử lý xong, `XAUTOCLAIM` nhận lại entry của consumer đã chết, quá 5 lần giao thì chuyển sang stream `events:dlq` (ADR 0005);
  - pub/sub `control` (không cần lưu: sau mỗi lần subscribe lại worker đọc lại trạng thái từ DB, `resync`).
- **Phương án đã cân nhắc:**
  - *Hàng đợi trong RAM (`queue.Queue` trong một process).* Là thiết kế của legacy_ws. Không vượt được ranh giới process (API ↔ worker ↔ consumer), mất sạch khi process chết (mất cảnh báo đang chờ), không có consumer group nên không scale consumer.
  - *Kafka.* Đúng công cụ cho hàng triệu message/s, giữ log lâu, replay nhiều nhóm đọc; quá nặng cho tải này (đo: tối đa vài chục entry/s tổng) và đòi hỏi vận hành cụm (KRaft, partition, offset). Ở quy mô một máy không có lợi ích tương xứng.
  - *RabbitMQ.* Hợp với "task queue" (ack, retry, DLX). Nhưng detections là dòng dữ liệu có "con trỏ" cho nhiều người đọc độc lập (mỗi viewer một con trỏ), điều Streams làm tự nhiên còn RabbitMQ thì cần một queue riêng cho mỗi viewer. Phải chạy thêm một broker chỉ cho events.
  - *Postgres/Supabase làm hàng đợi (bảng + `SKIP LOCKED`).* Có thể cho events, nhưng detections 15 entry/s mỗi camera sẽ làm DB điều khiển nặng, và Supabase là dịch vụ ngoài (mất mạng thì mất luôn đường cảnh báo).
- **Hệ quả:**
  - Một dịch vụ cho cả ba việc (stream, consumer group, pub/sub), một image nhỏ, `redis-cli` đủ để gỡ lỗi (`XPENDING`, `XRANGE events:dlq`).
  - Độ bền phụ thuộc cấu hình: AOF bật (`--appendonly yes`) để entry chưa ACK và DLQ sống qua restart; chỉ một nút Redis, không có replica (điểm lỗi đơn). Redis chết thì worker/consumer lùi lại và thử lại (0.5-10 s), overlay báo `redis:false`, video vẫn chạy.
  - Kiểm chứng (P2-3): 2 × 300 sự kiện với mỗi lượt 4 lần kill -9 consumer → 600/600 lần gửi, 0 mất, 0 trùng; 3 consumer + 3 lần kill → 600/600; Telegram luôn 401 → 20/20 entry vào DLQ sau 3 lần giao mà kênh Gmail vẫn gửi đúng 1 lần.
  - Giới hạn: không có thứ tự theo camera (ADR 0005), không partition; stream bị cắt theo `MAXLEN ~` nên consumer ngừng quá lâu có thể mất entry cũ (metric `event_consumer_messages_total{outcome="trimmed"}`).
- **Khi nào xem lại:** cần replay lịch sử dài, nhiều nhóm tiêu thụ độc lập, hoặc thông lượng vượt một nút Redis (khi đó Kafka hoặc Redis Cluster). Một nút Redis không đủ bền → Sentinel/replica.
