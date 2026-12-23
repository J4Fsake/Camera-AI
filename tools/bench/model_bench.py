"""Benchmark the person-detector runtimes on the same real frames (P3-1).

For every runtime/config it measures, interleaved over several rounds (other processes share the
CPU, so one round is never trusted alone):

* latency of one ``detect_batch`` call (letterbox + inference + decode/NMS) at batch 1/4/8, p50/p95,
  and throughput in frames/s;
* accuracy against the reference runtime (``ultralytics-onnx`` on ``best.onnx`` = what the server ran
  before P3-1). There is no labelled dataset on the dev machine, so this is a PROXY: IoU-matched
  precision/recall/F1 against the reference's detections, and an "AP50" computed with the reference's
  confident detections (>= 0.4) as pseudo ground truth.

    python tools/bench/model_bench.py --video Clients/storage/ronaldo_video_1.mp4
    python tools/bench/model_bench.py --video clip.mp4 --only ort-dyn,ov-fp32 --rounds 1   # quick

Prints a markdown table (paste into docs/BENCHMARKS.md) and writes JSON with ``--json``.
"""
from __future__ import annotations

import argparse
import gc
import json
import platform
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "CameraServer"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from quantize_openvino import quantize, read_frames  # noqa: E402

MODELS = REPO / "CameraServer" / "app" / "models" / "Yolo"
STATIC = MODELS / "best.onnx"
DYNAMIC = MODELS / "best_dynamic.onnx"
REFERENCE = "ultralytics"


# ------------------------------------------------------------------ configs
@dataclass
class Config:
    key: str
    label: str
    build: object  # callable(workdir, max_batch) -> detector
    batches: tuple = (1, 4, 8)
    note: str = ""
    result: dict = field(default_factory=dict)


def _yolo(path):
    from app.ai.detectors.yolo_detector import Yolo_Detect
    return lambda wd, mb: Yolo_Detect(str(path), batch_size=mb, warmup=True)


def _ort(path, **kw):
    from app.ai.detectors.runtimes import OrtDetector
    return lambda wd, mb: OrtDetector(path, batch_size=mb, warmup=True, **kw)


def _ov(path_or_fn, **kw):
    from app.ai.detectors.runtimes import OpenVinoDetector

    def build(wd, mb):
        path = path_or_fn(wd) if callable(path_or_fn) else path_or_fn
        return OpenVinoDetector(path, batch_size=mb, warmup=True, **kw)
    return build


def _tflite(name):
    from app.ai.detectors.runtimes import TfliteDetector
    return lambda wd, mb: TfliteDetector(MODELS / name, warmup=True)


