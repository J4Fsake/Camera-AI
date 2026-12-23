import logging

from ultralytics import YOLO

logger = logging.getLogger(__name__)


class Yolo_Detect:
    """YOLO person detector.

    Only the ``person`` class is returned (looked up by name in the model metadata; ``best.onnx``
    has a single class ``{0: 'person'}``). Class and confidence filtering are done inside the YOLO
    call so NMS never sees other boxes.

    ``confidence_threshold`` is deliberately low (0.15): ByteTrack uses boxes between 0.1 and its
    ``track_activation_threshold`` to keep existing tracks alive through partial occlusion, and only
    starts new tracks from confident boxes (see ``ByteTrackTracker``).
    """

    def __init__(self, model_path, confidence_threshold=0.15, class_name="person"):
        self.model = YOLO(model_path, task="detect")
        self.conf_thres = confidence_threshold

        names = self.model.names or {}
        self.classes = [i for i, n in names.items() if str(n).lower() == class_name]
        if not self.classes:
            logger.warning(
                "YOLO model %s has no class %r (classes: %s); not filtering by class",
                model_path, class_name, names,
            )
            self.classes = None

    def detect(self, frame):
        results = self.model(frame, verbose=False, conf=self.conf_thres, classes=self.classes)[0]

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
