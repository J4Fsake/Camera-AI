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
from app.core.config import KNOWN_FACE_EMBEDDINGS_PATH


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

                # Lấy tên người = tên thư mục chứa file
                name = os.path.basename(root)

                emb = np.load(emb_path).astype(np.float32).squeeze()
                emb = emb / (np.linalg.norm(emb) + 1e-5)

                known_faces.append((name, emb))

    return known_faces


# =========================
# Init
# =========================
detector = RetinaFace()
recognizer = ArcFace()
drawer = FrameDrawer()

THRESHOLD = 0.5

# Load all known faces
known_faces = load_known_embeddings(KNOWN_FACE_EMBEDDINGS_PATH)

print(f"[INFO] Loaded {len(known_faces)} face embeddings")

# =========================
# Read image
# =========================
image_path = str(BASE_DIR / "scripts" / "manual" / "test_images" / "HaHuuThang.jpg")
img = cv2.imread(image_path)

faces = detector.detect(img)

# =========================
# Face recognition
# =========================
for face in faces:
    bbox = list(map(int, face["bbox"]))
    conf = round(face["confidence"], 3)

    emb = recognizer.get_normalized_embedding(
        img, face["landmarks"]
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
        drawer.draw_box(img, bbox, "Green", label, "White")
    else:
        label = f"Unknown | {best_score:.2f}"
        drawer.draw_box(img, bbox, "Red", label, "White")


# =========================
# Show result
# =========================
cv2.imshow("Face Recognition", img)
cv2.waitKey(0)
cv2.destroyAllWindows()
