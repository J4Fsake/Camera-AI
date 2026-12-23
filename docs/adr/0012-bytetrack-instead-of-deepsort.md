# ADR 0012 — ByteTrack thay vì DeepSORT cho tracker

- **Trạng thái:** Chấp nhận (quyết định ở P1-3, ghi lại ở P4-4, 2026-12-23)
- **Bối cảnh:** Tracker gán ID ổn định cho người qua các frame để (1) đếm một người vào vùng cấm một lần (`IntrusionManager`), (2) nhận diện mặt theo track (bỏ phiếu 2/3 kết quả, ADR 0001 nói về gallery). DeepSORT (bản ban đầu) có bộ trích đặc trưng ngoại hình (MobileNet) chạy mỗi frame kể cả khi YOLO bị `frame_skip`, nhận detection cũ trên 4/5 frame nên box bị dính ở vị trí cũ, và không "già đi" khi không có detection (BUG-3, PERF-6). Detector chỉ có một lớp (`person`) với camera cố định.
- **Quyết định:** dùng ByteTrack của `supervision==0.27.0.post2` sau một interface nhỏ (`app/ai/trackers/bytetrack_tracker.py`: `update(dets) -> list[Track]`, `reset()`, một tracker mỗi camera, không phụ thuộc detector). ByteTrack chỉ dùng hộp + độ tin cậy (Kalman + IoU, ghép hai tầng theo ngưỡng score), **không có mạng đặc trưng ngoại hình**. Tracker chỉ được bước ở frame có detection (kể cả khi 0 detection); frame bị bỏ vẽ lại track cuối; `lost_track_buffer` tính theo số lần cập nhật (≈ 2 s).
- **Phương án đã cân nhắc:**
  - *Giữ DeepSORT.* Có re-identification bằng ngoại hình nên phục hồi ID tốt hơn sau che khuất dài, nhưng tốn một mạng CNN mỗi frame và bộ nhớ (~300 MB RSS) chỉ để phục vụ việc đó; ID đổi cũng không còn gây spam vì chống trùng cảnh báo theo (camera, vùng, danh tính) chứ không theo `track_id` (P1-7).
  - *BoT-SORT, StrongSORT, OC-SORT.* Thêm ReID hoặc bù chuyển động camera; camera giám sát cố định không cần bù, còn ReID quay lại chi phí của DeepSORT. Không đo so sánh trên dữ liệu thật.
- **Hệ quả (đo A/B S3 liền nhau, P1-3):**
  - FPS **11.4 → 14.2**, frame rơi **22 % → 5 %**, track p95 **117 → 2 ms**, RSS **882 → 576 MB**, độ trễ p95 382 → 260 ms; đồng thời YOLO chạy mỗi 2 frame thay vì 5 (`FRAME_SKIP`=2, p50 73 → 89 ms vì CPU bận hơn).
  - Phục hồi ID sau che khuất lâu kém hơn DeepSORT (chưa có số đo độ chính xác tracking: không có tập nhãn MOT). Hệ quả thực tế: người bị che > ~2 s có thể nhận ID mới; chống trùng cảnh báo theo danh tính/vùng và cooldown 30 s giảm tác hại, nhưng hai người lạ khác nhau trong cùng vùng chỉ cho một cảnh báo trong cooldown (đã chấp nhận).
  - ByteTrack đánh lại ID từ 1 sau `reset()` (BUG-16, đã xử lý bằng cách reset cả `IntrusionManager`).
- **Khi nào xem lại:** camera di động hoặc cảnh đông đúc, nhiều che khuất, hoặc cần đếm/nhận người xuyên camera; khi đó đo MOTA/IDF1 trên một tập có nhãn rồi thử BoT-SORT hoặc ReID nhẹ.
