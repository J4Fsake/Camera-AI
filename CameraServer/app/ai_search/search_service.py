"""``POST /events/search`` logic (P5-1): question → filter (Claude) → SQL → results with snapshot/playback links.

Authorization is decided here, in code, never by the model: the camera set is the user's own cameras
(``cameras.user_id``) intersected with whatever the model proposed, and the SQL function is called with
both ``user_id`` and that camera list, so a result row must satisfy both.
"""

import logging
import re
import time
from datetime import datetime, timezone
from typing import Callable, Optional
from urllib.parse import quote

from app.ai_search.gateway import ClaudeGateway, LlmError
from app.ai_search.query_filter import (
    MAX_QUERY_CHARS, SYSTEM_PROMPT, FilterError, SearchFilter, build_prompt, resolve_filter, resolve_timezone,
)
from app.ai_search.usage import RateLimiter, UsageLedger, cost_usd
from app.core.metrics import AI_COST_USD, AI_REQUESTS, AI_SECONDS, AI_TOKENS
from app.core.tokens import issue_viewer_token

logger = logging.getLogger(__name__)

KIND = "search"
_SNAPSHOT_RE = re.compile(r"^([0-9a-fA-F-]{36})/(\d{4}-\d{2}-\d{2})/([\w\-. ()]+\.(?:jpg|jpeg|png))$")