def build_configs(workdir: Path, video: str) -> list[Config]:
    def int8(variant):
        def path(wd):
            out = wd / f"int8_{variant}" / "best_int8.xml"
            if not out.exists():
                calib_frames = read_frames(video, 300, 700, None)  # INT8 calibration: 700 s .. end (disjoint from eval)
                quantize(str(DYNAMIC), calib_frames, str(out), keep_head_fp32=(variant == "headfp32"),
                         preset="mixed" if variant == "mixed" else "performance")
            return str(out)
        return path

    return [
        Config("ultralytics", "ultralytics-onnx · best.onnx (batch 1) · status quo", _yolo(STATIC), (1,)),
        Config("ultralytics-dyn", "ultralytics-onnx · best_dynamic.onnx", _yolo(DYNAMIC)),
        Config("ort-static", "onnxruntime FP32 · best.onnx (batch 1)", _ort(STATIC), (1,)),
        Config("ort-dyn", "onnxruntime FP32 · best_dynamic.onnx", _ort(DYNAMIC)),
        Config("ort-dyn-t4", "onnxruntime FP32 · dynamic · 4 threads", _ort(DYNAMIC, threads=4)),
        Config("ort-dyn-t6", "onnxruntime FP32 · dynamic · 6 threads", _ort(DYNAMIC, threads=6)),
        Config("ort-dyn-basic", "onnxruntime FP32 · dynamic · graph opt basic", _ort(DYNAMIC, graph_optimization="basic"), (1,)),
        Config("ort-dyn-noopt", "onnxruntime FP32 · dynamic · graph opt off", _ort(DYNAMIC, graph_optimization="none"), (1,)),
        Config("ov-fp32", "OpenVINO FP32 · dynamic · LATENCY", _ov(DYNAMIC)),
        Config("ov-fp32-tp", "OpenVINO FP32 · dynamic · THROUGHPUT", _ov(DYNAMIC, hint="THROUGHPUT")),
        Config("ov-int8", "OpenVINO INT8 (NNCF, performance preset) · LATENCY", _ov(int8("default"))),
        Config("ov-int8-head", "OpenVINO INT8 (NNCF, DFL head kept FP32) · LATENCY", _ov(int8("headfp32"))),
        Config("ov-int8-mixed", "OpenVINO INT8 (NNCF, mixed preset) · LATENCY", _ov(int8("mixed"))),
        Config("tflite-fp32", "TFLite FP32 · best_float32.tflite (XNNPACK)", _tflite("best_float32.tflite"), (1,)),
        Config("tflite-int8", "TFLite INT8 · best_int8.tflite (320x320 export)", _tflite("best_int8.tflite"), (1,)),
    ]


# ------------------------------------------------------------------ measuring
def pct(values, q):
    return float(np.percentile(values, q)) if len(values) else float("nan")


def time_batches(det, frames, b):
    """Per-call latencies (ms) of ``detect_batch`` over ``frames`` in chunks of ``b``."""
    lat = []
    for i in range(0, len(frames) - b + 1, b):
        chunk = frames[i:i + b]
        t = time.perf_counter()
        det.detect_batch(chunk)
        lat.append((time.perf_counter() - t) * 1000)
    return lat


def iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def match(preds, gts, thr=0.5):
    """Greedy IoU matching (preds by confidence). Returns list of (pred_conf, matched_iou_or_None)."""
    used, out = set(), []
    for p in sorted(preds, key=lambda d: -d["conf"]):
        best, best_i = 0.0, None
        for j, g in enumerate(gts):
            if j in used:
                continue
            v = iou(p["bbox"], g["bbox"])
            if v > best:
                best, best_i = v, j
        if best >= thr:
            used.add(best_i)
            out.append((p["conf"], best))
        else:
            out.append((p["conf"], None))
    return out


def ap50(per_frame_preds, per_frame_gts):
    """All-point interpolated AP at IoU 0.5 over the whole set (single class)."""
    records, n_gt = [], 0
    for preds, gts in zip(per_frame_preds, per_frame_gts):
        n_gt += len(gts)
        records += [(c, m is not None) for c, m in match(preds, gts)]
    if n_gt == 0 or not records:
        return float("nan")
    records.sort(key=lambda r: -r[0])
    tp = np.cumsum([r[1] for r in records])
    fp = np.cumsum([not r[1] for r in records])
    recall, precision = tp / n_gt, tp / np.maximum(tp + fp, 1)
    mrec, mpre = np.concatenate(([0.0], recall, [1.0])), np.concatenate(([1.0], precision, [0.0]))
    mpre = np.maximum.accumulate(mpre[::-1])[::-1]
    idx = np.where(mrec[1:] != mrec[:-1])[0]
    return float(np.sum((mrec[idx + 1] - mrec[idx]) * mpre[idx + 1]))


