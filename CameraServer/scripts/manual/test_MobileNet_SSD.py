import sys
import cv2
from pathlib import Path

# CameraServer/ — paths below do not depend on the current working directory.
BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.append(str(BASE_DIR))


from app.ai.detectors.mobilenet_detector import MobileNetSSD_Detect
from app.utils.frame_drawer import FrameDrawer

drawer = FrameDrawer()
model = MobileNetSSD_Detect(
    model_path=str(BASE_DIR / "app" / "models" / "MobileNet_SSD" / "best_model.pth"),
    device='cpu',
    conf_threshold=0.2,
    iou_threshold=0.5
)

img_path = str(BASE_DIR / "scripts" / "manual" / "test_images" / "test.png")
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