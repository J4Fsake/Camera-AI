import logging

import numpy as np
from ultralytics import YOLO

logger = logging.getLogger(__name__)


class Yolo_Detect:
    """YOLO person detector (backend ``ultralytics-onnx`` of the shared ``InferenceEngine``).

    Only the ``person`` class is returned (looked up by name in the model metadata; ``best.onnx``
    has a single class ``{0: 'person'}``). Class and confidence filtering are done inside the YOLO
    call so NMS never sees other boxes.

    ``confidence_threshold`` is deliberately low (0.15): ByteTrack uses boxes between 0.1 and its
    ``track_activation_threshold`` to keep existing tracks alive through partial occlusion, and only
    starts new tracks from confident boxes (see ``ByteTrackTracker``).

    ``max_batch`` is how many frames one ``detect_batch`` call may take. It is read from the ONNX
    input shape after a warm-up inference: a fixed batch dimension (``best.onnx`` is exported with
    ``batch=1, dynamic=False``) caps it at that value, a symbolic one allows up to ``batch_size``.
    """

    def __init__(self, model_path, confidence_threshold=0.15, class_name="person", batch_size=1, warmup=False):
        self.model = YOLO(model_path, task="detect")
        self.conf_thres = confidence_threshold
        self.max_batch = 1

        names = self.model.names or {}
        self.classes = [i for i, n in names.items() if str(n).lower() == class_name]
        if not self.classes:
            logger.warning(
                "YOLO model %s has no class %r (classes: %s); not filtering by class",
                model_path, class_name, names,
            )
            self.classes = None

        if warmup:
            # Builds the ORT session now (instead of on the first camera frame) and lets us read the
            # real input shape.
            self.detect(np.zeros((640, 640, 3), dtype=np.uint8))
            self.max_batch = self._onnx_max_batch(max(1, int(batch_size)))

    def _onnx_max_batch(self, wanted: int) -> int:
        session = getattr(getattr(self.model, "predictor", None), "model", None)
        session = getattr(session, "session", None)
        if session is None:  # not an ONNX backend (e.g. a .pt): Ultralytics batches lists itself
            return wanted
        try:
            dim = session.get_inputs()[0].shape[0]
        except Exception:
            return 1
        if isinstance(dim, int) and dim > 0:
            return min(wanted, dim)
        return wanted  # symbolic ("batch") or None: dynamic batch

    def detect(self, frame):
        return self.detect_batch([frame])[0]

    def detect_batch(self, frames):
        """Detections for each frame, in order. ``len(frames)`` must be <= ``max_batch``."""
        source = frames[0] if len(frames) == 1 else list(frames)
        results = self.model(source, verbose=False, conf=self.conf_thres, classes=self.classes)
        return [self._to_detections(r) for r in results]

    def _to_detections(self, results):
        detections = []
        for box in results.boxes:
            conf = float(box.conf[0])
            if conf < self.conf_thres:
                continue

            x1, y1, x2, y2 = map(int, box.xyxy[0].cpu().numpy())
            cls = int(box.cls[0])

            detections.append({
                "bbox": (x1, y1, x2, y2),
                "conf": conf,
                "cls": cls
            })

        return detections
