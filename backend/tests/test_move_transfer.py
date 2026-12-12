"""Manual moves must not disturb production, and part of a batch can be transferred.
Isolated: temporary plan file and in-memory tracking database, no live data."""
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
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

    clock = {"now": datetime(2030, 1, 7, 0, 0)}
    monkeypatch.setattr(time_sync, "utc_now", lambda: clock["now"])
    monkeypatch.setattr(tracking, "_session_factory", Session)
    monkeypatch.setattr(vp, "_execution_status_provider", tracking._execution_statuses)
    monkeypatch.setattr(vp, "_execution_progress_provider", tracking._execution_progress)
    web = FastAPI()
    web.include_router(tracking.router)
    web.include_router(vp.router)
    web.dependency_overrides[get_db] = override_db
    client = TestClient(web)
    client.clock = clock
    yield client
    vp._reset_state()


def setup(caps, orders, base=datetime(2030, 1, 7), **config):
    vp._reset_state()
    vp._set_plan_base(base)
    vp.current_vessels[:] = [{"id": i, "code": f"V{i:02d}", "min_cap": 0.0, "max_cap": float(c), "fill_pct": 0}
                             for i, c in enumerate(caps, 1)]
    vp.current_orders[:] = [{"id": i, "order_no": no, "shade": shade, "order_qty": float(qty), "stock_qty": 0.0,
                             "mins_per_batch": 120, "due_date": "31/12/2099", "priority": 2, "wash_mins": 30}
                            for i, (no, qty, shade) in enumerate(orders, 1)]
    vp.current_batches[:] = []
    vp.current_breakdowns[:] = []
    vp.current_config.update({"material_stock_kg": 1e7, "optimizer": "greedy",
                              "vessels_free_from": base.strftime("%Y-%m-%dT%H:%M"), **config})
    vp.reschedule(full=True)


def of(no):
    return next(b for b in vp.current_batches if b["order"] == no)


def request(batch, vessel, start=0, **kw):
    return {"batch_id": batch["id"], "uid": batch["uid"], "target_vessel": vessel, "target_start_min": start, **kw}


def places(*skip):
    return {b["uid"]: (b["id"], b["batch_no"], b["vessel"], b["start_minutes"], b["duration_minutes"], b["batch_kg"])
            for b in vp.current_batches if b["uid"] not in skip}


def tracked(c):
    data = c.get(f"{API}/tracking").json()
    return data["executions"], data["clock"]


def post(c, url, **kw):
    r = c.post(f"{API}/{url}", **kw)
    assert r.status_code == 200, r.text
    return r.json()


THREE = [("A", 1000, "NAVY"), ("B", 1000, "RED"), ("C", 1000, "NAVY")]


@pytest.mark.parametrize("state", ["RUNNING", "PAUSED", "COMPLETED"])
def test_moving_another_batch_keeps_production_progress(env, state):
    setup([1000, 1000, 1000, 1000], THREE)
    a, b = of("A"), of("B")
    post(env, "tracking/clock/start")
    post(env, f"tracking/batch/{a['uid']}/start")
    env.clock["now"] += timedelta(minutes=40)
    if state != "RUNNING":
        post(env, f"tracking/batch/{a['uid']}/{'stop' if state == 'PAUSED' else 'complete'}")
        env.clock["now"] += timedelta(minutes=5)
    before, kept = tracked(env), places(b["uid"])

    post(env, "move-batch", json=request(of("B"), "V04", 600))

    assert tracked(env) == before          # ids, start, elapsed, remaining, downtime, segments, clock
    assert places(b["uid"]) == kept        # nothing else moved or renumbered
    assert (of("B")["uid"], of("B")["vessel"], of("B")["start_minutes"]) == (b["uid"], "V04", 600)

    vp._load_state()                        # what a restart / page refresh reads back
    shown = {x["uid"]: x for x in env.get(f"{API}/state").json()["batches"]}
    assert shown[a["uid"]]["execution_status"] == state and tracked(env) == before


def test_batches_whose_planned_time_has_passed_are_not_restarted(env):
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    setup([1000, 1000, 1000], THREE, base=today)
    for b in vp.current_batches:            # planned earlier today, START not pressed yet
        b["start_minutes"] = max(0, vp._now_min() - 60)
    later = vp._now_min() + 600
    moving = of("B")["uid"]
    kept = places(moving)
    post(env, "move-batch", json=request(of("B"), of("B")["vessel"], later))
    assert places(moving) == kept


def test_only_the_displaced_batch_is_rearranged(env):
    setup([1000, 1000, 1000], THREE)
    a, b, c = of("A"), of("B"), of("C")
    kept = places(a["uid"], b["uid"])
    out = post(env, "move-batch", json=request(a, b["vessel"], ref_batch_id=b["id"], side="before"))
    assert places(a["uid"], b["uid"]) == kept
    assert of("B")["uid"] == b["uid"] and of("B")["id"] == b["id"] and len(out["rearranged"]) == 1
    assert vp.validate_plan()["valid"]


