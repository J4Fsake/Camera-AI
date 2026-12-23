"""Load the repo-root ``.env`` (the one config file of the whole repo) into ``os.environ``.

Only the camera clients' own keys are taken (``CAMERA_*``, ``FFMPEG``), so the server's secrets in the
same file never end up in a client process. Real environment variables win (they are not overwritten).
No dependency: a plain ``KEY=value`` parser (``#`` comments, optional quotes, ``export`` prefix).
"""

import os
from pathlib import Path

REPO_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
CLIENT_PREFIXES = ("CAMERA_", "FFMPEG")


def load_repo_env(path: Path = REPO_ENV_FILE) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key.startswith(CLIENT_PREFIXES):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if value:
            os.environ.setdefault(key, value)


load_repo_env()
