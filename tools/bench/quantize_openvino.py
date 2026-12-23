"""Quantise the YOLO ONNX model to OpenVINO INT8 with NNCF, calibrated on real frames (P3-1).

    python tools/bench/quantize_openvino.py --video clip.mp4 CameraServer/app/models/Yolo/best_dynamic.onnx out/best_int8.xml

Calibration frames come from the video (``--frames`` of them, evenly spread over ``--start``..``--end``
seconds); ``model_bench.py`` calls ``quantize`` with frames disjoint from the evaluation frames.
The detect head's box decoding (DFL softmax/conv, anchors) is kept in FP32 with ``--keep-head-fp32``
because INT8 there costs the most accuracy.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "CameraServer"))

from app.ai.detectors.yolo_common import letterbox_batch  # noqa: E402


def read_frames(video: str, count: int, start_s: float, end_s: float | None, size=(640, 360)) -> list[np.ndarray]:
    """``count`` frames evenly spread over [start_s, end_s) of ``video``, resized to ``size`` (w, h)."""
    import cv2

    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    first = int(start_s * fps)
    last = total if end_s is None else min(total, int(end_s * fps))
    frames = []
    for idx in np.linspace(first, last - 1, count).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
        ok, frame = cap.read()
        if ok:
            frames.append(cv2.resize(frame, size, interpolation=cv2.INTER_AREA))
    cap.release()
    return frames


def quantize(model_path: str, frames: list[np.ndarray], out_xml: str, keep_head_fp32: bool = False,
             preset: str = "performance", input_size: int = 640) -> str:
    import nncf
    import openvino as ov

    model = ov.Core().read_model(model_path)
    dataset = nncf.Dataset(frames, lambda frame: letterbox_batch([frame], input_size)[0])  # lazy: no 5 MB blob per frame in RAM
    kwargs = {}
    if keep_head_fp32:
        kwargs["ignored_scope"] = nncf.IgnoredScope(patterns=[".*model\\.23/dfl.*", ".*model\\.23/Sub.*",
                                                              ".*model\\.23/Add.*", ".*model\\.23/Mul.*",
                                                              ".*model\\.23/Div.*", ".*model\\.23/Concat_[45].*",
                                                              ".*model\\.23/Sigmoid.*"])
    q = nncf.quantize(model, dataset, subset_size=len(frames),
                      preset=getattr(nncf.QuantizationPreset, preset.upper()), **kwargs)
    Path(out_xml).parent.mkdir(parents=True, exist_ok=True)
    ov.save_model(q, out_xml)
    return out_xml


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("model")
    p.add_argument("out_xml")
    p.add_argument("--video", required=True)
    p.add_argument("--frames", type=int, default=300)
    p.add_argument("--start", type=float, default=0.0)
    p.add_argument("--end", type=float, default=None)
    p.add_argument("--preset", default="performance", choices=["performance", "mixed"])
    p.add_argument("--keep-head-fp32", action="store_true")
    a = p.parse_args()
    frames = read_frames(a.video, a.frames, a.start, a.end)
    print(f"calibrating on {len(frames)} frames")
    print(quantize(a.model, frames, a.out_xml, a.keep_head_fp32, a.preset))


if __name__ == "__main__":
    main()
