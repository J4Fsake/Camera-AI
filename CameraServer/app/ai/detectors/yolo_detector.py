from ultralytics import YOLO

class Yolo_Detect:
    def __init__(self, model_path, confidence_threshold=0.4):
        self.model = YOLO(model_path, task="detect")
        self.conf_thres = confidence_threshold

    def detect(self, frame):
        results = self.model(frame, verbose=False)[0]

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
