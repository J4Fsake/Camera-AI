import sys
import cv2
import os

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.ai.detectors.yolo_detector import Yolo_Detect
from app.utils.frame_drawer import FrameDrawer

drawer = FrameDrawer()
model = Yolo_Detect(model_path=r"app\models\Yolo\best.onnx", confidence_threshold=0.4)

img_path = r'unit_test\test_images\test.png'
img = cv2.imread(img_path)

results = model.detect(img)

for det in results:
    x1, y1, x2, y2 = det["bbox"]
    conf = det["conf"]
    label = f"{conf:.2f}"
    drawer.draw_box(img, (x1, y1, x2, y2), 'Green', label, 'White')

cv2.imshow("Result", img)
cv2.waitKey(0)
cv2.destroyAllWindows()