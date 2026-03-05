from deep_sort_realtime.deepsort_tracker import DeepSort

class DeepSortWrapper:
    def __init__(self,
                 max_age: int = 30,
                 n_init: int = 3,
                 max_cosine_distance: float = 0.2,
                 nn_budget: int = None,
                 embedder: str = 'mobilenet'):
        """
        Wrapper dễ sử dụng cho DeepSORT.
        """
        self.tracker = DeepSort(max_age=max_age,
                                n_init=n_init,
                                max_cosine_distance=max_cosine_distance,
                                nn_budget=nn_budget,
                                embedder=embedder)

    def update(self, detections: list[dict], img=None):
        """
        Cập nhật tracker với detections và trả về tracked objects.
        
        detections: list of dict
            {
                "bbox": (x1, y1, x2, y2),
                "conf": float,
                "cls": int
            }
        """
        if len(detections) == 0:
            return []

        # Chuẩn bị detections cho DeepSORT
        dets_for_tracker = [
            ([det["bbox"][0], det["bbox"][1], det["bbox"][2], det["bbox"][3]],
             det["conf"],
             det["cls"])
            for det in detections
        ]

        # Cập nhật tracker
        tracks = self.tracker.update_tracks(dets_for_tracker, frame=img)

        # Chuyển về dạng list dict quen thuộc
        tracked_objects = []
        for track in tracks:
            if not track.is_confirmed():
                continue
            track_id = track.track_id
            x1, y1, x2, y2 = track.to_ltrb()
            conf = track.get_det_conf()
            
            if conf is None: continue

            cls = track.get_det_class()
            x1, y1, x2, y2 = map(int, (x1, y1, x2, y2))

            tracked_objects.append({
                "bbox": (x1, y1, x2, y2),
                "track_id": track_id,
                "conf": conf,
                "cls": cls
            })

        return tracked_objects

    def reset(self):
        """
        Reset tracker (xóa tất cả tracks hiện tại)
        """
        self.tracker.reset_tracks()
