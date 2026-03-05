import os
import threading
import numpy as np

from app.core.config import KNOWN_FACE_EMBEDDINGS_PATH


class FaceRecognitionService:
    def __init__(self, face_embedding_service):
        self._faces_embedding_cache = {}
        self._lock = threading.Lock()
        self.face_embedding_service = face_embedding_service


    def get_embeddings(self, camera_id: str):
        with self._lock:
            return self._faces_embedding_cache.get(camera_id, {})


    def load_embeddings(self, camera_id: str):
        """
        Load ALL embeddings of ALL persons (multi .npy / person)
        """
        embeddings = self.face_embedding_service.load_camera_embeddings(camera_id)

        with self._lock:
            self._faces_embedding_cache[camera_id] = embeddings


    def reload_one_person_embedding(self, camera_id: str, person_name: str):
        """
        Reload embeddings of ONE person (multiple .npy files)
        """
        person_dir = os.path.join(
            KNOWN_FACE_EMBEDDINGS_PATH,
            camera_id,
            person_name
        )

        with self._lock:
            camera_cache = self._faces_embedding_cache.get(camera_id, {}).copy()

            if not os.path.isdir(person_dir):
                camera_cache.pop(person_name, None)
            else:
                embeddings = []

                for file in os.listdir(person_dir):
                    if file.endswith(".npy"):
                        emb_path = os.path.join(person_dir, file)
                        emb = np.load(emb_path).astype(np.float32)
                        embeddings.append(emb)

                if embeddings:
                    camera_cache[person_name] = embeddings
                else:
                    camera_cache.pop(person_name, None)

            self._faces_embedding_cache[camera_id] = camera_cache
