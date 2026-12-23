"""P4-3: regenerate the charts of docs/BENCHMARKS.md ("Kết quả") from docs/bench-results/*.json.

    python tools/bench/make_charts.py            # writes docs/img/bench_*.png

Inputs (written by ``run_bench.py --json`` for legacy_ws and ``run_stack_bench.py --out`` for media_server;
names are the labels used in docs/bench-results/):
  legacy-S3, legacy-S4, legacy-S5-cams{1,2,4,8,16}, legacy-viewers-{5,10,20}
  stack-S3, stack-S4, stack-S5-cams{1,2,4,8,16}, stack-viewers-{5,10}, stack-S6, events-{legacy,stack}
The P0-6 baseline points are constants copied from docs/BENCHMARKS.md (commit e0a2df9).
Colours: slots 1-3 of the validated reference palette (blue, orange, aqua), text in neutral inks.
"""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "docs" / "bench-results"
IMG = REPO / "docs" / "img"

INK, INK2, GRID, SURFACE = "#191919", "#666666", "#e6e6e6", "#ffffff"
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
CAMS = [1, 2, 4, 8, 16]

# P0-6 baseline (docs/BENCHMARKS.md, "baseline (e0a2df9 + P0-6 instrumentation)")
BASE_FPS_PER_CAM = {1: 11.6, 4: 3.4}                 # S3, S4
BASE_E2E_MS_S3 = (94, 369)                            # p50 / p95 viewer-side latency of S3
BASE_CPU_VIEWERS = {0: 4, 1: 102, 5: 101}             # S0 / S1 / S2, AI off (cores %)

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
    "axes.edgecolor": GRID, "axes.labelcolor": INK2, "text.color": INK, "xtick.color": INK2, "ytick.color": INK2,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
    "axes.spines.top": False, "axes.spines.right": False, "font.size": 10, "axes.titlesize": 11,
    "axes.titleweight": "bold", "axes.titlelocation": "left", "lines.linewidth": 2, "lines.markersize": 8,
})


def load(name):
    p = RES / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def legacy_fps(n):
    r = load(f"legacy-S5-cams{n}")
    return None if r is None else r["fps_per_cam"]


def stack_fps(n):
    r = load(f"stack-S5-cams{n}")
    return None if r is None else r["fps_mean"]


def stack_skip2_fps(n):
    r = load(f"stack-S5skip2-cams{n}")
    return None if r is None else r["fps_mean"]


def label_end(ax, x, y, text, color, dy=0.0, dx=6):
    ax.annotate(text, (x, y), xytext=(dx, dy), textcoords="offset points", color=INK, fontsize=9, va="center",
                bbox={"boxstyle": "square,pad=0.1", "fc": SURFACE, "ec": "none"})


def fps_vs_cameras():
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4.2))
    series = (("legacy_ws (YOLO mỗi 2 frame)", ORANGE, legacy_fps, "o"),
              ("worker, YOLO mỗi frame", BLUE, stack_fps, "s"),
              ("worker, YOLO mỗi 2 frame", AQUA, stack_skip2_fps, "^"))
    for title, color, getter, marker in series:
        pts = [(n, getter(n)) for n in CAMS if getter(n) is not None]
        if not pts:
            continue
        xs, ys = zip(*pts)
        a.plot(xs, ys, color=color, marker=marker, mec=SURFACE, mew=2)
        b.plot(xs, [x * y for x, y in pts], color=color, marker=marker, mec=SURFACE, mew=2)
        label_end(a, xs[-1], ys[-1], title, color)
        label_end(b, xs[-1], xs[-1] * ys[-1], title, color)
    bx, by = zip(*sorted(BASE_FPS_PER_CAM.items()))
    a.plot(bx, by, color=INK2, marker="D", ls="none", mec=SURFACE, mew=2)
    b.plot(bx, [x * y for x, y in zip(bx, by)], color=INK2, marker="D", ls="none", mec=SURFACE, mew=2)
    label_end(a, bx[-1], by[-1], "baseline P0-6", INK2, dy=8)
    a.axhline(10, color=INK2, ls=(0, (4, 3)), lw=1)
    a.text(9.5, 10.4, "ngưỡng 10 fps", color=INK2, fontsize=9)
    for ax in (a, b):
        ax.set_xscale("log", base=2)
        ax.set_xticks(CAMS)
        ax.set_xticklabels([str(n) for n in CAMS])
        ax.set_xlim(0.85, 40)
        ax.set_xlabel("số camera (640x360, 15 fps, H.264 hoặc JPEG)")
        ax.set_ylim(bottom=0)
    a.set_ylabel("FPS xử lý mỗi camera")
    a.set_title("FPS mỗi camera theo số camera")
    b.set_ylabel("tổng FPS (frame/s toàn máy)")
    b.set_title("Tổng throughput của máy (1 detector dùng chung)")
    fig.tight_layout()
    fig.savefig(IMG / "bench_fps_vs_cameras.png", dpi=150)
    plt.close(fig)


