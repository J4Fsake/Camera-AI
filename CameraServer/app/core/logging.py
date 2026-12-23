"""One-time logging setup for the server.

Usage in modules::

    import logging
    logger = logging.getLogger(__name__)

``setup_logging()`` is called once from ``app.main``. Uvicorn keeps its own handlers for the
``uvicorn.*`` loggers (they don't propagate), so lines are not duplicated.
"""

import logging
import sys

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup_logging(level: str = "INFO") -> None:
    """Attach a single stderr handler to the root logger. Safe to call more than once."""
    global _configured

    root = logging.getLogger()
    root.setLevel(level)

    if _configured:
        return

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT))
    root.addHandler(handler)
    _configured = True
