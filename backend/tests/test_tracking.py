"""Production tracking: main clock and per-batch execution, on an in-memory database
with a controllable clock (never touches the real factory DB or the network)."""
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
import app.models  # noqa: F401  (registers the tracking tables)
from app.routers import tracking, vessel_planning as vp
from app.services import time_sync


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 11, 30, 3, 30)  # 09:00 IST, stored as UTC

    def advance(self, minutes):
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)

    def override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    clock = FakeClock()
    monkeypatch.setattr(time_sync, "utc_now", lambda: clock.now)
    monkeypatch.setattr(tracking, "_session_factory", Session)
    monkeypatch.setattr(vp, "_execution_status_provider", tracking._execution_statuses)
    app = FastAPI()
    app.include_router(tracking.router)
    app.include_router(vp.router)
    app.dependency_overrides[get_db] = override_db
    vp._reset_state()
    yield TestClient(app), clock
    vp._reset_state()


def _ex(payload, uid):
    return next(e for e in payload["executions"] if e["batch_uid"] == uid)


def test_main_clock_start_stop_restart_uses_new_current_time(env):
    client, clock = env
    s1 = client.post("/api/vessel-planning/tracking/clock/start").json()
    assert s1["clock"]["status"] == "RUNNING"
    assert s1["clock"]["started_at"] == "2026-11-30T03:30:00.000Z"
    assert client.post("/api/vessel-planning/tracking/clock/start").status_code == 409  # no duplicate session

    clock.advance(45)
    s2 = client.post("/api/vessel-planning/tracking/clock/stop").json()
    assert s2["clock"]["status"] == "STOPPED" and s2["clock"]["stopped_at"] == "2026-11-30T04:15:00.000Z"
    assert client.post("/api/vessel-planning/tracking/clock/stop").status_code == 409

    clock.advance(30)
    s3 = client.post("/api/vessel-planning/tracking/clock/start").json()
    assert s3["clock"]["started_at"] == "2026-11-30T04:45:00.000Z"  # the actual new time, not the stop time
    assert len(s3["clock"]["sessions"]) == 2                          # history kept
    assert s3["clock"]["sessions"][1]["stopped_at"] == "2026-11-30T04:15:00.000Z"


def test_batch_stop_restart_records_downtime_like_the_b11_example(env):
    client, clock = env
    batch = vp.current_batches[0]
    uid, planned_start = batch["uid"], batch["start_minutes"]
    url = f"/api/vessel-planning/tracking/batch/{uid}"

    client.post(f"{url}/start")                 # 09:00
    clock.advance(60)
    p = client.post(f"{url}/stop").json()       # 10:00
    assert _ex(p, uid)["status"] == "PAUSED"
    assert client.post(f"{url}/stop").status_code == 409

    clock.advance(60)
    p = client.post(f"{url}/start").json()      # 11:00 restart
    ex = _ex(p, uid)
    assert ex["status"] == "RUNNING"
    assert len(ex["segments"]) == 2 and ex["segments"][1]["is_restart"]
    assert ex["segments"][1]["downtime_before_min"] == 60
    assert client.post(f"{url}/start").status_code == 409

    clock.advance(120)
    p = client.post(f"{url}/complete").json()   # 13:00
    m = _ex(p, uid)["metrics"]
    assert _ex(p, uid)["status"] == "COMPLETED"
    assert m["running_min"] == 180 and m["downtime_min"] == 60 and m["interruptions"] == 1
    assert m["elapsed_min"] == 240 and m["utilization_pct"] == 75.0
    assert _ex(p, uid)["completed_at"] == "2026-11-30T07:30:00.000Z"
    # The plan itself is untouched
    assert vp.find_batch_by_uid(uid)["start_minutes"] == planned_start


def test_vessels_and_main_clock_are_independent(env):
    client, clock = env
    a, b = vp.current_batches[0]["uid"], vp.current_batches[1]["uid"]
    base = "/api/vessel-planning/tracking"
    client.post(f"{base}/clock/start")
    client.post(f"{base}/batch/{a}/start")
    client.post(f"{base}/batch/{b}/start")
    clock.advance(10)

    p = client.post(f"{base}/batch/{a}/stop").json()
    assert _ex(p, a)["status"] == "PAUSED"
    assert _ex(p, b)["status"] == "RUNNING"           # other vessel keeps running
    assert p["clock"]["status"] == "RUNNING"          # main clock keeps running

    p = client.post(f"{base}/clock/stop").json()
    assert p["clock"]["status"] == "STOPPED"
    assert _ex(p, b)["status"] == "RUNNING"           # main STOP does not stop vessels
    assert _ex(p, a)["status"] == "PAUSED"


def test_started_batch_stays_in_place_when_plan_changes(env):
    client, clock = env
    batch = vp.current_batches[0]
    uid, start, vessel = batch["uid"], batch["start_minutes"], batch["vessel"]
    client.post(f"/api/vessel-planning/tracking/batch/{uid}/start")

    vp.add_order(vp.OrderCreate(order_no="Order 50", shade="TEAL", order_qty=300))  # triggers re-planning
    kept = vp.find_batch_by_uid(uid)
    assert kept is not None and kept["start_minutes"] == start and kept["vessel"] == vessel


def test_unknown_or_not_started_batches_are_rejected(env):
    client, _ = env
    assert client.post("/api/vessel-planning/tracking/batch/nope/start").status_code == 404
    uid = vp.current_batches[0]["uid"]
    assert client.post(f"/api/vessel-planning/tracking/batch/{uid}/stop").status_code == 409
    assert client.post(f"/api/vessel-planning/tracking/batch/{uid}/complete").status_code == 409


def test_vessel_metrics_summarise_executions(env):
    client, clock = env
    uid = vp.current_batches[0]["uid"]
    vessel = vp.current_batches[0]["vessel"]
    client.post(f"/api/vessel-planning/tracking/batch/{uid}/start")
    clock.advance(30)
    client.post(f"/api/vessel-planning/tracking/batch/{uid}/stop")
    clock.advance(15)
    p = client.get("/api/vessel-planning/tracking").json()
    vm = next(v for v in p["vessel_metrics"] if v["vessel"] == vessel)
    assert vm["running_min"] == 30 and vm["downtime_min"] == 15 and vm["interruptions"] == 1 and vm["paused"] == 1
