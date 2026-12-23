"""Detector runtimes behind the ``InferenceEngine`` interface (P3-1): raw ONNX Runtime, OpenVINO, TFLite.

All three share ``yolo_common`` (letterbox, decode, NMS) and only implement ``_infer``. Heavy
libraries are imported lazily so the server starts without them when another backend is selected.
"""

from __future__ import annotations

import ast
import logging
import threading

import numpy as np

from app.ai.detectors.yolo_common import ArrayYoloDetector

logger = logging.getLogger(__name__)


def _class_ids(names, wanted: str = "person"):
    """Ids whose name is ``wanted`` (None = don't filter) from an Ultralytics ``names`` string/dict."""
    try:
        if isinstance(names, str):
            names = ast.literal_eval(names)
        ids = [int(i) for i, n in names.items() if str(n).lower() == wanted]
    except Exception:
        return None
    return ids or None


class OrtDetector(ArrayYoloDetector):
    """ONNX Runtime CPU session driven directly (no Ultralytics / torch in the hot path).

    ``max_batch`` comes from the input's batch dimension: fixed (``best.onnx``: 1) or symbolic
    (``best_dynamic.onnx``: up to ``batch_size``).
    """

    def __init__(self, model_path, confidence_threshold=0.15, batch_size=1, threads=0, warmup=False,
                 graph_optimization="all", classes=None):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = int(threads)
        opts.graph_optimization_level = {
            "all": ort.GraphOptimizationLevel.ORT_ENABLE_ALL,
            "extended": ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED,
            "basic": ort.GraphOptimizationLevel.ORT_ENABLE_BASIC,
            "none": ort.GraphOptimizationLevel.ORT_DISABLE_ALL,
        }[graph_optimization]
        self.session = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        dim = inp.shape[0]
        self.max_batch = min(max(1, int(batch_size)), dim) if isinstance(dim, int) and dim > 0 else max(1, int(batch_size))
        self.input_size = int(inp.shape[2])
        if classes is None:
            classes = _class_ids(self.session.get_modelmeta().custom_metadata_map.get("names"))
        super().__init__(confidence_threshold, classes)
        if warmup:
            self._infer(np.zeros((1, 3, self.input_size, self.input_size), np.float32))

    def _infer(self, blob):
        return self.session.run(None, {self.input_name: blob})[0]


class OpenVinoDetector(ArrayYoloDetector):
    """OpenVINO CPU runtime. Reads an ONNX file or an IR (``.xml``, e.g. the NNCF INT8 model).

    A model with a dynamic batch dimension is compiled once per batch size that actually occurs
    (static shapes are faster on CPU than a dynamic-shape compile); a fixed-batch model has
    ``max_batch == 1``. ``hint``: ``LATENCY`` or ``THROUGHPUT`` OpenVINO performance hint.
    """

    def __init__(self, model_path, confidence_threshold=0.15, batch_size=1, threads=0, warmup=False,
                 hint="LATENCY", classes=None):
        import openvino as ov

        self._ov = ov
        self._core = ov.Core()
        self._model_path = str(model_path)
        self._config = {"PERFORMANCE_HINT": hint}
        if threads:
            self._config["INFERENCE_NUM_THREADS"] = int(threads)
        model = self._core.read_model(self._model_path)
        shape = model.input(0).get_partial_shape()
        self.input_size = int(shape[2].get_length())
        if shape[0].is_static:
            self.max_batch = min(max(1, int(batch_size)), shape[0].get_length())
        else:
            self.max_batch = max(1, int(batch_size))
        self._dynamic_batch = shape[0].is_dynamic
        self._compiled: dict[int, object] = {}
        self._lock = threading.Lock()
        super().__init__(confidence_threshold, classes)
        if warmup:
            for n in range(1, self.max_batch + 1):
                self._infer(np.zeros((n, 3, self.input_size, self.input_size), np.float32))

    def _compiled_for(self, n: int):
        compiled = self._compiled.get(n)
        if compiled is None:
            with self._lock:
                compiled = self._compiled.get(n)
                if compiled is None:
                    model = self._core.read_model(self._model_path)
                    if self._dynamic_batch:
                        model.reshape([n, 3, self.input_size, self.input_size])
                    compiled = self._core.compile_model(model, "CPU", self._config)
                    self._compiled[n] = compiled
        return compiled

    def _infer(self, blob):
        compiled = self._compiled_for(blob.shape[0])
        return compiled(blob)[compiled.output(0)]


class TfliteDetector(ArrayYoloDetector):
    """TFLite (``ai-edge-litert`` / ``tflite-runtime``) float32 or INT8 export; batch 1, NHWC input.

    Meant as the edge-device reference. The INT8 model in the repo (``best_int8.tflite``) was exported
    at 320x320, so its input size comes from the model, not from the 640 default.
    """

    def __init__(self, model_path, confidence_threshold=0.15, batch_size=1, threads=0, warmup=False, classes=None):
        try:
            from ai_edge_litert.interpreter import Interpreter
        except ImportError:  # older name of the same package
            from tflite_runtime.interpreter import Interpreter

        self.interpreter = Interpreter(str(model_path), num_threads=int(threads) or None)
        self.interpreter.allocate_tensors()
        inp = self.interpreter.get_input_details()[0]
        self._in, self._out = inp["index"], self.interpreter.get_output_details()[0]["index"]
        self.input_size = int(inp["shape"][1])
        self.max_batch = 1
        super().__init__(confidence_threshold, classes)
        if warmup:
            self._infer(np.zeros((1, 3, self.input_size, self.input_size), np.float32))

    def _infer(self, blob):
        self.interpreter.set_tensor(self._in, np.ascontiguousarray(blob.transpose(0, 2, 3, 1)))  # NCHW -> NHWC
        self.interpreter.invoke()
        out = self.interpreter.get_tensor(self._out).copy()
        if out[:, :4].max() <= 2.0:  # Ultralytics' TFLite export emits boxes normalised to 0-1
            out[:, :4] *= self.input_size
        return out
