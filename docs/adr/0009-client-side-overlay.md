# ADR 0009 — Overlay vẽ ở trình duyệt, không vẽ lên video

- **Trạng thái:** Chấp nhận (quyết định ở P2-4, ghi lại ở P4-4, 2026-12-23)
- **Bối cảnh:** Ở legacy_ws, server vẽ box, nhãn, vùng cấm và FPS lên frame rồi mới encode JPEG: người xem và bản ghi cùng thấy một hình. Hệ quả: (1) video phải đi qua API (decode → vẽ → encode) nên không thể dùng đường H.264 thẳng từ camera tới trình duyệt; (2) bản ghi từng chứa box (BUG-8, đã sửa ở P1-6 bằng cách ghi frame gốc); (3) mọi người xem thấy cùng một thứ, không bật/tắt được; (4) chi phí vẽ + encode tính theo từng frame của AI.
- **Quyết định:** video đi thẳng MediaMTX → trình duyệt (WebRTC/LL-HLS), không bao giờ bị sửa. Kết quả AI đi đường riêng: worker `XADD detections:<camera_id>` (toạ độ chuẩn hoá 0-1, nhãn, danh tính, vùng) → API `WS /ws/detections/{id}?token=` (kiểm stream token **trước** `accept`, mỗi kết nối một con trỏ `XREAD`, hộp thư một ô, ADR 0010) → trình duyệt vẽ lên `<canvas>` phủ lên `<video>` (`lib/overlay.ts`, ánh xạ qua hình chữ nhật `object-fit: contain` ở `devicePixelRatio`, vẽ lại ở mỗi `requestVideoFrameCallback`). Vùng cấm lấy từ Supabase và vẽ ở client. Có công tắc, badge (transport, detections/s, độ trễ) và ô "bù trễ" 0-800 ms.
- **Phương án đã cân nhắc:**
  - *Giữ vẽ ở server.* Đơn giản (không lệch giữa hình và box) nhưng ép mọi hình đi qua API và encode lại, đúng thứ ADR 0007 muốn bỏ.
  - *Nhúng box vào luồng (SEI NAL, timed metadata, WebVTT).* Đồng bộ chính xác theo frame nhưng WebRTC/MediaMTX không có đường đưa metadata theo frame tới `<video>` một cách đơn giản, và cần mã hoá lại phía camera hoặc relay.
  - *Vẽ lên video ở worker rồi publish thêm một path "annotated".* Tốn thêm decode + encode H.264 cho mỗi camera trong lúc detector đã là nút thắt (~21 phát hiện/s).
- **Hệ quả:**
  - Video không phụ thuộc AI: tắt worker giữa lượt đo, video vẫn 15 fps, overlay dừng và badge chuyển "AI: không có dữ liệu" (P2-4). Bản ghi và hình trực tiếp luôn là hình gốc.
  - Chi phí AI không cộng theo số viewer (CPU worker 336 → 449 % khi viewer 0 → 20 là do tranh CPU với client giả lập cùng máy, không phải chi phí viewer). Chi phí của overlay là relay ở API: ~1.4-1.6 % một nhân mỗi viewer (PERF-11).
  - **Đánh đổi chính: không khớp chính xác theo frame.** WebRTC không cho thời điểm chụp của từng frame, nên client vẽ tin nhắn mới nhất đã tới ít nhất "bù trễ" ms trước. Đo: box tới trình duyệt chậm hơn hình ~13 ms (p50) ở WebRTC nên bù trễ mặc định 0; với LL-HLS hình trễ ~0.9 s nên box chạy trước hình (cần ~800 ms). Tin nhắn cũ hơn 1.5 s không được vẽ.
  - Phải lo thêm phần front-end (WS reconnect 1-15 s, canvas, thay đổi kích thước) và kiểm quyền cho một websocket thứ hai.
- **Khi nào xem lại:** cần box khớp tuyệt đối từng frame (ví dụ xuất video có chú thích): khi đó đưa PTS vào metadata theo luồng hoặc vẽ ở server cho bản xuất.