def cpu_vs_viewers():
    xs = [0, 1, 5, 10, 20]
    legacy = {0: "legacy-S5-cams1", 1: "legacy-S3", 5: "legacy-viewers-5", 10: "legacy-viewers-10",
              20: "legacy-viewers-20"}
    # WebRTC viewers without a browser (whep_viewers.py): the Edge viewers of S3/S6 steal CPU from the worker
    stack = {0: "stack-S5-cams1", 1: "stack-viewers-1light", 5: "stack-viewers-5light",
             10: "stack-viewers-10light", 20: "stack-viewers-20light"}
    leg = {x: load(n)["cpu_mean"] for x, n in legacy.items() if load(n)}
    stk = {x: load(n)["stack_cpu_pct"] for x, n in stack.items() if load(n)}
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4.2))
    for data, color, name, marker in ((leg, ORANGE, "MJPEG, legacy_ws", "o"), (stk, BLUE, "WebRTC, media_server", "s")):
        if not data:
            continue
        px = sorted(data)
        a.plot(px, [data[x] for x in px], color=color, marker=marker, mec=SURFACE, mew=2)
        label_end(a, px[-1], data[px[-1]], name, color)
        if 0 in data:
            b.plot(px, [data[x] - data[0] for x in px], color=color, marker=marker, mec=SURFACE, mew=2)
            label_end(b, px[-1], data[px[-1]] - data[0], name, color)
    for ax in (a, b):
        ax.set_xticks(xs)
        ax.set_xlim(-0.5, 27)
        ax.set_xlabel("số viewer cùng xem 1 camera")
    a.set_ylabel("CPU phía server (% của 1 nhân; máy có 1200)")
    a.set_title("Tổng CPU server (gồm AI), 1 camera")
    b.set_ylabel("CPU tăng thêm so với 0 viewer")
    b.set_title("Chi phí biên của viewer")
    b.axhline(0, color=INK2, lw=1)
    fig.tight_layout()
    fig.savefig(IMG / "bench_cpu_vs_viewers.png", dpi=150)
    plt.close(fig)


