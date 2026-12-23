"""Cheap face-quality measurements used to skip crops that cannot be recognized reliably.

Three signals, all computed from what RetinaFace already returned (no extra model):

* ``size_px``   - the short side of the face box in pixels of the crop that was analysed;
* ``sharpness`` - variance of the Laplacian of the grayscale face box resized to ``SHARPNESS_SIDE`` square
  (resizing first makes the number independent of how large the face is: it measures blur, not size);
* ``yaw_ratio`` - horizontal offset of the nose from the midpoint of the eyes, divided by the distance
  between the eyes. 0 is frontal, about 0.5 is a ~45 degree turn, > 0.8 is close to profile.

``tools/bench/face_eval.py`` measures how much each signal improves FAR/FRR and picks the defaults in
``settings`` (``FACE_MIN_FACE_PX``, ``FACE_MIN_SHARPNESS``, ``FACE_MAX_YAW``).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

SHARPNESS_SIDE = 64


@dataclass(frozen=True, slots=True)
class FaceQuality:
    size_px: float
    sharpness: float
    yaw_ratio: float


def sharpness(image: np.ndarray, bbox: tuple[float, float, float, float]) -> float:
    """Variance of the Laplacian over the face box, after resizing it to ``SHARPNESS_SIDE`` square."""
    h, w = image.shape[:2]
    x1, y1, x2, y2 = bbox
    x1, y1 = max(0, int(round(x1))), max(0, int(round(y1)))
    x2, y2 = min(w, int(round(x2))), min(h, int(round(y2)))
    if x2 - x1 < 2 or y2 - y1 < 2:
        return 0.0
    crop = image[y1:y2, x1:x2]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    gray = cv2.resize(gray, (SHARPNESS_SIDE, SHARPNESS_SIDE), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def yaw_ratio(landmarks: np.ndarray) -> float:
    """``|nose_x - mid_eyes_x| / eye_distance`` from the 5 RetinaFace landmarks (eyes, nose, mouth corners)."""
    pts = np.asarray(landmarks, dtype=np.float64).reshape(-1, 2)
    left_eye, right_eye, nose = pts[0], pts[1], pts[2]
    eye_dist = float(np.hypot(*(right_eye - left_eye)))
    if eye_dist < 1e-6:
        return float("inf")
    return float(abs(nose[0] - (left_eye[0] + right_eye[0]) / 2.0) / eye_dist)


def assess(image: np.ndarray, bbox: tuple[float, float, float, float], landmarks: np.ndarray) -> FaceQuality:
    x1, y1, x2, y2 = bbox
    return FaceQuality(
        size_px=float(min(x2 - x1, y2 - y1)),
        sharpness=sharpness(image, bbox),
        yaw_ratio=yaw_ratio(landmarks),
    )
