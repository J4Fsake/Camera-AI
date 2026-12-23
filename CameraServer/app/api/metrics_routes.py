import secrets
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.core.config import settings

router = APIRouter(tags=["Observability"])


@router.get("/metrics", include_in_schema=False)
def metrics(authorization: Optional[str] = Header(default=None)):
    """Prometheus exposition.

    Open when ``METRICS_TOKEN`` is empty (dev). When set, requires ``Authorization: Bearer <token>``
    (Prometheus ``authorization.credentials``). P0-4 may replace this with network-level restriction.
    """
    expected = settings.metrics_token
    if expected:
        supplied = ""
        if authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not secrets.compare_digest(supplied.encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="Invalid metrics token")
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
