# Benchmarks

Số liệu đo bằng `tools/bench` (tạo ở P0-6). Mọi số liệu phải ghi kèm máy đo (CPU/GPU/RAM), commit, kịch bản (số camera, số viewer, độ phân giải, bật hay tắt AI) và thời lượng đo.

## Môi trường đo

| Mục | Giá trị |
|---|---|
| Máy | _(điền ở P0-6)_ |
| OS / Python | |
| Video nguồn | |

## Kết quả

| Ngày | Commit / Task | Kịch bản | Pipeline FPS / cam | Inference p50 / p95 (ms) | CPU % | RAM (MB) | Băng thông vào / cam | Độ trễ end-to-end | Ghi chú |
|---|---|---|---|---|---|---|---|---|---|
| | baseline | | | | | | | | |

## Kịch bản chuẩn

- **S1** — 1 camera, 1 viewer, AI tắt
- **S2** — 1 camera, 5 viewer, AI tắt (lộ rõ PERF-1)
- **S3** — 1 camera, 1 viewer, detection + face bật
- **S4** — 4 camera, 2 viewer mỗi camera, detection + face bật
