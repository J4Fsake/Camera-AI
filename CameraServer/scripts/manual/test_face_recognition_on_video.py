import cv2
import numpy as np
import sys
import os
from pathlib import Path

# CameraServer/ — paths below do not depend on the current working directory.
BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.append(str(BASE_DIR))

from uniface import RetinaFace, ArcFace
from app.utils.frame_drawer import FrameDrawer
from app.ai.detectors.yolo_detector import Yolo_Detect
from app.core.config import KNOWN_FACE_EMBEDDINGS_PATH, settings


models = Yolo_Detect(str(settings.yolo_model_path))

# =========================
# Utils
# =========================
def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))


def load_known_embeddings(root_path: str):
    """
    Load all .npy embeddings
    Returns: List[(name, embedding)]
    """
    known_faces = []

    for root, _, files in os.walk(root_path):
        for file in files:
            if file.endswith(".npy"):
                emb_path = os.path.join(root, file)

                # name = folder name
                name = os.path.basename(root)

                emb = np.load(emb_path).astype(np.float32).squeeze()
                emb = emb / (np.linalg.norm(emb) + 1e-5)

                known_faces.append((name, emb))

    return known_faces


# =========================
# Init models
# =========================
detector = RetinaFace()
recognizer = ArcFace()
drawer = FrameDrawer()

THRESHOLD = 0.5

known_faces = load_known_embeddings(KNOWN_FACE_EMBEDDINGS_PATH)
print(f"[INFO] Loaded {len(known_faces)} face embeddings")


# =========================
# Webcam
# =========================
cap = cv2.VideoCapture(0)  # 0 = default webcam

if not cap.isOpened():
    raise RuntimeError("Cannot open webcam")

# Optional: set resolution
cap.set(cv2.CAP_PROP_FRAME_WIDTH,  640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

print("[INFO] Press 'q' to quit")

# =========================
# Main loop
# =========================
while True:
    ret, frame = cap.read()
    if not ret:
        break

    # =========================
    # 1. PERSON DETECTION (YOLO)
    # =========================
    detections = models.detect(frame)

    for det in detections:
        cls = det["cls"]
        conf = det["conf"]

        # chỉ lấy PERSON
        if cls != 0:   # class 0 = person
            continue

        x1, y1, x2, y2 = map(int, det["bbox"])

        if x2 <= x1 or y2 <= y1:
            continue

        # vẽ bbox người
        drawer.draw_box(
            frame,
            (x1, y1, x2, y2),
            "Blue",
            f"Person {conf:.2f}",
            "White"
        )

    # =========================
    # 2. FACE DETECTION (TRONG PERSON)
    # =========================
    faces = detector.detect(frame)

    for face in faces:
        fx1, fy1, fx2, fy2 = map(int, face["bbox"])

        emb = recognizer.get_normalized_embedding(
            frame, face["landmarks"]
        ).astype(np.float32)[0]

        best_score = 0.0
        best_name = "Unknown"

        for name, known_emb in known_faces:
            score = cosine_similarity(emb, known_emb)
            if score > best_score:
                best_score = score
                best_name = name

        if best_score >= THRESHOLD:
            label = f"{best_name} | {best_score:.2f}"
            color = "Green"
        else:
            label = f"Unknown | {best_score:.2f}"
            color = "Red"

        drawer.draw_box(
            frame,
            (fx1, fy1, fx2, fy2),
            color,
            label,
            "White"
        )

    cv2.imshow("Person + Face Recognition (Webcam)", frame)

    if cv2.waitKey(1) & 0xFF == ord("q"):
        break



# =========================
# Cleanup
# =========================
cap.release()
cv2.destroyAllWindows()
