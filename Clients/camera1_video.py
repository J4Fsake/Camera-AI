"""Video-file camera simulator: loops a video and pushes JPEG frames over an authenticated WebSocket.

    python Clients/camera1_video.py --camera-id <uuid> --token <device token> [--video PATH] [--start 50]
"""
import asyncio

import cv2

from camera_common import build_parser, connect, exit_if_auth_failed, validate_args

FPS_SEND = 10                  # FPS gửi lên server (if the file has no FPS)


async def send_loop(args):
    while True:
        try:
            async with connect(args, max_size=None) as ws:
                cap = cv2.VideoCapture(args.video)

                if not cap.isOpened():
                    raise RuntimeError(f"Cannot open video: {args.video}")

                cap.set(cv2.CAP_PROP_POS_MSEC, args.start * 1000)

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
            exit_if_auth_failed(e)
            print("Connection error, reconnect in 1s:", e)
            await asyncio.sleep(1)


if __name__ == "__main__":
    parser = build_parser("Video-file camera simulator", default_camera_id="b457b16c-5bf8-4416-8a20-1650b989e0eb")
    # Relative to the current directory.
    parser.add_argument("--video", default="storage/ronaldo_video_1.mp4", help="Video file to loop")
    parser.add_argument("--start", type=float, default=50, help="Start offset in seconds")
    args = parser.parse_args()
    validate_args(parser, args)
    asyncio.run(send_loop(args))
