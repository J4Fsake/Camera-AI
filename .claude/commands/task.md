---
description: Thực hiện một task cụ thể trong docs/PLAN.md, ví dụ /task P1-3
argument-hint: <TASK-ID> [ghi chú]
---

Task được yêu cầu: $ARGUMENTS

1. Đọc `docs/prompts/README.md` (quy trình chung), `docs/PLAN.md`, và brief `docs/prompts/<TASK-ID>.md` (TASK-ID là từ đầu tiên của tham số ở trên).
2. Nếu phụ thuộc của task chưa `DONE`, báo người dùng và hỏi có muốn làm tiếp không trước khi bắt đầu.
3. Thực hiện task theo quy trình chung. Phần còn lại của tham số (nếu có) là ghi chú hoặc ràng buộc thêm của người dùng.