def agreement(dets, ref, conf):
    """Precision/recall/F1 of ``dets`` vs ``ref`` (both filtered to >= conf) + mean IoU of matches."""
    tp = n_pred = n_ref = 0
    ious = []
    for d, r in zip(dets, ref):
        d, r = [x for x in d if x["conf"] >= conf], [x for x in r if x["conf"] >= conf]
        m = match(d, r)
        n_pred, n_ref = n_pred + len(d), n_ref + len(r)
        tp += sum(1 for _, v in m if v is not None)
        ious += [v for _, v in m if v is not None]
    p, r_ = tp / max(n_pred, 1), tp / max(n_ref, 1)
    f1 = 2 * p * r_ / max(p + r_, 1e-9)
    return {"precision": p, "recall": r_, "f1": f1, "mean_iou": float(np.mean(ious)) if ious else float("nan"),
            "n_pred": n_pred, "n_ref": n_ref}


def accuracy(dets, ref):
    pseudo_gt = [[x for x in r if x["conf"] >= 0.4] for r in ref]
    return {"at_0.15": agreement(dets, ref, 0.15), "at_0.4": agreement(dets, ref, 0.4), "ap50_proxy": ap50(dets, pseudo_gt)}


def same_boxes(a, b, tol=2):
    return len(a) == len(b) and all(
        max(abs(x - y) for x, y in zip(p["bbox"], q["bbox"])) <= tol
        for p, q in zip(sorted(a, key=lambda d: d["bbox"]), sorted(b, key=lambda d: d["bbox"])))


