import numpy as np
from typing import Dict, List, Optional
from uniface import RetinaFace, ArcFace


class FaceRecognizer:
    def __init__(
        self,
        known_faces_embeddings: Dict[str, List[np.ndarray]],
        threshold: float = 0.5
    ):
        self.detector = RetinaFace()
        self.recognizer = ArcFace()
        self.threshold = threshold
        self.known_faces_embeddings = known_faces_embeddings

    @staticmethod
    def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        return float(np.dot(a, b))  # đã normalize

    def recognize_face_in_bbox(
        self,
        frame: np.ndarray,
        bbox: tuple
    ) -> Optional[Dict]:

        x1, y1, x2, y2 = bbox
        h, w = frame.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)

        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return None

        faces = self.detector.detect(crop)
        if not faces:
            return None

        face = max(
            faces,
            key=lambda f: (f["bbox"][2] - f["bbox"][0]) *
                          (f["bbox"][3] - f["bbox"][1])
        )

        query_emb = self.recognizer.get_normalized_embedding(
            crop,
            face["landmarks"]
        ).astype(np.float32)

        best_name = "Unknown"
        best_score = -1.0

        # 🔥 SO SÁNH VỚI TẤT CẢ EMBEDDINGS
        for name, emb_list in self.known_faces_embeddings.items():
            for known_emb in emb_list:
                score = self.cosine_similarity(query_emb, known_emb)
                if score > best_score:
                    best_score = score
                    best_name = name

        if best_score < self.threshold:
            return None

        return {
            "name": best_name,
            "score": round(best_score, 3)
        }
