"""P5-1: the SQL of migration 20261223170000_p5_1_event_search.sql on a real PostgreSQL 16 (docker).

Skipped unless ``-m integration`` is given and docker is available. Starts a throw-away
``postgres:16-alpine`` container (no port published), applies tests/sql/stubs.sql, the P1-7 events
migration and the P5-1 migration, loads tests/demo_search_data.py, then:

* the five sample questions of docs/INTERVIEW.md (recorded model filters → resolve_filter → search_events)
  return exactly the expected events,
* user 1 never sees user 2's events, even when user 2's camera id is passed in ``p_camera_ids``,
* EXECUTE on ``search_events`` / ``ai_usage_add`` is denied to ``authenticated`` and ``anon``,
* ``ai_usage_add`` accumulates, the generated ``ai_search`` column follows ``ai_description``.
"""

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import demo_search_data as demo
from app.ai_search.query_filter import resolve_filter

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "Website" / "pi-cam-dash" / "supabase" / "migrations"
EVENTS_MIGRATION = MIGRATIONS / "20261223130000_p1_7_events.sql"
SEARCH_MIGRATION = MIGRATIONS / "20261223170000_p5_1_event_search.sql"
STUBS = Path(__file__).parent / "sql" / "stubs.sql"


def lit(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (list, tuple)):
        return "ARRAY[" + ",".join(lit(v) for v in value) + "]" + ("::text[]" if not value else "")
    return "'" + str(value).replace("'", "''") + "'"


class Pg:
    def __init__(self, name):
        self.name = name

    def run(self, sql: str, *, role: str = "postgres", check: bool = True) -> str:
        proc = subprocess.run(
            ["docker", "exec", "-i", self.name, "psql", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
             "-At", "-q"],
            input=(f"SET ROLE {role};\n" if role != "postgres" else "") + sql,
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        if check and proc.returncode != 0:
            raise AssertionError(proc.stderr.strip())
        return proc.stdout if check else proc.stdout + proc.stderr

    def search(self, user_id, camera_ids, f, tz=demo.TZ_NAME, limit=24) -> list:
        sql = (
            "SELECT coalesce(json_agg(id), '[]'::json) FROM public.search_events("
            f"{lit(user_id)}::uuid, {lit(camera_ids)}::uuid[], {lit(f.time_from.isoformat() if f.time_from else None)}::timestamptz, "
            f"{lit(f.time_to.isoformat() if f.time_to else None)}::timestamptz, {lit(tz)}, {lit(f.tod_from)}::time, "
            f"{lit(f.tod_to)}::time, {lit(f.zone_names)}::text[], {lit(f.identity)}, {lit(f.text_terms)}::text[], {limit});"
        )
        return json.loads(self.run(sql, role="service_role").strip())


@pytest.fixture(scope="module")
def pg():
    if shutil.which("docker") is None:
        pytest.skip("docker not available")
    probe = subprocess.run(["docker", "info"], capture_output=True, timeout=60)
    if probe.returncode != 0:
        pytest.skip("docker daemon not running")
    name = f"p51-sql-{uuid.uuid4().hex[:8]}"
    started = subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=x", "postgres:16-alpine"],
        capture_output=True, text=True, timeout=300)
    if started.returncode != 0:
        pytest.skip(f"cannot start postgres:16-alpine: {started.stderr.strip()[:200]}")
    try:
        for _ in range(60):
            if subprocess.run(["docker", "exec", name, "pg_isready", "-U", "postgres"],
                              capture_output=True).returncode == 0:
                time.sleep(1.0)    # the init script restarts the server once
                if subprocess.run(["docker", "exec", name, "pg_isready", "-U", "postgres"],
                                  capture_output=True).returncode == 0:
                    break
            time.sleep(1.0)
        db = Pg(name)
        db.run(STUBS.read_text(encoding="utf-8"))
        db.run(EVENTS_MIGRATION.read_text(encoding="utf-8"))
        db.run(SEARCH_MIGRATION.read_text(encoding="utf-8"))
        db.run(SEARCH_MIGRATION.read_text(encoding="utf-8"))    # idempotent: a second run changes nothing
        db.run("".join(
            f"INSERT INTO public.cameras (id, user_id, name) VALUES ({lit(c['id'])}, {lit(c['user_id'])}, {lit(c['name'])});\n"
            for c in demo.CAMERAS))
        for r in demo.event_rows():
            db.run(
                "INSERT INTO public.events (id, camera_id, user_id, started_at, zone_names, identity_name, snapshot_path, "
                f"ai_description) VALUES ({lit(r['id'])}, {lit(r['camera_id'])}, {lit(r['user_id'])}, {lit(r['started_at'])}, "
                f"{lit(r['zone_names'])}::text[], {lit(r['identity_name'])}, {lit(r['snapshot_path'])}, "
                f"{lit(json.dumps(r['ai_description'], ensure_ascii=False)) if r['ai_description'] else 'NULL'}::jsonb);")
        yield db
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _user_cameras(user_id):
    return [{"id": c["id"], "name": c["name"]} for c in demo.CAMERAS if c["user_id"] == user_id]


