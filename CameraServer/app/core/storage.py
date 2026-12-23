"""Path safety for every storage endpoint.

All user-supplied path components (camera id, day, file and album names) must go through one of
the ``validate_*`` functions and then through :func:`safe_join`, which guarantees the final path
stays inside its storage root. Both raise :class:`InvalidPathError`; routes turn it into HTTP 400
with :func:`bad_request_on_invalid_path`.
"""

import re
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Iterator, Union

from fastapi import HTTPException


class InvalidPathError(ValueError):
    """A user-supplied path component is malformed or escapes its storage root."""


_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_VIDEO_FILE_RE = re.compile(r"record_[0-9]{6}\.mp4")
# \w is Unicode-aware for str patterns. "()" is allowed on top of the brief's set so files uploaded
# before P0-3 with names like "IMG_01 (1).jpg" can still be deleted; safe_join is the real guard.
_IMAGE_NAME_RE = re.compile(r"[\w\-. ()]+\.(?:jpg|jpeg|png)", re.IGNORECASE)
_ALBUM_NAME_RE = re.compile(r"[\w\-. ]{1,64}")
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_NAME_LENGTH = 255


def safe_join(base: Union[str, Path], *parts: str) -> Path:
    """Join ``parts`` onto ``base`` and return the resolved path.

    Raises :class:`InvalidPathError` if any part is empty, contains a backslash or NUL, is absolute /
    has a drive, or if the resolved result (symlinks followed) is not strictly inside ``base``.
    """
    root = Path(base).resolve()
    for part in parts:
        # Backslashes are rejected on every OS so behaviour matches Windows and Linux.
        if not isinstance(part, str) or not part or "\x00" in part or "\\" in part:
            raise InvalidPathError("Invalid path component")
        if (
            PurePosixPath(part).is_absolute()
            or PureWindowsPath(part).is_absolute()
            or PureWindowsPath(part).drive
            or part.startswith(("/", "\\"))
        ):
            raise InvalidPathError("Absolute paths are not allowed")

    target = root.joinpath(*parts).resolve()
    if target == root or not target.is_relative_to(root):
        raise InvalidPathError("Path escapes the storage root")
    return target


def validate_camera_id(value: str) -> str:
    """Camera ids are UUIDs (canonical 8-4-4-4-12 hex form). Returns the value unchanged."""
    if not isinstance(value, str):
        raise InvalidPathError("camera_id must be a UUID")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        raise InvalidPathError("camera_id must be a UUID") from None
    if str(parsed) != value.lower():
        raise InvalidPathError("camera_id must be a UUID")
    return value


def validate_day(value: str) -> str:
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        raise InvalidPathError("day must look like YYYY-MM-DD")
    return value


def validate_video_filename(value: str) -> str:
    if not isinstance(value, str) or not _VIDEO_FILE_RE.fullmatch(value):
        raise InvalidPathError("Invalid video file name")
    return value


def validate_image_name(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > MAX_NAME_LENGTH
        or not _IMAGE_NAME_RE.fullmatch(value)
        or ".." in value
        or value.startswith((".", " "))
    ):
        raise InvalidPathError("Invalid image name")
    return value


def validate_album_name(value: str) -> str:
    """Unicode letters, digits, space and ``-_.``; at most 64 chars; no ``..``, ``/`` or ``\\``.

    Leading/trailing spaces and dots are rejected too (Windows silently strips trailing ones, which
    would make the folder name differ from the requested one), as are Windows device names.
    """
    if (
        not isinstance(value, str)
        or not _ALBUM_NAME_RE.fullmatch(value)
        or ".." in value
        or value != value.strip(" .")
        or value.split(".")[0].upper() in WINDOWS_RESERVED_NAMES
    ):
        raise InvalidPathError("Invalid album name")
    return value


@contextmanager
def bad_request_on_invalid_path() -> Iterator[None]:
    """Turn :class:`InvalidPathError` raised inside the block into HTTP 400."""
    try:
        yield
    except InvalidPathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
