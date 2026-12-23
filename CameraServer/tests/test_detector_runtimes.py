"""Detector runtimes (P3-1): shared letterbox/NMS/decode, backend selection, dynamic-batch ONNX."""

import sys
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from app.ai.detectors import yolo_common as yc
from app.ai.inference_engine import SUPPORTED_BACKENDS, create_detector
from app.core.config import Settings

REPO = Path(__file__).resolve().parents[2]
MODELS = REPO / "CameraServer" / "app" / "models" / "Yolo"


# ---------------------------------------------------------------- letterbox
def test_letterbox_centres_and_pads_like_ultralytics():
    frame = np.zeros((360, 640, 3), np.uint8)
    frame[..., 0] = 10  # B
    frame[..., 2] = 200  # R
    padded, scale, (pad_x, pad_y) = yc.letterbox(frame, 640)
    assert padded.shape == (640, 640, 3)
    assert scale == 1.0 and (pad_x, pad_y) == (0, 140)
    assert (padded[:140] == 114).all() and (padded[500:] == 114).all()  # grey bands
    assert (padded[140:500, :, 0] == 10).all()


def test_letterbox_batch_is_nchw_rgb_0_1():
    frame = np.zeros((90, 160, 3), np.uint8)
    frame[..., 0] = 255  # blue in BGR
    blob, metas = yc.letterbox_batch([frame, frame], 640)
    assert blob.shape == (2, 3, 640, 640) and blob.dtype == np.float32
    assert blob[0, 2, 320, 320] == pytest.approx(1.0) and blob[0, 0, 320, 320] == 0  # RGB: blue is channel 2
    assert blob[0, 0, 0, 0] == pytest.approx(114 / 255)
    assert metas[0] == (4.0, (0, 140), (90, 160))


# ---------------------------------------------------------------- NMS
def test_nms_suppresses_overlap_keeps_distinct_best_first():
    boxes = np.array([[0, 0, 100, 100], [5, 5, 105, 105], [200, 200, 300, 300], [0, 0, 100, 100]], np.float32)
    scores = np.array([0.6, 0.9, 0.5, 0.3], np.float32)
    assert yc.nms(boxes, scores, 0.7) == [1, 2]  # 0 and 3 overlap box 1 with IoU > 0.7
    assert yc.nms(boxes, scores, 0.99) == [1, 0, 2]  # identical boxes 0 and 3 still collide (IoU 1)
    assert yc.nms(np.zeros((0, 4), np.float32), np.zeros(0, np.float32)) == []


def test_nms_matches_torchvision_on_random_boxes():
    torch = pytest.importorskip("torch")
    tv = pytest.importorskip("torchvision")
    rng = np.random.default_rng(0)
    xy = rng.uniform(0, 500, (300, 2)).astype(np.float32)
    boxes = np.concatenate([xy, xy + rng.uniform(20, 200, (300, 2)).astype(np.float32)], 1)
    scores = rng.uniform(0, 1, 300).astype(np.float32)
    expected = tv.ops.nms(torch.from_numpy(boxes), torch.from_numpy(scores), 0.7).tolist()
    assert yc.nms(boxes, scores, 0.7) == expected


# ---------------------------------------------------------------- decode
def raw_output(rows, anchors=8400, nc=1):
    """(1, 4 + nc, anchors) with ``rows`` = [(cx, cy, w, h, score...)] in the first anchors."""
    out = np.zeros((1, 4 + nc, anchors), np.float32)
    for i, row in enumerate(rows):
        out[0, :, i] = row
    return out


def test_decode_maps_boxes_back_to_the_original_frame():
    frame_shape = (360, 640)  # letterboxed with pad_y = 140, scale 1
    metas = [(1.0, (0, 140), frame_shape)]
    out = raw_output([(320, 320, 100, 200, 0.9),   # centre of the padded image -> frame (320, 180)
                      (322, 322, 100, 200, 0.5),   # duplicate, suppressed by NMS
                      (50, 400, 40, 40, 0.05),     # below the confidence threshold
                      (630, 320, 40, 20, 0.8)])    # sticks out of the frame: clipped to its right edge
    dets = yc.decode_yolo(out, metas, conf_thres=0.15)[0]
    assert [d["conf"] for d in dets] == pytest.approx([0.9, 0.8])
    assert dets[0]["bbox"] == (270, 80, 370, 280) and dets[0]["cls"] == 0
    assert dets[1]["bbox"] == (610, 170, 640, 190)


def test_decode_scale_and_multiclass_filter():
    metas = [(0.5, (0, 0), (1280, 1280))]
    out = raw_output([(100, 100, 40, 40, 0.1, 0.7), (300, 300, 40, 40, 0.8, 0.1)], nc=2)
    both = yc.decode_yolo(out, metas)[0]
    assert {d["cls"] for d in both} == {0, 1}
    assert [(d["cls"], d["bbox"]) for d in both] == [(0, (560, 560, 640, 640)), (1, (160, 160, 240, 240))]
    only1 = yc.decode_yolo(out, metas, classes=[1])[0]
    assert [d["cls"] for d in only1] == [1] and only1[0]["bbox"] == (160, 160, 240, 240)


def test_decode_empty_and_normalized_coordinates():
    metas = [(1.0, (0, 0), (320, 320))] * 2
    out = np.zeros((2, 5, 100), np.float32)
    assert yc.decode_yolo(out, metas) == [[], []]
    out[0, :, 0] = (0.5, 0.5, 0.25, 0.25, 0.9)  # 0-1 coordinates of a 320 px model
    dets = yc.decode_yolo(out, metas, normalized=320)
    assert dets[0][0]["bbox"] == (120, 120, 200, 200) and dets[1] == []


