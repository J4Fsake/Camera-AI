"""Recorded-video index and playback URLs for both pipeline modes (P2-5).

* ``media_server``: MediaMTX records; spans come from its playback server (``/list``) and a playback
  URL is one ``/get`` stream stitched across segments.
* ``legacy_ws``: the API's own SegmentWriter records ``record_HHMMSS.mp4`` files; spans are built from
  the day folders (``recording_catalog``) and a playback URL is ``/play_video`` of the one segment
  that contains the requested time (the website asks again at the end of the segment).

The website never needs to know the mode: ``GET /cameras/{id}/recordings`` reports it and
``GET /cameras/{id}/playback-url`` answers the same shape in both.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException

from app.core.config import Settings
from app.core.storage import safe_join, validate_camera_id
from app.core.tokens import issue_viewer_token
from app.services import recording_catalog
from app.services.mediamtx_client import (
    MediaMTXPlaybackClient,
    MediaMTXUnavailable,
    Span,
    clip_spans,
    merge_spans,
    parse_rfc3339,
    to_rfc3339,
)

logger = logging.getLogger(__name__)

# The API's own list call: a token no browser ever sees.
_INTERNAL_USER = "api"
_INTERNAL_TOKEN_TTL = 30


@dataclass(frozen=True)
class LegacySegment:
    day: str
    file: str
    span: Span


@dataclass(frozen=True)
class PlaybackPlan:
    mode: str
    url: str                  # absolute (media_server) or a path on this API (legacy_ws)
    start: datetime           # the instant the media shown at ``offset_seconds`` corresponds to
    duration_seconds: float   # how much video this URL covers after ``offset_seconds``
    offset_seconds: float     # where to seek inside the media after it loads (0 for media_server)
    expires_in: int


class PlaybackService:
    def __init__(self, settings: Settings, client: Optional[MediaMTXPlaybackClient] = None):
        self.settings = settings
        self.client = client or MediaMTXPlaybackClient(
            settings.mediamtx_playback_url, timeout=settings.mediamtx_playback_timeout_seconds
        )

    @property
    def mode(self) -> str:
        return self.settings.pipeline_mode

    # ------------------------------------------------------------------ spans

    def ranges(self, camera_id: str, start: Optional[datetime] = None, end: Optional[datetime] = None) -> list[Span]:
        """Recorded spans of the camera inside ``[start, end]`` (either may be None), oldest first."""
        if self.mode == "media_server":
            spans = self.client.list_spans(camera_id, self._internal_token(camera_id))
        else:
            spans = self._legacy_spans(camera_id, start, end)
        return clip_spans(spans, start, end)

    def _internal_token(self, camera_id: str) -> str:
        return issue_viewer_token("playback", camera_id, _INTERNAL_USER, ttl=_INTERNAL_TOKEN_TTL)[0]

    def _legacy_segments(self, camera_id: str, from_day: Optional[str] = None,
                         to_day: Optional[str] = None) -> list[LegacySegment]:
        cam_dir = safe_join(self.settings.recordings_path, validate_camera_id(camera_id))
        out: list[LegacySegment] = []
        for day in sorted(recording_catalog.list_days(cam_dir)):
            if (from_day and day < from_day) or (to_day and day > to_day):
                continue
            for seg in recording_catalog.day_segments(camera_id, day, cam_dir / day) or []:
                started = parse_rfc3339(seg["started_at"])
                ended = parse_rfc3339(seg["ended_at"])
                if started and ended and ended > started:
                    out.append(LegacySegment(day, seg["file"], Span(started, ended)))
        out.sort(key=lambda s: s.span.start)
        return out

    def _legacy_spans(self, camera_id: str, start: Optional[datetime], end: Optional[datetime]) -> list[Span]:
        # Day folders are server-local dates; widen by a day on both sides so time zones never hide a segment.
        from_day = (start.astimezone() - timedelta(days=1)).strftime("%Y-%m-%d") if start else None
        to_day = (end.astimezone() + timedelta(days=1)).strftime("%Y-%m-%d") if end else None
        return merge_spans(s.span for s in self._legacy_segments(camera_id, from_day, to_day))

    # ------------------------------------------------------------------ playback URL

    def playback_url(self, camera_id: str, user_id: str, start: datetime, duration_seconds: Optional[float],
                     public_playback_base: str) -> PlaybackPlan:
        """URL for ``duration_seconds`` of video starting at ``start``. In a recording gap the plan
        starts at the next recording; past the last one -> 404. The plan never crosses the end of the
        recording it starts in, nor ``PLAYBACK_CHUNK_MAX_SECONDS``."""
        chunk_max = float(self.settings.playback_chunk_max_seconds)
        wanted = chunk_max if duration_seconds is None else min(max(duration_seconds, 0.1), chunk_max)
        token, ttl = issue_viewer_token("playback", camera_id, user_id)

        if self.mode == "media_server":
            spans = self.client.list_spans(camera_id, self._internal_token(camera_id))
            span = next((s for s in spans if s.end > start), None)
            if span is None:
                raise HTTPException(status_code=404, detail="No recording at or after this time")
            begin = max(start, span.start)
            length = min(wanted, (span.end - begin).total_seconds())
            url = self.client.get_url(public_playback_base, camera_id, begin, length, token)
            return PlaybackPlan("media_server", url, begin, length, 0.0, ttl)

        segments = self._legacy_segments(camera_id, (start.astimezone() - timedelta(days=1)).strftime("%Y-%m-%d"))
        seg = next((s for s in segments if s.span.end > start), None)
        if seg is None:
            raise HTTPException(status_code=404, detail="No recording at or after this time")
        begin = max(start, seg.span.start)
        length = min(wanted, (seg.span.end - begin).total_seconds())
        offset = (begin - seg.span.start).total_seconds()
        query = urlencode({"camera_id": camera_id, "filename": f"{seg.day}/{seg.file}", "token": token})
        return PlaybackPlan("legacy_ws", f"/play_video?{query}", begin, length, offset, ttl)


def public_playback_base(settings: Settings, request_scheme: str, request_host: Optional[str]) -> str:
    """Base URL the browser uses to reach the MediaMTX playback server."""
    if settings.mediamtx_playback_public_url:
        return settings.mediamtx_playback_public_url.rstrip("/")
    port = urlsplit(settings.mediamtx_playback_url).port or 9996
    host = request_host or "localhost"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"    # IPv6 literal
    return f"{request_scheme}://{host}:{port}"


def plan_to_json(plan: PlaybackPlan, camera_id: str) -> dict:
    return {
        "camera_id": camera_id,
        "mode": plan.mode,
        "url": plan.url,
        "start": to_rfc3339(plan.start),
        "duration_seconds": round(plan.duration_seconds, 3),
        "offset_seconds": round(plan.offset_seconds, 3),
        "expires_in": plan.expires_in,
    }


def span_to_json(span: Span) -> dict:
    return {
        "start": to_rfc3339(span.start),
        "end": to_rfc3339(span.end),
        "duration_seconds": round(span.duration_seconds, 3),
    }


__all__ = [
    "PlaybackService", "PlaybackPlan", "public_playback_base", "plan_to_json", "span_to_json",
    "MediaMTXUnavailable",
]
