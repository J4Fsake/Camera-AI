"""Synthetic demo data for P5-1 (docs/INTERVIEW.md): two users, four cameras, ten events with AI
descriptions, and the five sample questions with the filter Claude is expected to return (recorded
responses used by the mocked tests; see tests/test_search_demo.py) and the events each must find.

Local time is Asia/Ho_Chi_Minh (UTC+7). "Now" is Wednesday 2026-12-23 10:30, so "tuần trước" is
2026-12-14 .. 2026-12-21 and "hôm qua" is 2026-12-22.
"""

from datetime import datetime, timedelta, timezone

TZ_NAME = "Asia/Ho_Chi_Minh"
VN = timezone(timedelta(hours=7))
NOW = datetime(2026, 12, 23, 10, 30, tzinfo=VN)

USER_1 = "11111111-1111-4111-8111-111111111111"   # the user who searches
USER_2 = "22222222-2222-4222-8222-222222222222"   # somebody else's cameras and events

CAM_GATE = "c0000001-0000-4000-8000-000000000001"     # user 1, "Cổng trước"
CAM_WAREHOUSE = "c0000002-0000-4000-8000-000000000002"  # user 1, "Camera kho"
CAM_OFF = "c0000003-0000-4000-8000-000000000003"      # user 1, "Sân sau" (not opted in: no descriptions)
CAM_OTHER = "c0000004-0000-4000-8000-000000000004"    # user 2

CAMERAS = [
    {"id": CAM_GATE, "user_id": USER_1, "name": "Cổng trước", "ai_descriptions_enabled": True},
    {"id": CAM_WAREHOUSE, "user_id": USER_1, "name": "Camera kho", "ai_descriptions_enabled": True},
    {"id": CAM_OFF, "user_id": USER_1, "name": "Sân sau", "ai_descriptions_enabled": False},
    {"id": CAM_OTHER, "user_id": USER_2, "name": "Kho của người khác", "ai_descriptions_enabled": True},
]
ZONES = [
    {"camera_id": CAM_GATE, "name": "Cổng"},
    {"camera_id": CAM_GATE, "name": "Sân"},
    {"camera_id": CAM_WAREHOUSE, "name": "Khu kho"},
    {"camera_id": CAM_OFF, "name": "Lối sau"},
    {"camera_id": CAM_OTHER, "name": "Khu kho"},
]


def _d(clothing, carrying, action):
    return {"person_visible": True, "clothing": clothing, "carrying": carrying, "action": action,
            "description": f"Một người {clothing}, {carrying or 'không mang gì'}, {action}.",
            "model": "claude-haiku-5-5", "version": 1}


def _t(day, hh, mm):
    return datetime(2026, 12, day, hh, mm, tzinfo=VN)


# id, camera, user, local start, zones, identity, description
EVENTS = [
    ("e0000001-0000-4000-8000-000000000001", CAM_WAREHOUSE, USER_1, _t(15, 22, 40), ["Khu kho"], None,
     _d("áo khoác đen, quần jean xanh", "ba lô đen", "đứng yên")),
    ("e0000002-0000-4000-8000-000000000002", CAM_WAREHOUSE, USER_1, _t(16, 23, 15), ["Khu kho"], None,
     _d("áo hoodie xám", "túi xách", "đi bộ")),
    ("e0000003-0000-4000-8000-000000000003", CAM_WAREHOUSE, USER_1, _t(17, 14, 5), ["Khu kho"], "Minh",
     _d("áo sơ mi trắng", "", "đi bộ")),
    ("e0000004-0000-4000-8000-000000000004", CAM_WAREHOUSE, USER_1, _t(18, 2, 30), ["Khu kho"], None,
     _d("áo đen", "", "cúi xuống")),
    ("e0000005-0000-4000-8000-000000000005", CAM_GATE, USER_1, _t(22, 19, 20), ["Cổng"], None,
     _d("áo đỏ, quần đen", "mũ lưỡi trai đen", "đi bộ")),
    ("e0000006-0000-4000-8000-000000000006", CAM_GATE, USER_1, _t(22, 8, 10), ["Cổng"], "Minh",
     _d("áo thun xanh dương", "", "đi bộ")),
    ("e0000007-0000-4000-8000-000000000007", CAM_GATE, USER_1, _t(22, 23, 30), ["Cổng"], None,
     _d("áo đỏ", "", "đứng yên")),
    ("e0000008-0000-4000-8000-000000000008", CAM_OFF, USER_1, _t(23, 7, 45), ["Lối sau"], None, None),
    ("e0000009-0000-4000-8000-000000000009", CAM_WAREHOUSE, USER_1, _t(10, 22, 30), ["Khu kho"], None,
     _d("áo đen", "ba lô", "đứng yên")),
    ("e000000a-0000-4000-8000-00000000000a", CAM_OTHER, USER_2, _t(16, 23, 0), ["Khu kho"], None,
     _d("áo đỏ", "ba lô", "đi bộ")),
]


def event_rows():
    rows = []
    for eid, cam, user, started, zones, identity, desc in EVENTS:
        rows.append({
            "id": eid, "camera_id": cam, "user_id": user, "started_at": started.isoformat(),
            "zone_names": zones, "identity_name": identity, "ai_description": desc,
            "snapshot_path": f"{cam}/{started.strftime('%Y-%m-%d')}/{started.strftime('%H%M%S')}_000_{eid[:8]}.jpg",
        })
    return rows


def _raw(**kw):
    base = {"camera_ids": [], "time_from": "", "time_to": "", "time_of_day_from": "", "time_of_day_to": "",
            "zone_names": [], "identity": "", "text_terms": []}
    base.update(kw)
    return base


LAST_WEEK = dict(time_from="2026-12-14T00:00:00+07:00", time_to="2026-12-21T00:00:00+07:00")

# (question, filter the model returns [recorded], ids of the events that must come back)
QUERIES = [
    ("Tuần trước ai vào khu kho sau 10 giờ tối?",
     _raw(zone_names=["Khu kho"], time_of_day_from="22:00", time_of_day_to="24:00", **LAST_WEEK),
     {"e0000001-0000-4000-8000-000000000001", "e0000002-0000-4000-8000-000000000002"}),
    ("Người mặc áo đỏ ở cổng hôm qua",
     _raw(camera_ids=[CAM_GATE], zone_names=["Cổng"], text_terms=["áo đỏ"],
          time_from="2026-12-22T00:00:00+07:00", time_to="2026-12-23T00:00:00+07:00"),
     {"e0000005-0000-4000-8000-000000000005", "e0000007-0000-4000-8000-000000000007"}),
    ("Người lạ xuất hiện lúc nửa đêm",
     _raw(identity="người lạ", time_of_day_from="00:00", time_of_day_to="05:00"),
     {"e0000004-0000-4000-8000-000000000004"}),
    ("Minh vào những lúc nào tuần này?",
     _raw(identity="Minh", time_from="2026-12-21T00:00:00+07:00", time_to="2026-12-23T10:30:00+07:00"),
     {"e0000006-0000-4000-8000-000000000006"}),
    ("Ai đeo ba lô ở camera kho tuần trước?",
     _raw(camera_ids=[CAM_WAREHOUSE], text_terms=["ba lô"], **LAST_WEEK),
     {"e0000001-0000-4000-8000-000000000001"}),
]