def _zones():
    out = {}
    for z in demo.ZONES:
        out.setdefault(z["camera_id"], []).append(z["name"])
    return out


@pytest.mark.parametrize("question,raw,expected", demo.QUERIES, ids=[f"q{i + 1}" for i in range(len(demo.QUERIES))])
def test_sample_questions(pg, question, raw, expected):
    cams = _user_cameras(demo.USER_1)
    f = resolve_filter(raw, cameras=cams, zones=_zones(), tz=ZoneInfo(demo.TZ_NAME))
    assert f.empty_reason is None
    got = pg.search(demo.USER_1, f.camera_ids, f)
    assert set(got) == expected, question


def test_other_users_events_never_returned(pg):
    from app.ai_search.query_filter import SearchFilter

    everything = SearchFilter()
    # even if the camera list contained the other user's camera, user_id still scopes the rows
    ids = pg.search(demo.USER_1, [demo.CAM_GATE, demo.CAM_WAREHOUSE, demo.CAM_OFF, demo.CAM_OTHER], everything)
    assert "e000000a-0000-4000-8000-00000000000a" not in ids
    assert len(ids) == 9
    mine = pg.search(demo.USER_2, [demo.CAM_OTHER], everything)
    assert mine == ["e000000a-0000-4000-8000-00000000000a"]
    # a camera list that excludes a camera excludes its events
    assert "e0000008-0000-4000-8000-000000000008" not in pg.search(demo.USER_1, [demo.CAM_GATE], everything)


def test_rank_orders_text_matches_and_limit(pg):
    f = resolve_filter({"text_terms": ["áo đỏ", "ba lô"], "camera_ids": [], "time_from": "", "time_to": "",
                        "time_of_day_from": "", "time_of_day_to": "", "zone_names": [], "identity": ""},
                       cameras=_user_cameras(demo.USER_1), zones=_zones(), tz=ZoneInfo(demo.TZ_NAME))
    ids = pg.search(demo.USER_1, f.camera_ids, f)
    assert set(ids) == {"e0000005-0000-4000-8000-000000000005", "e0000007-0000-4000-8000-000000000007",
                        "e0000001-0000-4000-8000-000000000001", "e0000009-0000-4000-8000-000000000009"}
    assert len(pg.search(demo.USER_1, f.camera_ids, f, limit=2)) == 2


def test_not_callable_by_browser_roles(pg):
    for role in ("authenticated", "anon"):
        out = pg.run(f"SELECT * FROM public.search_events({lit(demo.USER_2)}::uuid, ARRAY[{lit(demo.CAM_OTHER)}]::uuid[]);",
                     role=role, check=False)
        assert "permission denied" in out
        out = pg.run(f"SELECT public.ai_usage_add(current_date, {lit(demo.USER_1)}::uuid, 'search', 1, 1, 1, 0.1);",
                     role=role, check=False)
        assert "permission denied" in out


def test_ai_usage_accumulates(pg):
    for _ in range(2):
        pg.run(f"SELECT public.ai_usage_add('2026-12-23', {lit(demo.USER_1)}::uuid, 'describe', 1, 1000, 50, 0.000125);",
               role="service_role")
    row = pg.run(f"SELECT calls || ',' || input_tokens || ',' || output_tokens || ',' || cost_usd FROM public.ai_usage "
                 f"WHERE day = '2026-12-23' AND user_id = {lit(demo.USER_1)}::uuid AND kind = 'describe';",
                 role="service_role").strip()
    assert row == "2,2000,100,0.000250"


def test_generated_column_follows_description(pg):
    eid = "e0000008-0000-4000-8000-000000000008"
    assert pg.run(f"SELECT ai_search IS NOT NULL AND ai_search::text = '' FROM public.events WHERE id = '{eid}';").strip() == "t"
    pg.run(f"UPDATE public.events SET ai_description = '{{\"clothing\": \"áo xanh lá\"}}' WHERE id = '{eid}';")
    assert pg.run(f"SELECT ai_search @@ plainto_tsquery('simple', 'xanh lá') FROM public.events WHERE id = '{eid}';").strip() == "t"
