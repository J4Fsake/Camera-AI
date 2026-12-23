"""Client of the MediaMTX playback server (P2-5): list the recorded time spans of a camera and build
``/get`` URLs for the browser.

MediaMTX (``playback: yes``, port 9996) answers

* ``GET /list?path=cam/<id>`` with ``[{"start": RFC3339, "duration": seconds, "url": ...}, ...]``:
  one entry per *continuous* recording (it already joins consecutive segments; 404 when there are
  none);
* ``GET /get?path=cam/<id>&start=<RFC3339>&duration=<seconds>`` with one fMP4 stream cut exactly at
  ``start`` and stitched across segment boundaries (no ``Range`` support, so the browser asks for a
  new URL whenever the user seeks).

Both need a playback token (``Authorization: Bearer`` or ``?token=``); the auth hook is
:mod:`app.services.mediamtx_auth`. This module never logs a token.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import urlencode

import requests

logger = logging.getLogger(__name__)

# Two spans closer than this are one recording (segment rollover jitter, a dropped frame or two).
MERGE_GAP_SECONDS = 2.0

_FRACTION = re.compile(r"(\.\d{6})\d+")


class MediaMTXUnavailable(Exception):
    """The playback server did not answer (down, timeout) or answered with a server error."""


@dataclass(frozen=True)
class Span:
    """A continuous stretch of recorded video, timezone-aware (UTC)."""

    start: datetime
    end: datetime

    @property
    def duration_seconds(self) -> float:
        return (self.end - self.start).total_seconds()


def parse_rfc3339(value) -> Optional[datetime]:
    """RFC 3339 / ISO 8601 with an offset (Go prints up to 9 fractional digits) -> aware UTC."""
    if not isinstance(value, str) or not value:
        return None
    text = _FRACTION.sub(r"\1", value.strip())
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def to_rfc3339(dt: datetime) -> str:
    """Aware datetime -> ``2026-12-23T08:49:35.094605Z`` (also what MediaMTX's ``start=`` accepts)."""
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def merge_spans(spans: Iterable[Span], gap_seconds: float = MERGE_GAP_SECONDS) -> list[Span]:
    """Sort and join spans that overlap or are at most ``gap_seconds`` apart."""
    merged: list[Span] = []
    for span in sorted(spans, key=lambda s: s.start):
        if span.end <= span.start:
            continue
        if merged and (span.start - merged[-1].end).total_seconds() <= gap_seconds:
            if span.end > merged[-1].end:
                merged[-1] = Span(merged[-1].start, span.end)
        else:
            merged.append(span)
    return merged


def clip_spans(spans: Iterable[Span], start: Optional[datetime], end: Optional[datetime]) -> list[Span]:
    """Keep the part of every span inside ``[start, end]`` (either bound may be None)."""
    out: list[Span] = []
    for span in spans:
        s = max(span.start, start) if start else span.start
        e = min(span.end, end) if end else span.end
        if e > s:
            out.append(Span(s, e))
    return out


def spans_from_list(entries) -> list[Span]:
    """Normalise a ``/list`` answer; malformed entries are skipped."""
    spans: list[Span] = []
    if not isinstance(entries, list):
        return spans
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        start = parse_rfc3339(entry.get("start"))
        duration = entry.get("duration")
        if start is None or not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration <= 0:
            continue
        spans.append(Span(start, start + timedelta(seconds=float(duration))))
    return merge_spans(spans)


class MediaMTXPlaybackClient:
    def __init__(self, base_url: str, *, timeout: float = 5.0, http=None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http = http or requests

    def list_spans(self, camera_id: str, token: str) -> list[Span]:
        """Recorded spans of ``cam/<camera_id>``, oldest first. ``token``: a playback token."""
        try:
            response = self._http.get(
                f"{self.base_url}/list",
                params={"path": f"cam/{camera_id}"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise MediaMTXUnavailable(f"playback server unreachable ({type(exc).__name__})") from None
        if response.status_code == 404:    # "no recording segments found" / path never recorded
            return []
        if response.status_code >= 400:
            # 401/403 would mean the auth hook refused our own token: a misconfiguration, say so.
            raise MediaMTXUnavailable(f"playback server answered {response.status_code} to /list")
        try:
            return spans_from_list(response.json())
        except ValueError:
            raise MediaMTXUnavailable("playback server sent invalid JSON") from None

    @staticmethod
    def get_url(public_base_url: str, camera_id: str, start: datetime, duration_seconds: float, token: str) -> str:
        """URL the browser puts in ``<video src>``; the token travels in the query."""
        query = urlencode({
            "path": f"cam/{camera_id}",
            "start": to_rfc3339(start),
            "duration": f"{duration_seconds:.3f}",
            "format": "fmp4",
            "token": token,
        })
        return f"{public_base_url.rstrip('/')}/get?{query}"
