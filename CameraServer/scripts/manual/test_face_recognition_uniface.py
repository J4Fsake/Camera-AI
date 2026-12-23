import cv2
import numpy as np
from pathlib import Path
from uniface import RetinaFace, ArcFace, compute_similarity

# CameraServer/ — paths below do not depend on the current working directory.
BASE_DIR = Path(__file__).resolve().parents[2]

# ===== Init models =====
detector = RetinaFace()  # face detection
recognizer = ArcFace()   # face recognition

# ===== Load known faces embeddings =====
# Giả sử bạn đã lưu embeddings của người quen trong dict:
# { "person_name": numpy_embedding }
known_faces = {
    "Thang ": np.load(BASE_DIR / "known_embeddings" / "Ha Huu Thang.npy")
}

# ===== Threshold để coi là match =====
SIMILARITY_THRESHOLD = 0.6

# ===== Open camera =====
cap = cv2.VideoCapture(0)

while True:
    ret, frame = cap.read()
    if not ret: break

    # 1) Detect faces
    faces = detector.detect(frame)

    for f in faces:
        bbox = f["bbox"]         # [x1, y1, x2, y2]
        landmarks = f["landmarks"]  # facial landmarks

        # 2) Extract embedding normalized
        emb = recognizer.get_normalized_embedding(frame, landmarks)

        # 3) Compare with known faces
        best_name = "Unknown"
        best_score = -1

        for name, db_emb in known_faces.items():
            score = compute_similarity(emb, db_emb)
            if score > best_score:
                best_score = score
                best_name = name

        if best_score < SIMILARITY_THRESHOLD:
            best_name = "Unknown"

        # 4) Draw result
        x1, y1, x2, y2 = map(int, bbox)
        cv2.rectangle(frame, (x1,y1), (x2,y2), (0,255,0), 2)
        cv2.putText(frame, f"{best_name} {best_score:.2f}",
                    (x1, y1 - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,0), 2)

    cv2.imshow("UniFace Recognition Test", frame)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cap.release()
cv2.destroyAllWindows()
