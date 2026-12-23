import os
import cv2
import numpy as np
from typing import Dict, List
from uniface import RetinaFace, ArcFace

from app.services.file_service import FileLoader
from app.core.config import KNOWN_FACES_PATH, KNOWN_FACE_EMBEDDINGS_PATH


class FaceEmbeddingService:
    def __init__(self):
        # Models are loaded on first use so the app (and tests) can start without them.
        self._detector = None
        self._recognizer = None

    @property
    def detector(self):
        if self._detector is None:
            self._detector = RetinaFace()
        return self._detector

    @property
    def recognizer(self):
        if self._recognizer is None:
            self._recognizer = ArcFace()
        return self._recognizer

    def embedding(self, camera_id: str, person_name: str) -> str:
        faces_dir = os.path.join(KNOWN_FACES_PATH, camera_id, person_name)
        person_emb_dir = os.path.join(
            KNOWN_FACE_EMBEDDINGS_PATH,
            camera_id,
            person_name
        )

        if not FileLoader.isExist(faces_dir):
            raise ValueError("Person folder not found")

        os.makedirs(person_emb_dir, exist_ok=True)

        has_valid_embedding = False

        for file in os.listdir(faces_dir):
            if not file.lower().endswith((".jpg", ".jpeg", ".png")):
                continue

            img_path = os.path.join(faces_dir, file)
            img = cv2.imread(img_path)
            if img is None:
                continue

            faces = self.detector.detect(img)
            if not faces:
                continue

            face = max(
                faces,
                key=lambda f: (f["bbox"][2] - f["bbox"][0]) *
                              (f["bbox"][3] - f["bbox"][1])
            )

            emb = self.recognizer.get_normalized_embedding(
                img,
                face["landmarks"]
            ).astype(np.float32)

            emb_path = os.path.join(
                person_emb_dir,
                f"{os.path.splitext(file)[0]}.npy"
            )

            np.save(emb_path, emb[0])
            has_valid_embedding = True

        # ❌ Không còn ảnh hợp lệ → xóa toàn bộ embedding
        if not has_valid_embedding:
            if os.path.isdir(person_emb_dir):
                for f in os.listdir(person_emb_dir):
                    os.remove(os.path.join(person_emb_dir, f))
                os.rmdir(person_emb_dir)

            return ""

        return person_emb_dir

    def load_camera_embeddings(self, camera_id: str) -> Dict[str, List[np.ndarray]]:
        """
        Load embedding dạng:
        {
            "Thang": [emb1, emb2, emb3],
            "Nam":   [emb1, emb2]
        }
        """
        camera_dir = os.path.join(KNOWN_FACE_EMBEDDINGS_PATH, camera_id)
        if not FileLoader.isExist(camera_dir):
            return {}

        face_db: Dict[str, List[np.ndarray]] = {}

        for person_name in os.listdir(camera_dir):
            person_dir = os.path.join(camera_dir, person_name)
            if not os.path.isdir(person_dir):
                continue

            embeddings = []
            for file in os.listdir(person_dir):
                if file.endswith(".npy"):
                    emb = np.load(os.path.join(person_dir, file))
                    embeddings.append(emb)

            if embeddings:
                face_db[person_name] = embeddings

        return face_db
