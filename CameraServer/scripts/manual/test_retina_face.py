import cv2
from uniface import RetinaFace

# Khởi tạo detector
detector = RetinaFace()

# Mở webcam
cap = cv2.VideoCapture(0)

if not cap.isOpened():
    print("Không mở được webcam")
    exit()

# Tên chuẩn cho 5 landmarks
LANDMARK_NAMES = [
    "left_eye",
    "right_eye",
    "nose",
    "mouth_left",
    "mouth_right"
]

while True:
    ret, frame = cap.read()
    if not ret:
        break

    # Detect khuôn mặt
    faces = detector.detect(frame)

    if faces is not None:
        for face in faces:
            # -------- Bounding box --------
            x1, y1, x2, y2 = face["bbox"].astype(int)
            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)

            # -------- Landmarks --------
            landmarks = face["landmarks"]  # shape (5, 2)

            for idx, (x, y) in enumerate(landmarks):
                x, y = int(x), int(y)

                # vẽ landmark
                cv2.circle(frame, (x, y), 3, (0, 0, 255), -1)

                # ghi tên landmark
                cv2.putText(
                    frame,
                    LANDMARK_NAMES[idx],
                    (x + 3, y - 3),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.35,
                    (255, 0, 0),
                    1
                )

            # (tuỳ chọn) vẽ confidence
            conf = face.get("confidence", 0)
            cv2.putText(
                frame,
                f"{conf:.2f}",
                (x1, y1 - 5),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 0),
                1
            )

    cv2.imshow("UniFace RetinaFace Webcam", frame)

    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cap.release()
cv2.destroyAllWindows()
