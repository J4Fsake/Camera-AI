import threading
from typing import Dict

from app.services.streamming_service import StreamRecorder

class CameraManager:
    def __init__(self, zone_service, face_recognition_service):
        self.recorders: Dict[str, StreamRecorder] = {}
        self.lock = threading.Lock()
        self.zone_service = zone_service
        self.face_recognition_service = face_recognition_service

    def get_or_create(self, camera_id: str) -> StreamRecorder:
        with self.lock:
            if camera_id not in self.recorders:
                r = StreamRecorder(camera_id)
                r.zone_service = self.zone_service
                r.face_recognition_service = self.face_recognition_service
                r.load_zones()
                r.update_zones()
                r.load_embeddings()
                r.update_embeddings()
                self.recorders[camera_id] = r
            return self.recorders[camera_id]

    def all_camera_ids(self):
        with self.lock:
            return list(self.recorders.keys())

    def stop_all(self):
        with self.lock:
            for r in self.recorders.values():
                r.stop()