def latency():
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4.2), gridspec_kw={"width_ratios": [1.1, 1]})
    rows = [("baseline P0-6\nMJPEG, e2e", BASE_E2E_MS_S3[0], BASE_E2E_MS_S3[1], INK2)]
    ls3 = load("legacy-S3")
    if ls3 and ls3.get("latency_p50_ms") is not None:
        rows.append(("legacy_ws nay\nMJPEG, e2e", ls3["latency_p50_ms"], ls3["latency_p95_ms"], ORANGE))
    em = load("legacy-edge-mjpeg-1")
    if em:
        rows.append(("legacy_ws nay\nMJPEG, glass-to-glass (Edge)", em["latency_ms"]["p50"], em["latency_ms"]["p95"],
                     ORANGE))
    ss3 = load("stack-S3")
    if ss3 and ss3.get("viewers"):
        v = ss3["viewers"]
        rows.append(("media_server\nWebRTC, glass-to-glass", v["glass_p50_ms"], v["glass_p95_ms"], BLUE))
    for i, (name, p50, p95, color) in enumerate(rows):
        a.barh(i, p95, color=color, alpha=0.35, height=0.55)
        a.barh(i, p50, color=color, height=0.55)
        a.text(p95 + 6, i, f"p50 {p50:.0f} / p95 {p95:.0f} ms", va="center", fontsize=9, color=INK)
    a.set_yticks(range(len(rows)))
    a.set_yticklabels([r[0] for r in rows])
    a.invert_yaxis()
    a.set_xlim(0, max(r[2] for r in rows) * 1.55)
    a.set_xlabel("ms (đậm = p50, nhạt = p95), 1 camera, 1 viewer, AI bật")
    a.set_title("Độ trễ tới người xem")
    a.grid(axis="y", visible=False)

    pts = []
    for n, name in ((1, "stack-S3"), (5, "stack-viewers-5"), (10, "stack-viewers-10"), (20, "stack-S6")):
        r = load(name)
        if r and r.get("viewers"):
            pts.append((n, r["viewers"]["glass_p50_ms"], r["viewers"]["glass_p95_ms"]))
    if pts:
        xs, p50, p95 = zip(*pts)
        b.plot(xs, p50, color=BLUE, marker="s", mec=SURFACE, mew=2)
        b.plot(xs, p95, color=BLUE, marker="s", mec=SURFACE, mew=2, alpha=0.45)
        label_end(b, xs[-1], p50[-1], "p50 (20 Edge: máy quá tải)", BLUE, dy=-8)
        label_end(b, xs[-1], p95[-1], "p95", BLUE, dy=4)
    s6 = load("stack-S6light")
    if s6 and s6.get("viewers"):
        v = s6["viewers"]
        b.plot([20], [v["glass_p50_ms"]], color=AQUA, marker="o", ls="none", mec=SURFACE, mew=2)
        b.plot([20], [v["glass_p95_ms"]], color=AQUA, marker="o", ls="none", mec=SURFACE, mew=2, alpha=0.5)
        label_end(b, 20, v["glass_p50_ms"], "1 Edge + 19 aiortc", AQUA, dy=-8)
    b.set_xticks([1, 5, 10, 20])
    b.set_xlim(0, 24)
    b.set_ylim(bottom=0)
    b.set_xlabel("số viewer WebRTC (Edge headless cùng máy)")
    b.set_ylabel("glass-to-glass (ms)")
    b.set_title("WebRTC theo số viewer")
    fig.tight_layout()
    fig.savefig(IMG / "bench_latency.png", dpi=150)
    plt.close(fig)


def event_latency():
    rows = []
    for name, label, color in (("events-legacy", "legacy_ws\n(gửi trong tiến trình API)", ORANGE),
                               ("events-stack", "media_server\n(worker → Redis → event consumer)", BLUE)):
        r = load(name)
        if r and r.get("started_to_last_send_s", {}).get("p50") is not None:
            rows.append((label, r["started_to_last_send_s"], r["events_with_sends"], color))
    if not rows:
        return
    fig, ax = plt.subplots(figsize=(8.5, 3.2))
    for i, (label, s, n, color) in enumerate(rows):
        ax.barh(i, s["p95"], color=color, alpha=0.35, height=0.5)
        ax.barh(i, s["p50"], color=color, height=0.5)
        ax.text(s["p95"] + 0.03, i, f"p50 {s['p50']:.2f} / p95 {s['p95']:.2f} s (n={n})", va="center", fontsize=9)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([r[0] for r in rows])
    ax.invert_yaxis()
    ax.axvline(2.0, color=INK2, ls=(0, (4, 3)), lw=1)
    ax.text(2.03, 0.5, "thời gian giữ 2 s", color=INK2, fontsize=9)
    ax.set_xlim(0, max(r[1]["p95"] for r in rows) * 1.6)
    ax.set_xlabel("giây từ events.started_at tới khi nhà cung cấp nhận tin (stub), 4 camera")
    ax.set_title("Độ trễ từ sự kiện xâm nhập tới thông báo")
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(IMG / "bench_event_latency.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    IMG.mkdir(parents=True, exist_ok=True)
    for fn in (fps_vs_cameras, cpu_vs_viewers, latency, event_latency):
        fn()
        print("ok", fn.__name__)
