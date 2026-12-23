import cv2

from app.ai.trackers.track import Track


class FrameDrawer:
    def __init__(
        self,
        font=cv2.FONT_HERSHEY_SIMPLEX,
        font_scale: float = 0.6,
        thickness: int = 2
    ):
        self.font = font
        self.font_scale = font_scale
        self.thickness = thickness
        self.color_default = (0, 255, 0)


    def draw_box(self, frame, box, box_color, name, name_color):
        box_color = self.getColor(box_color)
        name_color = self.getColor(name_color)

        x1, y1, x2, y2 = box

        cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, 2)
        cv2.putText(frame, name, (x1, max(y1 - 10, 0)), self.font, self.font_scale, name_color, self.thickness)


    def draw_track(self, frame, track: Track, label: str, box_color="Green", label_color="White"):
        self.draw_box(frame, track.bbox, box_color, label, label_color)


    def draw_fps(self, frame, fps: float):
        cv2.putText(
            frame,
            f"FPS: {fps:.1f}",
            (10, 30),
            self.font,
            self.font_scale + 0.4,
            (0, 255, 255),
            self.thickness,
        )


    def getColor(self, color_name: str):
            color_map = {
                "red":     (0, 0, 255),
                "green":   (0, 255, 0),
                "blue":    (255, 0, 0),
                "yellow":  (0, 255, 255),
                "white":   (255, 255, 255),
                "black":   (0, 0, 0),
                "orange":  (0, 165, 255),
                "purple":  (255, 0, 255),
            }

            key = color_name.strip().lower()
            return color_map.get(key, self.color_default)
