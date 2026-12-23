# Camera clients

Two ways to feed a camera into Camera-AI. Both need the camera's UUID and its **device token**
(website → Dashboard → edit camera → "Tạo token thiết bị"; shown once, a new one invalidates the old).
Prefer env vars for the token (`CAMERA_DEVICE_TOKEN`): command-line flags are visible in the process list.
The scripts read `CAMERA_ID`, `CAMERA_DEVICE_TOKEN`, `CAMERA_SERVER`, `CAMERA_RTSP_SERVER` and `FFMPEG` from the
repo-root `.env` (the one config file of the repo; nothing else is taken from it). Real env vars and flags win.

| Client | Transport | Server side | Bandwidth at 640x360@15 fps |
|---|---|---|---|
| `camera1.py`, `camera2.py`, `camera1_video.py` | JPEG frames over WebSocket `/ws_camera/{id}` | API (`PIPELINE_MODE=legacy_ws`) | ≈ 3.2 Mbit/s (JPEG q80) |
| `camera_rtsp.py` | H.264 over RTSP (ffmpeg) | MediaMTX `cam/<id>` (`PIPELINE_MODE=media_server`) | ≈ 0.7 Mbit/s (800k) |

## `camera_rtsp.py` (H.264 → MediaMTX)

Needs `ffmpeg` on PATH (or `--ffmpeg PATH`) and OpenCV only for webcams.

```bash
export CAMERA_ID=<camera uuid> CAMERA_DEVICE_TOKEN=<device token>
export CAMERA_RTSP_SERVER=rtsp://<server>:8554        # default rtsp://127.0.0.1:8554

python Clients/camera_rtsp.py --source Clients/storage/clip.mp4 --start 50   # video file, looped
python Clients/camera_rtsp.py --source 0                                     # webcam index (OpenCV)
python Clients/camera_rtsp.py --source "ffmpeg:-f v4l2 -i /dev/video0"       # any ffmpeg input (Linux V4L2)
python Clients/camera_rtsp.py --source 'ffmpeg:-f dshow -i video=Integrated Camera'   # Windows DirectShow
```

Encoding: `libx264 -preset ultrafast -tune zerolatency`, GOP = 1 s (`-g <fps>`), `--bitrate` (default
`800k`), `--size` (default `640x360`, `''` keeps the source size), `--fps` (default 15). The stream is
published to `rtsp://camera:<token>@<server>/cam/<camera id>` over TCP. MediaMTX asks the API whether
the token belongs to that camera; a refused token (RTSP 401) stops the client with exit code 2, any
other failure is retried with exponential backoff (1 s … 30 s, reset after 30 s of streaming).
The token is redacted from everything the script prints.

Check that the stream is live (token from `POST /cameras/{id}/stream-token`, valid 60 s to connect):

```bash
ffplay -rtsp_transport tcp "rtsp://<server>:8554/cam/<camera id>?token=<stream token>"
```

Pass a viewer token as `?token=`, not as `user:token@` in the URL: ffmpeg truncates URL credentials to
127 characters and stream tokens are longer.

## Raspberry Pi

The Pi's hardware H.264 encoder does the work; nothing is re-encoded on the CPU.

**Option A: `rpicam-vid` piped into `camera_rtsp.py`** (Raspberry Pi OS Bookworm, camera module):

```bash
sudo apt install -y ffmpeg python3
rpicam-vid -t 0 -n --codec h264 --inline --width 1280 --height 720 --framerate 15 \
    --intra 15 --bitrate 1500000 -o - \
  | CAMERA_ID=<uuid> CAMERA_DEVICE_TOKEN=<token> CAMERA_RTSP_SERVER=rtsp://<server>:8554 \
    python3 Clients/camera_rtsp.py --source -
```

`--source -` reads H.264 from stdin and publishes it with `-c:v copy`. `--inline` repeats SPS/PPS
before every keyframe so a reconnect can resume mid-stream; `--intra` sets the GOP. Older OS images
call the tool `libcamera-vid` (same flags). USB webcams on a Pi: `--source "ffmpeg:-f v4l2 -i /dev/video0"`
(encodes with libx264 on the CPU: keep 640x360 or use `-c:v h264_v4l2m2m` by hand).

**Option B: MediaMTX on the Pi.** Run the MediaMTX arm64/armv7 binary on the Pi with a path whose
`source: rpiCamera` (MediaMTX drives the camera and the hardware encoder itself) and forward it to the
server, e.g. in the Pi's `mediamtx.yml`:

```yaml
paths:
  cam:
    source: rpiCamera
    rpiCameraWidth: 1280
    rpiCameraHeight: 720
    rpiCameraFPS: 15
    forward:
      - dest: rtsp://camera:<device token>@<server>:8554/cam/<camera uuid>
```

Run the Pi client as a systemd service (`Restart=always`) so it comes back after a reboot or network loss.

## WebSocket clients (legacy)

```bash
python Clients/camera1.py --camera-id <uuid>          # webcam index 1 (--webcam N)
python Clients/camera2.py --camera-id <uuid>          # webcam index 0
python Clients/camera1_video.py --camera-id <uuid> --video storage/clip.mp4
```

`--server` (env `CAMERA_SERVER`, default `ws://127.0.0.1:8000`), `--token` (env `CAMERA_DEVICE_TOKEN`).
