import sys
import os
import cv2
from uniface.detection import RetinaFace

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))


from app.utils.frame_drawer import FrameDrawer

drawer = FrameDrawer()

detector = RetinaFace(
    conf_thresh=0.5,
    nms_thresh=0.4,
)


cap = cv2.VideoCapture(0)

while True:
    ret, frame = cap.read()

    if not ret: break

    faces = detector.detect(frame)

    for face in faces:
        x1, y1, x2, y2 = map(int, face["bbox"])

        
        drawer.draw_box(frame, (x1, y1, x2, y2), "Green", "Person", "White")

    cv2.imshow("UniFace - Face Recognition Test", frame)

    if cv2.waitKey(1) & 0xFF == 27:  # ESC
        break

cap.release()
cv2.destroyAllWindows()