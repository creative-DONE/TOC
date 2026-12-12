"""Phase 1: production locking and schedule validation.

Runs on an in-memory tracking database, the temporary planning-state file from conftest
and a fake clock - never the real factory database or saved plan.
"""
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import Base, get_db
import app.models  # noqa: F401
from app.routers import tracking, vessel_planning as vp
from app.services import time_sync

API = "/api/vessel-planning"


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

    clock = {"now": datetime(2026, 11, 30, 3, 30)}
    monkeypatch.setattr(time_sync, "utc_now", lambda: clock["now"])
    monkeypatch.setattr(tracking, "_session_factory", Session)
    monkeypatch.setattr(vp, "_execution_status_provider", tracking._execution_statuses)
    app = FastAPI()
    app.include_router(tracking.router)
    app.include_router(vp.router)
    app.dependency_overrides[get_db] = override_db
    vp._reset_state()
    yield TestClient(app)
    vp._reset_state()


def _start(c, uid):
    r = c.post(f"{API}/tracking/batch/{uid}/start")
    assert r.status_code == 200, r.text


def _batch(uid):
    return vp.find_batch_by_uid(uid)


def _running(c):
    b = vp.current_batches[0]
    _start(c, b["uid"])
    return b["uid"]


def _paused(c):
    uid = _running(c)
    assert c.post(f"{API}/tracking/batch/{uid}/stop").status_code == 200
    return uid


def _completed(c):
    uid = _running(c)
    assert c.post(f"{API}/tracking/batch/{uid}/complete").status_code == 200
    return uid


def _fingerprint(uid):
    b = _batch(uid)
    return (b["uid"], b["vessel"], b["start_minutes"], b["duration_minutes"], b["batch_kg"])


# --- running / paused / completed batches are protected ------------------------------
@pytest.mark.parametrize("make", [_running, _paused, _completed])
def test_started_batch_cannot_be_moved_edited_or_deleted(env, make):
    uid = make(env)
    b = _batch(uid)
    before = _fingerprint(uid)
    other = next(v["code"] for v in vp.current_vessels if v["code"] != b["vessel"])

    r = env.post(f"{API}/move-batch", json={"batch_id": b["id"], "target_vessel": other, "target_start_min": 0})
    assert r.status_code == 409 and "cannot be moved" in r.json()["detail"]
    r = env.put(f"{API}/batch/{b['id']}", json={"batch_kg": b["batch_kg"] - 1, "start_minutes": 5})
    assert r.status_code == 409 and "quantity" in r.json()["detail"]
    r = env.delete(f"{API}/batch/{b['id']}")
    assert r.status_code == 409
    assert _fingerprint(uid) == before
    assert vp.production_status(_batch(uid)) == {"_running": "RUNNING", "_paused": "PAUSED",
                                                 "_completed": "COMPLETED"}[make.__name__]


def test_unchanged_values_from_edit_window_are_accepted_for_started_batch(env):
    uid = _running(env)
    b = _batch(uid)
    r = env.put(f"{API}/batch/{b['id']}", json={
        "order": b["order"], "vessel": b["vessel"], "batch_kg": b["batch_kg"],
        "start_minutes": b["start_minutes"], "duration_minutes": b["duration_minutes"]})
    assert r.status_code == 200
    assert _fingerprint(uid)[1:] == (b["vessel"], b["start_minutes"], b["duration_minutes"], b["batch_kg"])


def test_order_and_vessel_changes_that_affect_production_are_refused(env):
    uid = _running(env)
    b = _batch(uid)
    order = next(o for o in vp.current_orders if o["order_no"] == b["order"])
    vessel = vp._vessel_by_code(b["vessel"])

    assert env.delete(f"{API}/order/{order['id']}").status_code == 409
    assert env.put(f"{API}/order/{order['id']}", json={"shade": "ZZZ-NEW"}).status_code == 409
    assert env.put(f"{API}/order/{order['id']}", json={"order_qty": b["batch_kg"] / 2}).status_code == 409
    assert env.delete(f"{API}/vessel/{vessel['id']}").status_code == 409
    assert env.put(f"{API}/vessel/{vessel['id']}", json={"code": "RENAMED"}).status_code == 409
    r = env.put(f"{API}/vessel/{vessel['id']}", json={"max_cap": b["batch_kg"] / 2, "min_cap": 0})
    assert r.status_code == 409
    assert env.post(f"{API}/reset").status_code == 409
    # harmless changes still work and keep the batch in place
    before = _fingerprint(uid)
    assert env.put(f"{API}/order/{order['id']}", json={"priority": 1}).status_code == 200
    assert _fingerprint(uid) == before