# ------------------------------------------------------------------ main
def fmt(v, nd=1):
    return "-" if v is None or (isinstance(v, float) and np.isnan(v)) else f"{v:.{nd}f}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--video", required=True)
    ap.add_argument("--frames", type=int, default=500, help="evaluation frames for the accuracy proxy")
    ap.add_argument("--bench-frames", type=int, default=96, help="frames timed per (config, batch, round)")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--batches", type=int, nargs="+", default=[1, 4, 8])
    ap.add_argument("--only", default="", help="comma-separated config keys (default: all)")
    ap.add_argument("--workdir", default=str(Path(tempfile.gettempdir()) / "camera-ai-model-bench"))
    ap.add_argument("--json", default="")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    # Evaluation frames: first 50 s .. 700 s; calibration frames (INT8): 700 s .. end. Disjoint.
    frames = read_frames(args.video, args.frames, 50, 700)
    configs = build_configs(workdir, args.video)
    if args.list:
        print("\n".join(c.key for c in configs))
        return
    wanted = [k for k in args.only.split(",") if k]
    selected = [c for c in configs if not wanted or c.key in wanted or c.key == REFERENCE]
    print(f"{len(frames)} eval frames {frames[0].shape[1]}x{frames[0].shape[0]}, {len(selected)} configs, {args.rounds} rounds", flush=True)

    # ---- accuracy + batch consistency (one pass per config, batch 1; also the largest batch if > 1)
    dets_by_key: dict[str, list] = {}
    for c in selected:
        try:
            det = c.build(workdir, max(args.batches))
        except Exception as exc:  # runtime missing / model not buildable on this machine
            c.result["error"] = f"{type(exc).__name__}: {exc}"
            print(f"[{c.key}] N/A: {c.result['error']}", flush=True)
            continue
        c.result["max_batch"] = det.max_batch
        c.result["batches"] = [b for b in c.batches if b in args.batches and b <= det.max_batch]
        dets_by_key[c.key] = [det.detect_batch([f])[0] for f in frames]
        bmax = max(c.result["batches"], default=1)
        if bmax > 1:
            batched = []
            for i in range(0, len(frames) - bmax + 1, bmax):
                batched += det.detect_batch(frames[i:i + bmax])
            n = len(batched)
            c.result["batch_consistent"] = sum(same_boxes(batched[i], dets_by_key[c.key][i]) for i in range(n)) / n
        size = None
        try:
            size = det.input_size
        except AttributeError:
            pass
        c.result["input_size"] = size
        del det
        gc.collect()
        print(f"[{c.key}] accuracy pass done ({sum(len(d) for d in dets_by_key[c.key])} detections)", flush=True)
    ref = dets_by_key.get(REFERENCE)
    for c in selected:
        if c.key in dets_by_key and ref is not None:
            c.result["accuracy"] = accuracy(dets_by_key[c.key], ref)

    # ---- timing, interleaved rounds
    runnable = [c for c in selected if "error" not in c.result]
    for c in runnable:
        c.result["lat"] = {b: [] for b in c.result["batches"]}
        c.result["wall"] = {b: [] for b in c.result["batches"]}
        c.result["load_s"] = []
    n_bench = args.bench_frames
    for rnd in range(args.rounds):
        offset = (rnd * n_bench) % max(1, len(frames) - n_bench)
        window = frames[offset:offset + n_bench]
        for c in runnable:
            t = time.perf_counter()
            det = c.build(workdir, max(args.batches))
            c.result["load_s"].append(time.perf_counter() - t)
            for b in c.result["batches"]:
                time_batches(det, window[:2 * b], b)  # warm this batch size
                t0 = time.perf_counter()
                lat = time_batches(det, window, b)
                wall = time.perf_counter() - t0
                c.result["lat"][b].append(lat)
                c.result["wall"][b].append((len(lat) * b, wall))
            del det
            gc.collect()
            print(f"round {rnd + 1}/{args.rounds} [{c.key}] done", flush=True)

    # ---- report
    import onnxruntime as ort
    providers = ort.get_available_providers()
    print(f"\nMachine: {platform.processor()} · {platform.platform()} · ORT providers {providers}")
    print("\n| Runtime / config | Input | Batch | Latency p50 / p95 per call (ms) | Per frame p50 (ms) | Throughput (fps, median of rounds) | "
          "P / R @0.15 (proxy) | P / R @0.4 | AP50 (proxy) | Batch = per-frame |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    rows = []
    for c in selected:
        if "error" in c.result:
            print(f"| {c.label} | - | - | N/A: {c.result['error'][:80]} | | | | | | |")
            continue
        acc = c.result.get("accuracy")
        for b in c.result["batches"]:
            lat = [x for rd in c.result["lat"][b] for x in rd]
            fps_rounds = [n / w for n, w in c.result["wall"][b]]
            p50, p95, fps = pct(lat, 50), pct(lat, 95), float(np.median(fps_rounds))
            a15, a4 = (acc["at_0.15"], acc["at_0.4"]) if acc else ({}, {})
            first = b == c.result["batches"][0]
            cons = c.result.get("batch_consistent")
            print(f"| {c.label if first else ''} | {c.result['input_size'] if first else ''} | {b} | {p50:.1f} / {p95:.1f} | "
                  f"{p50 / b:.1f} | {fps:.1f} | "
                  f"{fmt(a15.get('precision', np.nan) * 100 if a15 else np.nan)} / {fmt(a15.get('recall', np.nan) * 100 if a15 else np.nan)} | "
                  f"{fmt(a4.get('precision', np.nan) * 100 if a4 else np.nan)} / {fmt(a4.get('recall', np.nan) * 100 if a4 else np.nan)} | "
                  f"{fmt(acc['ap50_proxy'] * 100 if acc else np.nan)} | "
                  f"{fmt(cons * 100 if (cons is not None and first) else np.nan, 0) if cons is not None else '-'} |")
            rows.append({"config": c.key, "label": c.label, "batch": b, "p50_ms": p50, "p95_ms": p95, "fps": fps,
                         "fps_rounds": fps_rounds, "accuracy": acc, "batch_consistent": cons,
                         "load_s": float(np.median(c.result["load_s"]))})
    print("\n| N/A | reason |\n|---|---|")
    if not any("CUDAExecutionProvider" in p or "Tensorrt" in p for p in providers):
        print("| ORT CUDA / TensorRT (FP16) | no NVIDIA GPU or CUDA provider on this machine (ORT providers: " + ", ".join(providers) + ") |")
    if args.json:
        Path(args.json).write_text(json.dumps({"rows": rows, "providers": providers}, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