class _Fake(yc.ArrayYoloDetector):
    max_batch = 2

    def __init__(self):
        super().__init__(0.15)
        self.calls = []

    def _infer(self, blob):
        self.calls.append(blob.shape[0])
        out = np.zeros((blob.shape[0], 5, 10), np.float32)
        out[:, :, 0] = (320, 320, 100, 100, 0.9)
        return out


def test_array_detector_splits_oversized_batches_and_keeps_order():
    det = _Fake()
    frames = [np.zeros((640, 640, 3), np.uint8) for _ in range(5)]
    res = det.detect_batch(frames)
    assert det.calls == [2, 2, 1] and len(res) == 5
    assert all(r[0]["bbox"] == (270, 270, 370, 370) for r in res)
    assert det.detect_batch([]) == []


# ---------------------------------------------------------------- backend selection
def test_settings_accept_every_backend_and_reject_unknown(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "http://x")
    monkeypatch.setenv("SUPABASE_KEY", "k")
    for backend in SUPPORTED_BACKENDS:
        monkeypatch.setenv("DETECTOR_BACKEND", backend)
        assert Settings(_env_file=None).detector_backend == backend
    monkeypatch.setenv("DETECTOR_BACKEND", "tensorrt")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_create_detector_routes_each_backend(monkeypatch):
    seen = {}

    class Spy:
        def __init__(self, path, **kw):
            seen["kw"] = kw
            seen["path"] = path

    import app.ai.detectors.runtimes as rt

    for backend, cls in (("onnxruntime", "OrtDetector"), ("openvino", "OpenVinoDetector"), ("tflite", "TfliteDetector")):
        monkeypatch.setattr(rt, cls, Spy)
        create_detector(backend, "m.bin", batch_size=3, threads=2)
        assert seen["path"] == "m.bin" and seen["kw"]["batch_size"] == 3 and seen["kw"]["threads"] == 2


# ---------------------------------------------------------------- dynamic-batch ONNX
def test_make_dynamic_patches_leading_reshape_dim():
    onnx = pytest.importorskip("onnx")
    from onnx import TensorProto, helper, numpy_helper

    ort = pytest.importorskip("onnxruntime")
    sys.path.insert(0, str(REPO / "tools" / "bench"))
    from make_dynamic_onnx import make_dynamic

    shape = numpy_helper.from_array(np.array([1, 12], np.int64), "shape")
    graph = helper.make_graph(
        [helper.make_node("Reshape", ["x", "shape"], ["r"]), helper.make_node("Relu", ["r"], ["y"])],
        "g", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, 2, 2])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 12])], [shape])
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)], ir_version=8)
    patched, count = make_dynamic(model)
    onnx.checker.check_model(patched)
    assert count == 1
    session = ort.InferenceSession(patched.SerializeToString(), providers=["CPUExecutionProvider"])
    x = np.random.default_rng(1).normal(size=(3, 3, 2, 2)).astype(np.float32)
    (y,) = session.run(None, {"x": x})
    assert y.shape == (3, 12) and np.allclose(y, np.maximum(x.reshape(3, 12), 0))


# ---------------------------------------------------------------- real models
def _frames(n=4):
    rng = np.random.default_rng(0)
    base = rng.integers(0, 255, (360, 640, 3), dtype=np.uint8)
    return [np.roll(base, 40 * i, axis=1) for i in range(n)]


def _boxes_close(a, b, tol=3):
    return len(a) == len(b) and all(max(abs(x - y) for x, y in zip(p["bbox"], q["bbox"])) <= tol
                                    for p, q in zip(sorted(a, key=lambda d: d["bbox"]), sorted(b, key=lambda d: d["bbox"])))


@pytest.mark.models
def test_dynamic_onnx_batch_equals_per_frame_and_original():
    pytest.importorskip("onnx")
    from app.ai.detectors.runtimes import OrtDetector

    dyn = MODELS / "best_dynamic.onnx"
    if not dyn.exists():
        pytest.skip("run tools/bench/make_dynamic_onnx.py first")
    static, dynamic = OrtDetector(MODELS / "best.onnx"), OrtDetector(dyn, batch_size=8)
    assert static.max_batch == 1 and dynamic.max_batch == 8
    frames = _frames(4)
    batched = dynamic.detect_batch(frames)
    for f, b in zip(frames, batched):
        assert _boxes_close(dynamic.detect_batch([f])[0], b)
        assert _boxes_close(static.detect_batch([f])[0], b)


@pytest.mark.models
def test_ort_backend_matches_ultralytics_on_real_model():
    from app.ai.detectors.runtimes import OrtDetector
    from app.ai.detectors.yolo_detector import Yolo_Detect

    ort_det, yolo = OrtDetector(MODELS / "best.onnx"), Yolo_Detect(str(MODELS / "best.onnx"))
    for f in _frames(3):
        a, b = ort_det.detect(f), yolo.detect(f)
        assert len(a) == len(b)
        assert _boxes_close(a, b, tol=3)


@pytest.mark.models
def test_openvino_backend_runs_dynamic_batches():
    pytest.importorskip("openvino")
    from app.ai.detectors.runtimes import OpenVinoDetector, OrtDetector

    dyn = MODELS / "best_dynamic.onnx"
    if not dyn.exists():
        pytest.skip("run tools/bench/make_dynamic_onnx.py first")
    ov, ref = OpenVinoDetector(dyn, batch_size=4, warmup=True), OrtDetector(dyn, batch_size=4)
    assert ov.max_batch == 4
    frames = _frames(4)
    for a, b in zip(ov.detect_batch(frames), ref.detect_batch(frames)):
        assert len(a) == len(b)
