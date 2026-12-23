"""One-time logging setup for the server.

Usage in modules::

    import logging
    logger = logging.getLogger(__name__)

``setup_logging()`` is called once from ``app.main``. Uvicorn keeps its own handlers for the
``uvicorn.*`` loggers (they don't propagate), so lines are not duplicated.

``LOG_FORMAT=json`` (Docker default) emits one JSON object per line with ``ts``, ``level``,
``logger``, ``msg`` plus the context fields ``request_id`` / ``camera_id`` / ``event_id`` when set
(see ``log_context``). ``LOG_FORMAT=text`` is the human-readable dev format.
"""

import contextvars
import json
import logging
import sys
from contextlib import contextmanager
from datetime import datetime, timezone

TEXT_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Context shared by every log line emitted while it is set (per asyncio task / thread).
request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
camera_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("camera_id", default=None)
event_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("event_id", default=None)

_CONTEXT_VARS = {"request_id": request_id_var, "camera_id": camera_id_var, "event_id": event_id_var}

_configured = False


@contextmanager
def log_context(**fields: str):
    """``with log_context(camera_id=cid): ...`` tags every log line inside the block."""
    tokens = [(_CONTEXT_VARS[k], _CONTEXT_VARS[k].set(v)) for k, v in fields.items()]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for name, var in _CONTEXT_VARS.items():
            if not hasattr(record, name):
                setattr(record, name, var.get())
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line; stdlib only."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for name in _CONTEXT_VARS:
            value = getattr(record, name, None)
            if value:
                payload[name] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO", fmt: str = "json") -> None:
    """Attach a single stderr handler to the root logger. Safe to call more than once."""
    global _configured

    root = logging.getLogger()
    root.setLevel(level)

    if _configured:
        return

    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(_ContextFilter())
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(TEXT_FORMAT, datefmt=DATE_FORMAT))
    root.addHandler(handler)
    _configured = True
