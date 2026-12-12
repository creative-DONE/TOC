"""Restarting the server must not change saved schedules. Each "server" is a separate process
on its own temporary database and plan file."""
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]

# one server run: import the app, run its startup, load the screens' read requests, stop
SERVER = """
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as client:
    for url in ("/", "/api/vessel-planning/state", "/api/vessel-planning/tracking"):
        assert client.get(url).status_code == 200, url
"""


def _server(data: Path, code: str = SERVER) -> str:
    env = dict(os.environ, PRIME_TEST_MODE="1", PRIME_DATA_DIR=str(data),
               PRIME_DATABASE_URL=f"sqlite:///{(data / 'textile_production.db').as_posix()}",
               VESSEL_PLANNING_STATE_FILE=str(data / "vessel_planning_state.json"),
               TIME_SYNC_DISABLED="1", VP_OPTIMIZER_DEFAULT="greedy")
    run = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=240)
    assert run.returncode == 0, run.stderr[-3000:]
    return run.stdout


def _contents(data: Path) -> dict:
    """Row count and content hash of every table, plus the plan file."""
    con = sqlite3.connect(f"file:{(data / 'textile_production.db').as_posix()}?mode=ro", uri=True)
    out = {}
    for (table,) in con.execute("select name from sqlite_master where type='table'").fetchall():
        rows = con.execute(f"select * from '{table}' order by rowid").fetchall()
        out[table] = (len(rows), hashlib.sha256(repr(rows).encode()).hexdigest())
    con.close()
    out["plan file"] = (data / "vessel_planning_state.json").read_bytes()
    return out


@pytest.fixture
def data(tmp_path):
    (tmp_path / "exports").mkdir()
    return tmp_path


def test_new_database_is_initialised_once_and_restarts_change_nothing(data):
    assert "New database" in _server(data)
    first = _contents(data)
    assert first["production_schedules"][0] > 0 and first["machines"][0] > 0
    assert "left unchanged" in _server(data)
    assert _contents(data) == first


def test_restart_keeps_locked_batches_and_production_records(data):
    _server(data)
    # start one batch and pause another through the real API, lock a third, mark schedule rows
    _server(data, """
from fastapi.testclient import TestClient
from app.main import app
from app.routers import vessel_planning as vp
with TestClient(app) as client:
    base = "/api/vessel-planning"
    by_vessel = {b["vessel"]: b for b in sorted(vp.current_batches, key=lambda b: -b["start_minutes"])}
    running, paused, done = list(by_vessel.values())[:3]
    for batch in (running, paused, done):
        r = client.post(f"{base}/tracking/batch/{batch['uid']}/start")
        assert r.status_code == 200, r.text
    assert client.post(f"{base}/tracking/batch/{paused['uid']}/stop").status_code == 200
    assert client.post(f"{base}/tracking/batch/{done['uid']}/complete").status_code == 200
    other = next(b for b in vp.current_batches if b["uid"] not in {x["uid"] for x in (running, paused, done)})
    other["is_fixed"] = True
    vp._commit()
""")
    con = sqlite3.connect(data / "textile_production.db")
    ids = [r[0] for r in con.execute("select id from production_schedules order by id limit 3")]
    for row_id, status in zip(ids, ("RUNNING", "PAUSED", "COMPLETED")):
        con.execute("update production_schedules set status=?, is_locked=1 where id=?", (status, row_id))
    con.commit()
    con.close()
    before = _contents(data)
    statuses = {b for b, in sqlite3.connect(data / "textile_production.db").execute(
        "select status from batch_executions")}
    assert statuses == {"RUNNING", "PAUSED", "COMPLETED"} and before["execution_segments"][0] >= 3
    _server(data)
    _server(data)
    assert _contents(data) == before
    assert any(b["is_fixed"] for b in json.loads(before["plan file"])["batches"])


def test_database_in_use_without_a_schedule_is_not_seeded_or_rebuilt(data):
    _server(data)
    con = sqlite3.connect(data / "textile_production.db")
    con.execute("delete from production_schedules")
    con.commit()
    con.close()
    before = _contents(data)
    _server(data)
    assert _contents(data) == before


def test_manual_rebuild_still_works(data):
    _server(data)
    before = _contents(data)
    _server(data, """
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app) as client:
    assert client.post("/api/schedule/generate").status_code == 200
    assert client.post("/api/vessel-planning/build", json={}).status_code == 200
""")
    after = _contents(data)
    assert after["schedule_quality_score_logs"][0] > before["schedule_quality_score_logs"][0]


def test_unreadable_plan_file_is_kept_before_a_new_plan_is_written(data):
    _server(data)
    plan = data / "vessel_planning_state.json"
    plan.write_text("{ damaged", encoding="utf-8")
    _server(data)
    kept = list(data.glob("vessel_planning_state.unreadable-*.json"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{ damaged"
    assert json.loads(plan.read_text(encoding="utf-8"))["batches"]
