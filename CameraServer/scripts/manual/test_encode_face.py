import os
import cv2
import numpy as np
from pathlib import Path
from uniface import RetinaFace, ArcFace

# ===== Init UniFace models =====
detector = RetinaFace()
recognizer = ArcFace()

# CameraServer/ — paths below do not depend on the current working directory.
BASE_DIR = Path(__file__).resolve().parents[2]
KNOWN_FACES_DIR = str(BASE_DIR / "storage" / "known_faces" / "b457b16c-5bf8-4416-8a20-1650b989e0eb")
OUTPUT_DIR = str(BASE_DIR / "known_embeddings")

os.makedirs(OUTPUT_DIR, exist_ok=True)

for person_name in os.listdir(KNOWN_FACES_DIR):
    person_dir = os.path.join(KNOWN_FACES_DIR, person_name)
    if not os.path.isdir(person_dir):
        continue

    embeddings = []

    for img_name in os.listdir(person_dir):
        img_path = os.path.join(person_dir, img_name)

        img = cv2.imread(img_path)
        if img is None:
            continue

        # 1) Detect faces
        faces = detector.detect(img)
        if len(faces) == 0:
            print(f"❌ No face found in {img_path}")
            continue

        # 2) Lấy face lớn nhất
        face = max(
            faces,
            key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1])
        )

        landmarks = face["landmarks"]

        # 3) Extract normalized embedding
        emb = recognizer.get_normalized_embedding(img, landmarks)
        embeddings.append(emb)

    if embeddings:
        # 4) Lấy embedding trung bình (ổn định hơn)
        mean_embedding = np.mean(embeddings, axis=0)

        # 5) Lưu file .npy
        out_path = os.path.join(OUTPUT_DIR, f"{person_name}.npy")
        np.save(out_path, mean_embedding)

        print(f"✅ Saved embedding for {person_name}: {out_path}")
    else:
        print(f"⚠️ No valid face for {person_name}")
