---
description: Chọn task TODO kế tiếp trong docs/PLAN.md (đã đủ phụ thuộc) và thực hiện nó
---

1. Đọc `docs/prompts/README.md` (quy trình chung) và `docs/PLAN.md`.
2. Chọn task đầu tiên theo thứ tự bảng có trạng thái `TODO` hoặc `IN PROGRESS` mà mọi phụ thuộc đều `DONE`. Nếu có task `IN PROGRESS` thì ưu tiên làm tiếp task đó.
3. Báo người dùng một dòng: "Task tiếp theo: <ID> — <tên>". Sau đó đọc `docs/prompts/<ID>.md` và thực hiện đúng quy trình.
4. Chỉ làm một task trong phiên này.

Ghi chú thêm của người dùng (nếu có): $ARGUMENTS
