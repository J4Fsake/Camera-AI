# Quy trình chung cho mỗi phiên task

Mọi brief trong thư mục này đều giả định quy trình dưới đây. `/next-task` và `/task <ID>` sẽ yêu cầu đọc file này trước.

## 1. Chuẩn bị
1. Đọc `CLAUDE.md`, rồi đọc dòng của task trong `docs/PLAN.md` và các ID lỗi liên quan trong `docs/REVIEW.md`.
2. Kiểm tra phụ thuộc trong PLAN đã `DONE`. Nếu chưa, dừng lại và báo người dùng.
3. Chạy `git status`. Nếu working tree đang có thay đổi không thuộc task, hỏi người dùng trước khi tiếp tục.
4. Đổi trạng thái task sang `IN PROGRESS`.

## 2. Làm
- Đọc code thật trước khi sửa: brief viết theo commit `3505bde`, số dòng có thể đã lệch.
- Làm đúng phạm vi brief (mục **Ngoài phạm vi** là ranh giới). Thấy vấn đề khác thì ghi vào REVIEW.md với ID mới, không sửa luôn.
- Giữ phong cách code xung quanh. Thêm dependency mới thì cập nhật `CameraServer/requirements.txt` (sau P0-2) hoặc `package.json`.
- Thao tác khó đảo ngược (rewrite git history, force push, xoá dữ liệu, migration chạy trên Supabase thật, rotate secret) phải **hỏi người dùng trước**. Nếu chỉ người dùng làm được thì ghi rõ các bước để họ làm.

## 3. Kiểm chứng
- Chạy các bước trong mục **Kiểm chứng** của brief. Nếu không chạy được (thiếu model, camera, Supabase...), nói rõ đã bỏ qua bước nào và vì sao.
- Task hiệu năng: đo bằng `tools/bench` (có sau P0-6) và ghi trước/sau vào `docs/BENCHMARKS.md`.
- Sau P4-1: `pytest` và `npm run lint` phải pass.

## 4. Kết thúc phiên
1. Trong `docs/PLAN.md`: đổi trạng thái thành `DONE` và thêm một dòng Changelog (`YYYY-MM-DD · ID · thay đổi · số liệu`).
2. Trong `docs/REVIEW.md`: đổi các ID đã sửa thành `FIXED (<ID>)`.
3. Nếu kiến trúc, lệnh chạy hoặc hợp đồng API thay đổi, cập nhật `CLAUDE.md`.
4. Báo cáo ngắn bằng tiếng Việt: đã làm gì, đã kiểm chứng gì, còn gì dang dở, gợi ý task tiếp theo. Chỉ commit khi người dùng yêu cầu.
