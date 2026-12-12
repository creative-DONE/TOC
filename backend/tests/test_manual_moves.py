"""Phase 6.1: manual (drag and drop) moves. Isolated: temporary plan file, no live data."""
from datetime import datetime

import pytest
from fastapi import HTTPException

from app.routers import vessel_planning as vp

BASE = datetime(2030, 1, 7)


def _vessel(i, cap=1000, min_cap=0, **extra):
    return dict({"id": i, "code": f"V{i:02d}", "min_cap": float(min_cap), "max_cap": float(cap), "fill_pct": 0},
                **extra)


def _order(no, qty=1000, shade="NAVY", mins=120):
    return {"id": 0, "order_no": no, "shade": shade, "order_qty": float(qty), "stock_qty": 0.0,
            "mins_per_batch": mins, "due_date": "31/12/2099", "priority": 2, "wash_mins": 30}


@pytest.fixture
def planner():
    def setup(vessels, orders, **config):
        vp._reset_state()
        vp._set_plan_base(BASE)
        vp.current_vessels[:] = vessels
        for i, o in enumerate(orders):
            o["id"] = i + 1
        vp.current_orders[:] = orders
        vp.current_batches[:] = []
        vp.current_breakdowns[:] = []
        vp.current_config.update({"material_stock_kg": 1e7, "optimizer": "greedy",
                                  "vessels_free_from": "2030-01-07T00:00", **config})
        vp.reschedule(full=True)
    yield setup
    vp._reset_state()


def _of(no):
    return next(b for b in vp.current_batches if b["order"] == no)


def _move(batch, vessel, start=0, **kw):
    return vp.MoveBatchRequest(batch_id=batch["id"], uid=batch["uid"], target_vessel=vessel,
                               target_start_min=start, **kw)


def _snapshot():
    return {b["uid"]: (b["vessel"], b["start_minutes"], b["batch_kg"]) for b in vp.current_batches}


def _refused(payload, text):
    before = _snapshot()
    for call in (vp.preview_move, vp.move_batch):
        with pytest.raises(HTTPException) as err:
            call(payload)
        assert text in err.value.detail, err.value.detail
    assert _snapshot() == before


def _no_overlap():
    assert vp.validate_plan()["valid"]


def test_move_in_time_and_to_another_vessel_is_kept(planner):
    planner([_vessel(1), _vessel(2)], [_order("A"), _order("B", shade="RED")])
    a = _of("A")
    uid = a["uid"]
    preview = vp.preview_move(_move(a, "V02", 600))
    assert preview["start_minutes"] == 600 and _of("A")["start_minutes"] == 0  # preview changes nothing
    vp.move_batch(_move(_of("A"), "V02", 600))
    vp.build_schedule({})  # a later rebuild keeps the chosen placement
    a = _of("A")
    assert (a["uid"], a["vessel"], a["start_minutes"], a["moved_by_hand"]) == (uid, "V02", 600, True)
    _no_overlap()


@pytest.mark.parametrize("optimizer", ["greedy", "hybrid"])
def test_before_and_after_another_batch(planner, optimizer):
    planner([_vessel(1), _vessel(2)], [_order("A"), _order("B", shade="RED")], optimizer=optimizer)
    a, b = _of("A"), _of("B")
    vp.move_batch(_move(a, b["vessel"], ref_batch_id=b["id"], side="before"))
    assert _of("A")["start_minutes"] == 0
    assert _of("B")["start_minutes"] >= 150 or _of("B")["vessel"] != _of("A")["vessel"]  # washing kept
    _no_overlap()
    a, b = _of("A"), _of("B")
    vp.move_batch(_move(b, a["vessel"], ref_batch_id=a["id"], side="after"))
    assert _of("B")["start_minutes"] == 150 and _of("B")["vessel"] == _of("A")["vessel"]
    _no_overlap()


@pytest.mark.parametrize("flags", [{"execution_status": "RUNNING", "execution_started": True},
                                   {"execution_status": "PAUSED", "execution_started": True},
                                   {"execution_status": "COMPLETED", "execution_started": True},
                                   {"is_fixed": True}])
def test_started_and_fixed_batches_cannot_be_dragged(planner, flags):
    planner([_vessel(1), _vessel(2)], [_order("A")])
    _of("A").update(flags)
    with pytest.raises(HTTPException):
        vp.move_targets(_of("A")["id"])
    with pytest.raises(HTTPException):
        vp.move_batch(_move(_of("A"), "V02", 600))
    assert _of("A")["start_minutes"] == 0 and _of("A")["vessel"] == "V01"


def test_vessel_limits_and_compatibility(planner):
    planner([_vessel(1), _vessel(2, 800), _vessel(3, 2000, 1500), _vessel(4, compatible_shades=["RED"])],
            [_order("A")])
    a = _of("A")
    assert a["vessel"] == "V01" and vp.move_targets(a["id"])["valid"] == ["V01"]
    _refused(_move(a, "V02", 600), "more than V02 holds")
    _refused(_move(a, "V03", 600), "below V03's minimum")
    _refused(_move(a, "V04", 600), "not compatible")


def test_filling_difference_is_enforced(planner):
    planner([_vessel(1), _vessel(2), _vessel(3, 1600)], [_order("A", 2000)], fill_policy="strict")
    batch = _of("A")
    assert "V03" in vp.move_targets(batch["id"])["refused"]
    _refused(_move(batch, "V03", 600), "differ in filling")


def test_past_overlap_downtime_resources_and_material(planner):
    planner([_vessel(1), _vessel(2)], [_order("A"), _order("B", shade="RED")])
    b = _of("B")
    vp.move_batch(_move(b, "V02", 600))
    a = _of("A")
    _refused(_move(a, "V02", 650), "overlap")           # hand-placed batch never moves
    _refused(_move(a, "V02", 735), "overlap")           # inside B's washing time
    _refused(_move(a, "V01", -10 ** 7), "past")
    vp.current_breakdowns.append({"id": 1, "vessel": "V02", "start_time": "2030-01-07T20:00",
                                  "end_time": "2030-01-07T23:00", "reason": "repair"})
    _refused(_move(a, "V02", 1200), "not available")
    vp.current_config["resources"] = [{"name": "operators", "capacity": 1, "per_batch": 1,
                                       "per_vessel": {}, "unavailable": []}]
    _refused(_move(a, "V01", 620), "operators")
    vp.current_config["resources"] = []
    vp.current_config["material_limits"] = {"NAVY": {"available_from": "2030-01-08T00:00"}}
    _refused(_move(a, "V01", 300), "dye")


def test_stale_screen_is_refused(planner):
    planner([_vessel(1), _vessel(2)], [_order("A")])
    stale = _move(_of("A"), "V02", 600)
    stale.uid = "something-else"
    _refused(stale, "reload")
