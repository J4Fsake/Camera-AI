"""H.264 camera client (P2-1): pushes a webcam, a video file or a hardware-encoded H.264 stream to
MediaMTX over RTSP with ffmpeg, reconnecting with backoff.

    # video file, looped (ffmpeg reads it directly)
    python Clients/camera_rtsp.py --camera-id <uuid> --source Clients/storage/video.mp4
    # webcam by OpenCV index (frames are piped raw into ffmpeg)
    python Clients/camera_rtsp.py --camera-id <uuid> --source 0
    # any ffmpeg input, e.g. a V4L2 device on Linux
    python Clients/camera_rtsp.py --camera-id <uuid> --source "ffmpeg:-f v4l2 -i /dev/video0"
    # Raspberry Pi: H.264 from the hardware encoder on stdin, copied without re-encoding
    rpicam-vid -t 0 -n --codec h264 --inline --width 1280 --height 720 --framerate 15 -o - \\
        | python Clients/camera_rtsp.py --camera-id <uuid> --source -

Credentials (flag or env var, like the WebSocket clients):

    --server     CAMERA_RTSP_SERVER   default rtsp://127.0.0.1:8554
    --camera-id  CAMERA_ID
    --token      CAMERA_DEVICE_TOKEN  (prefer the env var)

The stream goes to ``rtsp://camera:<device token>@host:8554/cam/<camera id>``; MediaMTX asks the API
(``POST /internal/mediamtx/auth``) whether the token belongs to that camera. ffmpeg only accepts the
credential inside the URL, so it is visible in the process list of this machine; it is redacted from
everything this script prints. A rejected token (RTSP 401) stops the client instead of retrying.
"""

import argparse
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

import repo_env  # noqa: F401  (CAMERA_* / FFMPEG from the repo-root .env, before argparse reads them)

AUTH_FAILED = re.compile(r"\b(401|403)\b|Unauthorized|Forbidden", re.IGNORECASE)
BACKOFF_MAX = 30.0
STABLE_AFTER = 30.0  # a run this long resets the backoff


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--server", default=os.environ.get("CAMERA_RTSP_SERVER", "rtsp://127.0.0.1:8554"),
                   help="MediaMTX RTSP base URL (env CAMERA_RTSP_SERVER)")
    p.add_argument("--camera-id", default=os.environ.get("CAMERA_ID", ""), help="camera UUID (env CAMERA_ID)")
    p.add_argument("--token", default=os.environ.get("CAMERA_DEVICE_TOKEN", ""),
                   help="device token from the website (env CAMERA_DEVICE_TOKEN)")
    p.add_argument("--source", required=True,
                   help="video file | webcam index | '-' (H.264 on stdin) | 'ffmpeg:<input args>'")
    p.add_argument("--fps", type=float, default=15.0, help="output frame rate (GOP = 1 s)")
    p.add_argument("--size", default="640x360", help="output WxH ('' keeps the source size)")
    p.add_argument("--bitrate", default="800k", help="libx264 target bitrate")
    p.add_argument("--start", type=float, default=0.0, help="video file: start offset in seconds")
    p.add_argument("--no-loop", action="store_true", help="video file: stop at the end instead of looping")
    p.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"), help="ffmpeg executable")
    p.add_argument("--max-retries", type=int, default=0, help="give up after N failed runs (0 = never)")
    return p


