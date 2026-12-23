"""Pre/post-processing shared by every non-Ultralytics detector runtime (P3-1).

``letterbox_batch`` and ``decode_yolo`` reproduce what Ultralytics does around a YOLO11 ONNX model
(centred letterbox with grey 114 padding, RGB, 0-1 float, (cx, cy, w, h, scores...) output decoded
and NMS'd at IoU 0.7), so every runtime sees identical input and returns comparable boxes. A backend
only has to implement ``_infer(blob) -> raw output`` (``ArrayYoloDetector``).
"""

from __future__ import annotations

import logging

import cv2
import numpy as np

logger = logging.getLogger(__name__)

PAD_VALUE = 114
IOU_THRESHOLD = 0.7
MAX_DET = 300


# ------------------------------------------------------------------ pre-processing
def letterbox(frame: np.ndarray, size: int | tuple[int, int] = 640):
    """Resize ``frame`` (BGR HxWx3 uint8) to fit ``size`` keeping the aspect ratio, pad to ``size``.

    Returns ``(padded, scale, (pad_x, pad_y))``; the padding is split evenly on both sides.
    """
    out_h, out_w = (size, size) if isinstance(size, int) else size
    h, w = frame.shape[:2]
    scale = min(out_h / h, out_w / w)
    new_w, new_h = round(w * scale), round(h * scale)
    if (new_w, new_h) != (w, h):
        frame = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    pad_x, pad_y = (out_w - new_w) / 2, (out_h - new_h) / 2
    top, bottom = round(pad_y - 0.1), round(pad_y + 0.1)
    left, right = round(pad_x - 0.1), round(pad_x + 0.1)
    padded = cv2.copyMakeBorder(frame, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(PAD_VALUE,) * 3)
    return padded, scale, (left, top)


def letterbox_batch(frames: list[np.ndarray], size: int | tuple[int, int] = 640):
    """``(blob, metas)``: ``blob`` is float32 NCHW RGB in 0-1, ``metas[i] = (scale, (pad_x, pad_y), (h, w))``."""
    padded, metas = [], []
    for frame in frames:
        img, scale, pad = letterbox(frame, size)
        padded.append(img)
        metas.append((scale, pad, frame.shape[:2]))
    blob = cv2.dnn.blobFromImages(padded, 1 / 255.0, swapRB=True)  # NCHW float32, no resize/crop
    return blob, metas


# ------------------------------------------------------------------ post-processing
def nms(boxes: np.ndarray, scores: np.ndarray, iou_thres: float = IOU_THRESHOLD) -> list[int]:
    """Greedy NMS on xyxy ``boxes``; returns kept indices, best score first."""
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = np.maximum(x2 - x1, 0) * np.maximum(y2 - y1, 0)
    order = np.argsort(-scores, kind="stable")
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        iw = np.maximum(np.minimum(x2[i], x2[rest]) - np.maximum(x1[i], x1[rest]), 0)
        ih = np.maximum(np.minimum(y2[i], y2[rest]) - np.maximum(y1[i], y1[rest]), 0)
        inter = iw * ih
        iou = inter / np.maximum(areas[i] + areas[rest] - inter, 1e-9)
        order = rest[iou <= iou_thres]
    return keep


def decode_yolo(output: np.ndarray, metas, conf_thres: float = 0.15, classes=None,
                iou_thres: float = IOU_THRESHOLD, max_det: int = MAX_DET, normalized: float | None = None):
    """Raw YOLO11 output ``(N, 4 + nc, A)`` (cx, cy, w, h in input pixels, then class scores) -> detections.

    ``normalized``: if the model emits 0-1 coordinates (TFLite), the input size to multiply them by.
    Returns, per frame, ``[{"bbox": (x1, y1, x2, y2) ints in frame pixels, "conf", "cls"}]``.
    """
    results = []
    for pred, (scale, (pad_x, pad_y), (h, w)) in zip(output, metas):
        pred = pred.T  # (A, 4 + nc)
        scores = pred[:, 4:]
        if scores.shape[1] == 1:
            cls = np.zeros(len(scores), dtype=np.int64)
            conf = scores[:, 0]
        else:
            cls = scores.argmax(1)
            conf = scores[np.arange(len(scores)), cls]
        mask = conf >= conf_thres
        if classes is not None:
            mask &= np.isin(cls, classes)
        pred, conf, cls = pred[mask], conf[mask], cls[mask]
        if not len(pred):
            results.append([])
            continue
        xywh = pred[:, :4].astype(np.float32)
        if normalized:
            xywh = xywh * normalized
        boxes = np.empty_like(xywh)
        boxes[:, 0] = xywh[:, 0] - xywh[:, 2] / 2
        boxes[:, 1] = xywh[:, 1] - xywh[:, 3] / 2
        boxes[:, 2] = xywh[:, 0] + xywh[:, 2] / 2
        boxes[:, 3] = xywh[:, 1] + xywh[:, 3] / 2
        # class-aware NMS: offset boxes by class so different classes never suppress each other
        keep = nms(boxes + cls[:, None].astype(np.float32) * 8192.0, conf, iou_thres)[:max_det]
        boxes, conf, cls = boxes[keep], conf[keep], cls[keep]
        boxes[:, [0, 2]] = ((boxes[:, [0, 2]] - pad_x) / scale).clip(0, w)
        boxes[:, [1, 3]] = ((boxes[:, [1, 3]] - pad_y) / scale).clip(0, h)
        results.append([
            {"bbox": tuple(int(v) for v in b), "conf": float(c), "cls": int(k)}
            for b, c, k in zip(boxes, conf, cls)
        ])
    return results


# ------------------------------------------------------------------ detector base
class ArrayYoloDetector:
    """Detector backend = shared letterbox + a runtime-specific ``_infer`` + shared decode/NMS.

    Subclasses set ``input_size`` (square side in pixels) and ``max_batch`` and implement
    ``_infer(blob) -> np.ndarray`` of shape ``(N, 4 + nc, A)``. They may raise from ``_infer``; the
    engine turns that into a failed future.
    """

    max_batch: int = 1
    input_size: int = 640
    normalized_output: float | None = None  # TFLite: set to input_size when boxes are 0-1

    def __init__(self, confidence_threshold: float = 0.15, classes=None):
        self.conf_thres = confidence_threshold
        self.classes = classes

    def _infer(self, blob: np.ndarray) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError

    def detect(self, frame):
        return self.detect_batch([frame])[0]

    def detect_batch(self, frames):
        if not frames:
            return []
        if len(frames) > self.max_batch:  # the engine never does this; be safe for direct callers
            out: list = []
            for i in range(0, len(frames), self.max_batch):
                out.extend(self.detect_batch(frames[i:i + self.max_batch]))
            return out
        blob, metas = letterbox_batch(list(frames), self.input_size)
        output = self._infer(blob)
        return decode_yolo(output, metas, self.conf_thres, self.classes, normalized=self.normalized_output)
