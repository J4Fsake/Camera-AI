"""Helpers shared by the benchmark scripts: auth defaults, timestamp burn-in, Prometheus text parsing."""

import re
import time
from collections import defaultdict

import cv2
import numpy as np

# ---------------------------------------------------------------------------
# Auth (P0-4). The offline server (run_server_offline.py) accepts these for every camera; against a
# real server pass real values (see README "Against a real server").
# ---------------------------------------------------------------------------
OFFLINE_SUPABASE_URL = "http://offline.invalid"
BENCH_USER_ID = "0000beef-0000-4000-8000-000000000000"
DEFAULT_DEVICE_TOKEN = "bench-device-token"
# HS256 secret the offline server trusts for user JWTs; never a real project's secret.
DEFAULT_JWT_SECRET = "bench-jwt-secret-offline-server-only-0000"
# MediaMTX internal credential (P2-1) the offline server accepts; bench only.
DEFAULT_MEDIAMTX_INTERNAL_USER = "internal"
DEFAULT_MEDIAMTX_INTERNAL_PASSWORD = "bench-mediamtx-internal-password"


def bench_camera_id(i: int) -> str:
    """Camera ids must be UUIDs: bench camera i (1-based) is 00000000-0000-4000-8000-00000000000i."""
    return f"00000000-0000-4000-8000-{i:012d}"


def mint_access_token(secret: str, issuer: str, user_id: str = BENCH_USER_ID, ttl: int = 3600) -> str:
    """Supabase-shaped HS256 access token for the offline server (or a local Supabase)."""
    import jwt

    now = int(time.time())
    claims = {"sub": user_id, "aud": "authenticated", "role": "authenticated", "iss": issuer,
              "iat": now, "exp": now + ttl}
    return jwt.encode(claims, secret, algorithm="HS256")

# ---------------------------------------------------------------------------
# Burn-in timestamp
#
# The low 32 bits of the send time in milliseconds are painted as 32 black/white blocks in the
# bottom-left corner (survives JPEG, no OCR needed), plus a human-readable text line above them.
# Sender and viewers run on the same machine, so time.time() is a common clock.
# ---------------------------------------------------------------------------
STAMP_BITS = 32
BLOCK = 12  # px per bit
_MASK = 0xFFFFFFFF


def now_ms32() -> int:
    return int(time.time() * 1000) & _MASK


def burn_stamp(frame: np.ndarray, ms32: int) -> None:
    """Paint ms32 into ``frame`` (BGR, modified in place)."""
    h, w = frame.shape[:2]
    y0 = h - BLOCK
    for i in range(STAMP_BITS):
        bit = (ms32 >> (STAMP_BITS - 1 - i)) & 1
        x0 = i * BLOCK
        if x0 + BLOCK > w:
            break
        frame[y0:h, x0:x0 + BLOCK] = 255 if bit else 0
    cv2.putText(frame, f"t={ms32}", (4, y0 - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                (255, 255, 255), 1, cv2.LINE_AA)


def read_stamp(frame: np.ndarray):
    """Return the ms32 burned into ``frame`` or None if the frame is too small."""
    h, w = frame.shape[:2]
    if w < STAMP_BITS * BLOCK or h < BLOCK:
        return None
    # frame may have been rescaled by nothing in our pipeline, so sample block centres directly.
    cy = h - BLOCK // 2
    value = 0
    for i in range(STAMP_BITS):
        cx = i * BLOCK + BLOCK // 2
        px = frame[cy - 2:cy + 3, cx - 2:cx + 3]
        bit = 1 if float(px.mean()) > 127 else 0
        value = (value << 1) | bit
    return value


def latency_ms(stamp: int, now: int | None = None) -> int:
    now = now_ms32() if now is None else now
    return (now - stamp) & _MASK


# ---------------------------------------------------------------------------
# Prometheus text format
# ---------------------------------------------------------------------------
_LINE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+([^\s]+)')
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parse_metrics(text: str) -> dict:
    """{metric_name: {frozenset(label items): value}}"""
    out: dict = defaultdict(dict)
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        name, labels, value = m.groups()
        key = frozenset(_LABEL.findall(labels)) if labels else frozenset()
        try:
            out[name][key] = float(value)
        except ValueError:
            pass
    return out


def metric_sum(metrics: dict, name: str, **match) -> float:
    total = 0.0
    want = set(match.items())
    for key, val in metrics.get(name, {}).items():
        if want <= set(key):
            total += val
    return total


def histogram_quantiles(before: dict, after: dict, name: str, stage: str, qs=(0.5, 0.95)):
    """Quantiles (seconds) of the observations made between two snapshots of a histogram.

    Linear interpolation inside the bucket, like PromQL histogram_quantile. Returns (count, [q...]);
    quantiles are None when there are no observations.
    """
    def buckets(snap):
        res = {}
        for key, val in snap.get(name + "_bucket", {}).items():
            d = dict(key)
            if d.get("stage") != stage:
                continue
            le = float("inf") if d["le"] == "+Inf" else float(d["le"])
            res[le] = val
        return res

    b0, b1 = buckets(before), buckets(after)
    les = sorted(b1)
    cum = [(le, b1[le] - b0.get(le, 0.0)) for le in les]
    total = cum[-1][1] if cum else 0.0
    if total <= 0:
        return 0, [None for _ in qs]
    result = []
    for q in qs:
        rank = q * total
        prev_le, prev_c = 0.0, 0.0
        val = None
        for le, c in cum:
            if c >= rank:
                if le == float("inf"):
                    val = prev_le
                else:
                    span = c - prev_c
                    frac = (rank - prev_c) / span if span > 0 else 1.0
                    val = prev_le + (le - prev_le) * frac
                break
            prev_le, prev_c = le, c
        result.append(val)
    return int(total), result


def percentile(values, q):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)
