"""Which cameras are online: MediaMTX control API ``GET /v3/paths/list`` (internal credential)."""

import logging
import re
from typing import Optional
from urllib.parse import quote, urlsplit, urlunsplit

logger = logging.getLogger(__name__)

# Same rule as app.services.mediamtx_auth (not imported: it pulls in app.core.auth → FastAPI).
_CAMERA_PATH = re.compile(
    r"^cam/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)


def camera_id_from_path(path: str) -> Optional[str]:
    match = _CAMERA_PATH.match(path or "")
    return match.group(1).lower() if match else None


class MediaMTXClient:
    def __init__(self, api_url: str, user: str = "", password: Optional[str] = None, *,
                 timeout: float = 3.0, session=None, page_size: int = 500):
        self.api_url = api_url.rstrip("/")
        self.auth = (user, password) if password else None
        self.timeout = timeout
        self.page_size = page_size
        if session is None:
            import requests

            session = requests.Session()
        self.session = session

    def list_paths(self) -> list:
        """Every path item (all pages). Raises on HTTP / network errors."""
        items, page = [], 0
        while True:
            resp = self.session.get(f"{self.api_url}/v3/paths/list",
                                    params={"page": page, "itemsPerPage": self.page_size},
                                    auth=self.auth, timeout=self.timeout)
            resp.raise_for_status()
            body = resp.json() or {}
            items.extend(body.get("items") or [])
            page += 1
            if page >= int(body.get("pageCount") or 1):
                return items

    def ready_cameras(self) -> set:
        """Ids of the ``cam/<uuid>`` paths that currently have a publisher delivering a stream."""
        cameras = set()
        for item in self.list_paths():
            cid = camera_id_from_path(item.get("name", ""))
            if cid and path_is_ready(item):
                cameras.add(cid)
        return cameras


def path_is_ready(item: dict) -> bool:
    """``ready`` (MediaMTX ≤ 1.x) or its newer spellings ``available`` / ``online``."""
    for key in ("ready", "available", "online"):
        if key in item:
            return bool(item[key])
    return False


def rtsp_url(base: str, camera_id: str, user: str = "", password: Optional[str] = None) -> str:
    """``rtsp://[user:pass@]host:port/cam/<camera_id>`` (credentials URL-encoded)."""
    parts = urlsplit(base.rstrip("/"))
    netloc = parts.hostname or ""
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    if password:
        netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{netloc}"
    path = f"{parts.path.rstrip('/')}/cam/{camera_id}"
    return urlunsplit((parts.scheme or "rtsp", netloc, path, "", ""))