class SearchError(Exception):
    """Carries the HTTP status the route answers with."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class EventSearchService:
    def __init__(self, cfg, *, gateway: Optional[ClaudeGateway] = None, camera_repo=None, zone_repo=None,
                 events_repo=None, ledger: Optional[UsageLedger] = None, limiter: Optional[RateLimiter] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.cfg = cfg
        self.gateway = gateway or ClaudeGateway(cfg)
        if camera_repo is None:
            from app.database.repositories.camera_repository import CameraRepository as camera_repo
        if zone_repo is None:
            from app.database.repositories.restricted_zone_repository import RestrictedZoneRepository as zone_repo
        if events_repo is None:
            from app.database.repositories.event_repository import EventRepository as events_repo
        self.camera_repo, self.zone_repo, self.events_repo = camera_repo, zone_repo, events_repo
        self.ledger = ledger or UsageLedger()
        self.limiter = limiter or RateLimiter(cfg.ai_search_max_per_minute)
        self._clock = clock

    @property
    def configured(self) -> bool:
        return self.gateway.configured

    # ------------------------------------------------------------------ pieces
    def user_context(self, user_id: str) -> tuple:
        """``(cameras, zones_by_camera)`` of the user. Only these may appear in a result."""
        try:
            cameras = [{"id": str(c["id"]), "name": c.get("name") or "Camera"} for c in self.camera_repo.list_for_user(user_id)]
            zone_rows = self.zone_repo.list_for_cameras([c["id"] for c in cameras])
        except Exception as exc:
            logger.warning("Search: cameras/zones lookup failed (%s)", type(exc).__name__)
            raise SearchError(503, "Không đọc được danh sách camera, thử lại sau.") from None
        zones: dict = {}
        for z in zone_rows:
            zones.setdefault(str(z["camera_id"]), []).append(z["name"])
        return cameras, zones

    def to_filter(self, user_id: str, query: str, *, cameras: list, zones: dict, tz) -> tuple:
        """``(SearchFilter, LlmUsage)``. Raises :class:`SearchError`."""
        prompt = build_prompt(query, cameras=cameras, zones=zones, now=self._clock(), tz=tz)
        started = time.perf_counter()
        usage = None
        try:
            result = self.gateway.query_to_filter(SYSTEM_PROMPT, prompt)
            usage = result.usage
            flt = resolve_filter(result.data, cameras=cameras, zones=zones, tz=tz)
        except LlmError as exc:
            usage = exc.usage
            AI_REQUESTS.labels(KIND, exc.kind).inc()
            logger.warning("Search: Claude request failed (%s): %s", exc.kind, exc.detail)
            raise SearchError(502, "Không chuyển được câu hỏi thành bộ lọc, hãy thử diễn đạt khác.") from None
        except FilterError as exc:
            AI_REQUESTS.labels(KIND, "invalid").inc()
            logger.warning("Search: unusable filter from the model: %s", exc)
            raise SearchError(502, "Không chuyển được câu hỏi thành bộ lọc, hãy thử diễn đạt khác.") from None
        finally:
            AI_SECONDS.labels(KIND).observe(time.perf_counter() - started)
            if usage is not None:
                self.account(usage, user_id)   # billed even when the reply was unusable
        AI_REQUESTS.labels(KIND, "ok").inc()
        return flt, usage

    def account(self, usage, user_id: str) -> float:
        cost = cost_usd(usage.input_tokens, usage.output_tokens, self.cfg.ai_search_price_in_per_mtok,
                        self.cfg.ai_search_price_out_per_mtok)
        AI_TOKENS.labels(KIND, "input").inc(usage.input_tokens)
        AI_TOKENS.labels(KIND, "output").inc(usage.output_tokens)
        AI_COST_USD.labels(KIND).inc(cost)
        self.ledger.charge(user_id, KIND, usage.input_tokens, usage.output_tokens, cost)
        return cost

    # ------------------------------------------------------------------ main
    def search(self, user_id: str, query: str, *, timezone_name: Optional[str] = None,
               limit: Optional[int] = None) -> dict:
        query = " ".join((query or "").split())
        if not query:
            raise SearchError(400, "Câu hỏi trống.")
        if len(query) > MAX_QUERY_CHARS:
            raise SearchError(400, f"Câu hỏi dài quá {MAX_QUERY_CHARS} ký tự.")
        if not self.configured:
            raise SearchError(503, "Tìm kiếm bằng ngôn ngữ tự nhiên chưa được cấu hình (ANTHROPIC_API_KEY).")
        if not self.limiter.allow(user_id):
            AI_REQUESTS.labels(KIND, "skipped_rate").inc()
            raise SearchError(429, "Bạn tìm kiếm quá nhanh, đợi một lát rồi thử lại.")
        if not self.ledger.allows(user_id, KIND, self.cfg.ai_search_daily_budget_usd):
            AI_REQUESTS.labels(KIND, "skipped_budget").inc()
            raise SearchError(429, "Đã hết hạn mức tìm kiếm AI của hôm nay.")

        tz = resolve_timezone(timezone_name, self.cfg.search_default_timezone)
        cameras, zones = self.user_context(user_id)
        if not cameras:
            return self._response(user_id, query, SearchFilter(empty_reason="Bạn chưa có camera nào."), tz, [], None, {})

        flt, usage = self._filter_with_billing(user_id, query, cameras, zones, tz)
        limit = max(1, min(int(limit or self.cfg.ai_search_max_results), self.cfg.ai_search_max_results))

        rows: list = []
        if flt.empty_reason is None:
            try:
                rows = self.events_repo.search(
                    user_id=user_id,
                    camera_ids=flt.camera_ids,
                    time_from=flt.time_from.isoformat() if flt.time_from else None,
                    time_to=flt.time_to.isoformat() if flt.time_to else None,
                    tz=tz.key,
                    tod_from=flt.tod_from,
                    tod_to=flt.tod_to,
                    zone_names=flt.zone_names,
                    identity=flt.identity,
                    text_terms=flt.text_terms,
                    limit=limit,
                )
            except Exception as exc:
                logger.warning("Search: database query failed (%s)", type(exc).__name__)
                raise SearchError(503, "Không truy vấn được sự kiện (đã áp dụng migration P5-1 chưa?).") from None
            # Defense in depth: even if the SQL function were replaced by a wrong one, only the user's
            # own cameras can leave this method.
            allowed = {c["id"] for c in cameras}
            rows = [r for r in rows if str(r.get("camera_id")) in allowed and str(r.get("user_id", user_id)) == user_id]
            if flt.text_terms and not rows:
                flt.notes.append("Chỉ các sự kiện đã được mô tả bằng AI mới tìm được theo ngoại hình.")
        return self._response(user_id, query, flt, tz, rows, usage, {c["id"]: c["name"] for c in cameras})

    def _filter_with_billing(self, user_id, query, cameras, zones, tz):
        flt, usage = self.to_filter(user_id, query, cameras=cameras, zones=zones, tz=tz)
        cost = cost_usd(usage.input_tokens, usage.output_tokens, self.cfg.ai_search_price_in_per_mtok,
                        self.cfg.ai_search_price_out_per_mtok)
        logger.info("Search: model %s, %d in / %d out tokens, ~$%.5f, cameras=%d zones=%d terms=%d",
                    self.cfg.ai_search_model, usage.input_tokens, usage.output_tokens, cost, len(flt.camera_ids),
                    len(flt.zone_names), len(flt.text_terms))
        return flt, usage

    # ------------------------------------------------------------------ response
    def _response(self, user_id, query, flt: SearchFilter, tz, rows, usage, names: dict) -> dict:
        tokens: dict = {}
        results = []
        for row in rows:
            cam = str(row["camera_id"])
            started = row.get("started_at")
            snapshot_url = None
            m = _SNAPSHOT_RE.match(row.get("snapshot_path") or "")
            if m and m.group(1) == cam:
                if cam not in tokens:
                    tokens[cam] = issue_viewer_token("snapshot", cam, user_id)[0]
                snapshot_url = (f"/cameras/{cam}/snapshot/{m.group(2)}/{quote(m.group(3))}"
                                f"?token={tokens[cam]}")
            try:
                at = datetime.fromisoformat(str(started).replace("Z", "+00:00")).timestamp()
            except ValueError:
                at = None
            results.append({
                "id": str(row["id"]),
                "camera_id": cam,
                "camera_name": names.get(cam, "Camera"),
                "started_at": started,
                "zone_names": row.get("zone_names") or [],
                "identity_name": row.get("identity_name"),
                "description": row.get("ai_description"),
                "snapshot_url": snapshot_url,
                "playback": {"camera_id": cam, "at": at,
                             "url_path": f"/cameras/{cam}/playback-url?start={quote(str(started))}"},
                "rank": row.get("rank"),
            })
        cost = 0.0
        if usage is not None:
            cost = cost_usd(usage.input_tokens, usage.output_tokens, self.cfg.ai_search_price_in_per_mtok,
                            self.cfg.ai_search_price_out_per_mtok)
        return {
            "query": query,
            "timezone": tz.key,
            "filter": flt.to_json(tz),
            "notes": ([flt.empty_reason] if flt.empty_reason else []) + flt.notes,
            "results": results,
            "usage": {"model": self.cfg.ai_search_model,
                      "input_tokens": usage.input_tokens if usage else 0,
                      "output_tokens": usage.output_tokens if usage else 0,
                      "cost_usd": round(cost, 6)},
        }
