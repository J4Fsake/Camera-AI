import asyncio
import cv2
import websockets

SERVER_WS = "ws://127.0.0.1:8000/ws_camera/b457b16c-5bf8-4416-8a20-1650b989e0eb"  # camera_id in path

async def send_loop():
    while True:
        try:
            async with websockets.connect(SERVER_WS, max_size=None) as ws:
                cap = cv2.VideoCapture(1)  # 0 or index
                print("Connected to server")
                while True:
                    ret, frame = cap.read()
                    if not ret:
                        await asyncio.sleep(0.1)
                        continue
                    # optional resize for bandwidth

                    frame = cv2.flip(frame, 1)

                    frame = cv2.resize(frame, (640, 360))
                    # encode jpeg
                    _, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                    await ws.send(buf.tobytes())
                    await asyncio.sleep(1/30)  # send at ~15 fps
        except Exception as e:
            print("Connection error, reconnect in 1s:", e)
            await asyncio.sleep(1)

if __name__ == "__main__":
    asyncio.run(send_loop())
