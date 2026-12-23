import os
import threading

import numpy as np

from app.ai.recognizers.face_gallery import FaceGallery
from app.core.config import KNOWN_FACE_EMBEDDINGS_PATH


class FaceRecognitionService:
    """Per-camera ``FaceGallery`` cache built from the ``.npy`` files on disk.

    Galleries are immutable: every change builds a new one and replaces the cache entry, and the
    recorder picks it up with an atomic swap (``StreamRecorder.update_embeddings``).
    """

    def __init__(self, face_embedding_service):
        self._galleries: dict[str, FaceGallery] = {}
        self._lock = threading.Lock()
        self.face_embedding_service = face_embedding_service

    def get_gallery(self, camera_id: str) -> FaceGallery:
        with self._lock:
            return self._galleries.get(camera_id) or FaceGallery.empty()

    def load_embeddings(self, camera_id: str) -> FaceGallery:
        """(Re)build the camera's gallery from ALL persons (multi .npy / person)."""
        embeddings = self.face_embedding_service.load_camera_embeddings(camera_id)
        gallery = FaceGallery.from_mapping(embeddings)

        with self._lock:
            self._galleries[camera_id] = gallery
        return gallery

    def reload_one_person_embedding(self, camera_id: str, person_name: str) -> FaceGallery:
        """Rebuild the gallery with ONE person's embeddings re-read from disk (removed if none left)."""
        person_dir = os.path.join(KNOWN_FACE_EMBEDDINGS_PATH, camera_id, person_name)

        embeddings = []
        if os.path.isdir(person_dir):
            for file in sorted(os.listdir(person_dir)):
                if file.endswith(".npy"):
                    embeddings.append(np.load(os.path.join(person_dir, file)).astype(np.float32))

        with self._lock:
            current = self._galleries.get(camera_id) or FaceGallery.empty()
            gallery = current.replace_person(person_name, embeddings)
            self._galleries[camera_id] = gallery
        return gallery
