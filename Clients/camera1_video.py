import asyncio
import cv2
import websockets
import os

SERVER_WS = "ws://127.0.0.1:8000/ws_camera/b457b16c-5bf8-4416-8a20-1650b989e0eb"

VIDEO_PATH = r"storage\ronaldo_video_1.mp4"   # 👈 đường dẫn video của bạn
FPS_SEND = 10                  # FPS gửi lên server


async def send_loop():
    while True:
        try:
            async with websockets.connect(SERVER_WS, max_size=None) as ws:
                cap = cv2.VideoCapture(VIDEO_PATH)

                if not cap.isOpened():
                    raise RuntimeError(f"Cannot open video: {VIDEO_PATH}")
                
                START_SECOND = 50
                cap.set(cv2.CAP_PROP_POS_MSEC, START_SECOND * 1000)

                print("Connected to server, streaming video...")

                fps = cap.get(cv2.CAP_PROP_FPS)
                delay = 1 / fps if fps > 0 else 1 / FPS_SEND

                while True:
                    ret, frame = cap.read()

                    # Nếu video kết thúc → quay lại từ đầu
                    if not ret:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        await asyncio.sleep(0.1)
                        continue

                    # Optional processing
                    frame = cv2.resize(frame, (640, 360))

                    # Encode JPEG
                    _, buf = cv2.imencode(
                        ".jpg",
                        frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), 80]
                    )

                    await ws.send(buf.tobytes())
                    await asyncio.sleep(delay)

        except Exception as e:
            print("Connection error, reconnect in 1s:", e)
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(send_loop())