def test_transfer_250_of_1000_kg(env):
    setup([1000, 300], [("A", 1000, "NAVY")])
    a = of("A")
    targets = env.get(f"{API}/move-targets/{a['id']}").json()
    assert "V02" not in targets["valid"] and targets["partial"]["V02"]["max"] == 300
    body = request(a, "V02", 600, quantity=250)
    preview = post(env, "move-batch/preview", json=body)
    assert (preview["remaining"], preview["source"]["fill_after_pct"], preview["destination"]["fill_pct"]) \
        == (750, 75.0, 83.3)
    assert preview["warnings"] and len(vp.current_batches) == 1   # preview changes nothing
    assert env.post(f"{API}/move-batch", json=body).status_code == 409   # unconfirmed difference

    post(env, "move-batch", json={**body, "accept_fill_difference": True})
    post(env, "build", json={})                                    # a rebuild keeps both
    source = vp.find_batch_by_uid(a["uid"])
    new = next(x for x in vp.current_batches if x["uid"] != a["uid"])
    assert len(vp.current_batches) == 2
    assert (source["vessel"], source["batch_kg"], source["start_minutes"]) == ("V01", 750, a["start_minutes"])
    assert (new["order"], new["vessel"], new["batch_kg"], new["start_minutes"], new["batch_no"]) \
        == ("A", "V02", 250, 600, 2)
    assert vp.validate_plan()["valid"]


def test_invalid_transfers_change_nothing(env, monkeypatch):
    setup([1000, 300], [("A", 1000, "NAVY")], fill_policy="strict")
    a = of("A")
    saved = Path(vp.STATE_FILE).read_text()
    before = places()
    for quantity, text in ((350, "more than V02 holds"), (250, "differ in filling"), (0, "enter between")):
        r = env.post(f"{API}/move-batch", json=request(a, "V02", 600, quantity=quantity))
        assert r.status_code == 400 and text in r.json()["detail"], r.text
        assert quantity == 0 or "can take" in r.json()["detail"]
    span = env.get(f"{API}/move-targets/{a['id']}").json()["partial"]["V02"]

    def fail(_):
        raise HTTPException(status_code=409, detail="could not be re-planned")
    with monkeypatch.context() as m:          # rescheduling fails after the split was made
        m.setattr(vp, "_rearrange", fail)
        r = env.post(f"{API}/move-batch", json=request(a, "V02", 600, quantity=span["suggested"]))
        assert r.status_code == 409
    assert places() == before and Path(vp.STATE_FILE).read_text() == saved
    post(env, "move-batch", json=request(of("A"), "V02", 600, quantity=span["suggested"]))  # suggestion works
    assert sum(b["batch_kg"] for b in vp.current_batches) == 1000


@pytest.mark.parametrize("action", ["start", "complete", "stop"])
def test_started_batch_is_never_split(env, action):
    setup([1000, 300], [("A", 1000, "NAVY")])
    a = of("A")
    post(env, f"tracking/batch/{a['uid']}/start")
    if action != "start":
        post(env, f"tracking/batch/{a['uid']}/{action}")
    before = tracked(env)
    r = env.post(f"{API}/move-batch", json=request(of("A"), "V02", 600, quantity=250, accept_fill_difference=True))
    assert r.status_code == 409 and len(vp.current_batches) == 1 and tracked(env) == before


def test_start_between_preview_and_confirm_wins(env):
    setup([1000, 1000], [("A", 1000, "NAVY")])
    body = request(of("A"), "V02", 600)
    post(env, "move-batch/preview", json=body)
    post(env, f"tracking/batch/{body['uid']}/start")
    before = tracked(env)
    assert env.post(f"{API}/move-batch", json=body).status_code == 409
    assert of("A")["vessel"] == "V01" and tracked(env) == before


def test_locks_are_rechecked_before_saving(env, monkeypatch):
    setup([1000, 1000], [("A", 1000, "NAVY")])
    a = of("A")
    answers = iter([{}, {a["uid"]: "RUNNING"}])   # started between the first check and the save
    monkeypatch.setattr(vp, "_tracked_statuses", lambda: next(answers))
    r = env.post(f"{API}/move-batch", json=request(a, "V02", 600))
    assert r.status_code == 409 and of("A")["vessel"] == "V01"


def test_concurrent_start_waits_for_the_move(env, monkeypatch):
    setup([1000, 1000], [("A", 1000, "NAVY")])
    a = of("A")
    results, apply = [], vp._apply_move
    presser = threading.Thread(target=lambda: results.append(
        env.post(f"{API}/tracking/batch/{a['uid']}/start").status_code))

    def start_pressed_mid_move(payload):
        presser.start()
        presser.join(0.3)
        assert presser.is_alive()             # START is held until the move is saved
        return apply(payload)
    monkeypatch.setattr(vp, "_apply_move", start_pressed_mid_move)
    post(env, "move-batch", json=request(a, "V02", 600))
    presser.join(10)
    execution = tracked(env)[0][0]
    assert results == [200] and execution["vessel"] == "V02" and of("A")["vessel"] == "V02"
    assert of("A")["execution_status"] == "RUNNING"