def test_lock_comes_from_tracking_database_not_only_plan_flags(env):
    uid = _running(env)
    b = _batch(uid)
    b.pop("execution_status", None)
    b.pop("execution_started", None)  # e.g. an older saved plan file
    r = env.post(f"{API}/move-batch", json={"batch_id": b["id"], "target_vessel": b["vessel"], "target_start_min": 0})
    assert r.status_code == 409
    assert _batch(uid)["execution_status"] == "RUNNING"


# --- capacity and overlap validation ---------------------------------------------------
def test_capacity_limit_is_enforced(env):
    b = next(x for x in vp.current_batches)
    vessel = vp._vessel_by_code(b["vessel"])
    r = env.put(f"{API}/batch/{b['id']}", json={"batch_kg": vessel["max_cap"] + 1})
    assert r.status_code == 400
    small = min(vp.current_vessels, key=lambda v: v["max_cap"])
    heavy = next((x for x in vp.current_batches if x["batch_kg"] > small["max_cap"]), None)
    if heavy is not None:
        r = env.post(f"{API}/move-batch", json={"batch_id": heavy["id"], "target_vessel": small["code"],
                                                "target_start_min": 0})
        assert r.status_code == 400


def test_moving_onto_a_running_batch_is_rejected_and_plan_restored(env):
    uid = _running(env)
    running = _batch(uid)
    vessel = vp._vessel_by_code(running["vessel"])
    mover = next(x for x in vp.current_batches
                 if x["uid"] != uid and x["batch_kg"] <= vessel["max_cap"])
    state_before = Path(vp.STATE_FILE).read_text(encoding="utf-8")
    mover_before = dict(mover)

    r = env.post(f"{API}/move-batch", json={"batch_id": mover["id"], "target_vessel": running["vessel"],
                                            "target_start_min": running["start_minutes"]})
    assert r.status_code == 409 and "overlap" in r.json()["detail"]
    restored = vp.find_batch_by_uid(mover["uid"])
    assert (restored["vessel"], restored["start_minutes"]) == (mover_before["vessel"], mover_before["start_minutes"])
    assert not restored.get("moved_by_hand")
    assert Path(vp.STATE_FILE).read_text(encoding="utf-8") == state_before  # nothing saved
    assert vp.validate_plan()["valid"]


def test_planner_never_produces_overlaps(env):
    _running(env)
    env.post(f"{API}/order", json={"order_no": "Order 90", "shade": "NAVY", "order_qty": 900})
    env.post(f"{API}/downtime", json={"vessel": vp.current_vessels[0]["code"], "start_time": "2026-12-01T00:00",
                                      "end_time": "2026-12-01T06:00", "reason": "maintenance"})
    assert vp._schedule_problems(vp.current_batches) == {}


# --- stable execution identifiers ------------------------------------------------------
def test_execution_identity_survives_replanning(env):
    uid = _running(env)
    before = _fingerprint(uid)
    env.post(f"{API}/order", json={"order_no": "Order 91", "shade": "TEAL", "order_qty": 700})
    env.post(f"{API}/build", json={})
    o = vp.current_orders[-1]
    env.delete(f"{API}/order/{o['id']}")
    assert _fingerprint(uid) == before
    payload = env.get(f"{API}/tracking").json()
    assert any(e["batch_uid"] == uid for e in payload["executions"])
    assert len({b["uid"] for b in vp.current_batches}) == len(vp.current_batches)


def test_concurrent_start_and_replanning_keep_execution_linked(env):
    uids = [b["uid"] for b in vp.current_batches[:3]]
    errors = []

    def add(i):
        r = env.post(f"{API}/order", json={"order_no": f"Order {200 + i}", "shade": "RED", "order_qty": 300})
        if r.status_code != 200:
            errors.append(r.text)

    def start(uid):
        r = env.post(f"{API}/tracking/batch/{uid}/start")
        if r.status_code not in (200, 404):
            errors.append(r.text)

    threads = [threading.Thread(target=add, args=(i,)) for i in range(6)]
    threads += [threading.Thread(target=start, args=(u,)) for u in uids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    statuses = tracking._execution_statuses()
    for uid in statuses:  # every recorded execution still points at a locked plan batch
        b = vp.find_batch_by_uid(uid)
        assert b is not None and vp.production_status(b) == "RUNNING"
    assert vp._schedule_problems(vp.current_batches) == {}