def validate(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        args.camera_id = str(uuid.UUID(args.camera_id))
    except (ValueError, TypeError):
        parser.error("--camera-id (or CAMERA_ID) must be the camera's UUID")
    if not args.token:
        parser.error("--token (or CAMERA_DEVICE_TOKEN) is required: create one in the website's camera dialog")
    parts = urlsplit(args.server)
    if parts.scheme not in ("rtsp", "rtsps") or not parts.hostname:
        parser.error("--server must look like rtsp://host:8554")
    if args.size:
        try:
            args.width, args.height = (int(v) for v in args.size.lower().split("x"))
        except ValueError:
            parser.error("--size must be WxH, e.g. 640x360")
    else:
        args.width = args.height = None


def publish_url(args: argparse.Namespace) -> str:
    parts = urlsplit(args.server)
    netloc = f"camera:{quote(args.token, safe='')}@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    return f"{parts.scheme}://{netloc}/cam/{args.camera_id}"


def bits_per_second(bitrate: str) -> int:
    """'800k' -> 800000, '1.5M' -> 1500000, '500000' -> 500000."""
    b = bitrate.strip().lower()
    mult = {"k": 1_000, "m": 1_000_000}.get(b[-1:])
    return int(float(b[:-1]) * mult) if mult else int(b)


def encoder_args(fps: float, bitrate: str, size=None) -> list:
    """libx264 settings for live ingest: no B-frames, 1 s GOP, constant-ish bitrate."""
    vf = [f"fps={fps:g}"]
    if size and size[0]:
        vf.insert(0, f"scale={size[0]}:{size[1]}")
    return [
        "-vf", ",".join(vf),
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
        "-g", str(max(1, round(fps))), "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", str(bits_per_second(bitrate) * 2),
        "-an",
    ]


def output_args(url: str) -> list:
    return ["-f", "rtsp", "-rtsp_transport", "tcp", url]


class Source:
    """Builds the ffmpeg input arguments and, for a webcam, feeds raw frames into ffmpeg's stdin."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cap = None
        src = args.source
        if src == "-":
            self.kind = "stdin"
        elif src.startswith("ffmpeg:"):
            self.kind = "ffmpeg"
        elif src.isdigit():
            self.kind = "webcam"
        elif Path(src).is_file():
            self.kind = "file"
        else:
            sys.exit(f"--source: not a file, webcam index, '-' or 'ffmpeg:...': {src}")

    def command(self, url: str) -> list:
        a = self.args
        base = [a.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        size = (a.width, a.height)
        if self.kind == "file":
            loop = [] if a.no_loop else ["-stream_loop", "-1"]
            inp = ["-re", *loop, "-ss", f"{a.start:g}", "-i", a.source]
            return [*base, *inp, *encoder_args(a.fps, a.bitrate, size), *output_args(url)]
        if self.kind == "ffmpeg":
            return [*base, *shlex.split(a.source[len("ffmpeg:"):]), *encoder_args(a.fps, a.bitrate, size),
                    *output_args(url)]
        if self.kind == "stdin":
            # Already H.264 (hardware encoder): no re-encode. -nostdin must go, ffmpeg reads stdin.
            base.remove("-nostdin")
            return [*base, "-fflags", "+genpts", "-use_wallclock_as_timestamps", "1", "-f", "h264", "-i", "pipe:0",
                    "-c:v", "copy", "-an", *output_args(url)]
        # webcam: raw BGR frames on stdin, timestamped when they arrive
        w, h = self._open_webcam()
        base.remove("-nostdin")
        inp = ["-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-use_wallclock_as_timestamps", "1",
               "-i", "pipe:0"]
        return [*base, *inp, *encoder_args(a.fps, a.bitrate, size), *output_args(url)]

    def _open_webcam(self):
        import cv2  # only needed for webcams

        if self.cap is None:
            self.cap = cv2.VideoCapture(int(self.args.source))
            if not self.cap.isOpened():
                sys.exit(f"cannot open webcam {self.args.source}")
        ok, frame = self.cap.read()
        if not ok:
            sys.exit(f"webcam {self.args.source} returned no frame")
        self._first = frame
        return frame.shape[1], frame.shape[0]

    def feed(self, proc: subprocess.Popen, stop: threading.Event) -> None:
        """Webcam only: write paced frames until ffmpeg exits or ``stop`` is set."""
        if self.kind != "webcam":
            return
        period = 1.0 / self.args.fps
        frame, next_t = self._first, time.monotonic()
        try:
            while not stop.is_set() and proc.poll() is None:
                proc.stdin.write(frame.tobytes())
                next_t += period
                delay = next_t - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                elif delay < -1.0:
                    next_t = time.monotonic()
                ok, frame = self.cap.read()
                if not ok:
                    print("[camera_rtsp] webcam read failed", file=sys.stderr)
                    break
        except (BrokenPipeError, OSError):
            pass  # ffmpeg exited; the main loop restarts it
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass


def redact(text: str, secrets: list) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def run_once(source: Source, args: argparse.Namespace) -> tuple:
    """Run ffmpeg until it exits. Returns (exit code, auth_failed)."""
    url = publish_url(args)
    cmd = source.command(url)
    secrets = [args.token, quote(args.token, safe="")]
    stdin = subprocess.PIPE if source.kind == "webcam" else (None if source.kind == "stdin" else subprocess.DEVNULL)
    proc = subprocess.Popen(cmd, stdin=stdin, stderr=subprocess.PIPE, text=True, errors="replace")
    stop = threading.Event()
    feeder = threading.Thread(target=source.feed, args=(proc, stop), daemon=True)
    feeder.start()
    auth_failed = False
    try:
        for line in proc.stderr:
            line = redact(line.rstrip(), secrets)
            if line:
                print(f"[ffmpeg] {line}", file=sys.stderr)
            if AUTH_FAILED.search(line):
                auth_failed = True
        code = proc.wait()
    except KeyboardInterrupt:
        stop.set()
        proc.terminate()
        proc.wait(timeout=5)
        raise
    finally:
        stop.set()
        feeder.join(timeout=2)
    return code, auth_failed


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    validate(parser, args)
    source = Source(args)
    target = f"{args.server.rstrip('/')}/cam/{args.camera_id}"
    backoff, failures = 1.0, 0
    print(f"[camera_rtsp] {source.kind} -> {target} ({args.size or 'source size'} @ {args.fps:g} fps, "
          f"{args.bitrate if source.kind != 'stdin' else 'copy'})", flush=True)
    while True:
        started = time.monotonic()
        try:
            code, auth_failed = run_once(source, args)
        except KeyboardInterrupt:
            print("[camera_rtsp] stopped")
            return
        if auth_failed:
            print("[camera_rtsp] MediaMTX refused the device token. Check --camera-id/--token, or create a "
                  "new token in the website.", file=sys.stderr)
            sys.exit(2)
        if code == 0 and source.kind == "file" and args.no_loop:
            print("[camera_rtsp] end of file")
            return
        if time.monotonic() - started > STABLE_AFTER:
            backoff, failures = 1.0, 0
        failures += 1
        if args.max_retries and failures > args.max_retries:
            sys.exit(f"[camera_rtsp] giving up after {failures - 1} retries")
        print(f"[camera_rtsp] ffmpeg exited ({code}); reconnecting in {backoff:.0f} s", file=sys.stderr)
        time.sleep(backoff)
        backoff = min(backoff * 2, BACKOFF_MAX)


if __name__ == "__main__":
    main()
