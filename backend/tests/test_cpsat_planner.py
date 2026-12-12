"""Phase 3: hybrid greedy + CP-SAT planner (isolated: temp plan file, no live data)."""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.routers import vessel_planning as vp
from app.services import cpsat_planner as cps
from app.services import production_rules as rules

FAR = "31/12/2099"
PAST = "01/01/2020"


def _vessels(*caps, **extra):
    return [dict({"id": i + 1, "code": f"V{i + 1}", "min_cap": 0.0, "max_cap": float(c), "fill_pct": 0},
                 **extra) for i, c in enumerate(caps)]


def _order(no, qty, shade="NAVY", due=FAR, mins=120, wash=0, priority=2, oid=1):
    return {"id": oid, "order_no": no, "shade": shade, "order_qty": float(qty), "stock_qty": 0.0,
            "mins_per_batch": mins, "due_date": due, "priority": priority, "wash_mins": wash}


@pytest.fixture
def planner():
    """Run the real planner in hybrid mode with only the given vessels and orders."""
    def setup(vessels, orders, batches=(), **config):
        vp._reset_state()
        vp.current_vessels[:] = vessels
        for i, o in enumerate(orders):
            o["id"] = i + 1
        vp.current_orders[:] = orders
        vp.current_batches[:] = list(batches)
        vp.current_breakdowns[:] = []
        vp.current_config.update({"material_stock_kg": 1e7, "optimizer": "hybrid",
                                  "solver_time_limit_s": 3.0, **config})
        vp.reschedule()
        return vp.current_batches
    yield setup
    vp._reset_state()


def _of(no):
    return sorted((b for b in vp.current_batches if b["order"] == no), key=lambda b: b["start_minutes"])


def _job(order, vessels, due_min=None):
    return cps.Job(order, order["order_qty"], vessels, due_min)


def _problem(jobs, vessels, **kw):
    return cps.Problem(jobs=jobs, fixed=kw.pop("fixed", {}), blocked=kw.pop("blocked", {}),
                       start_min=kw.pop("start_min", 0), vessel_count=len(vessels), **kw)


def _greedy(problem, vessels):
    vp.current_vessels[:] = vessels
    return vp._greedy_plan(problem)


# --- proportional splitting inside the optimiser ------------------------------------------
def test_3050kg_hybrid_gives_exact_proportional_split(planner):
    planner(_vessels(1500, 1800), [_order("Order X", 3050)])
    got = sorted((b["vessel"], b["batch_kg"], b["fill_pct_exact"]) for b in _of("Order X"))
    assert got == [("V1", 1386, 92.40), ("V2", 1664, 92.44)]
    report = vp.solver_report()
    assert report["solver"]["status"] in ("OPTIMAL", "FEASIBLE") and "cpsat" in report
    assert "gap" in report["solver"]["stage1"] and report["solver"]["wall_s"] >= 0


def test_3050kg_from_cpsat_alone():
    vessels = _vessels(1500, 1800)
    problem = _problem([_job(_order("X", 3050), vessels)], vessels)
    result, report = cps.solve(problem, [], time_limit_s=3)  # no greedy hint
    assert sorted((p.vessel["code"], p.kg) for p in result) == [("V1", 1386), ("V2", 1664)]
    assert cps.validate(problem, result) == []


# --- better vessel combinations than the greedy ------------------------------------------
def test_cpsat_avoids_a_late_order_the_greedy_creates():
    vessels = _vessels(1000, 1000)
    vessels[1]["compatible_shades"] = ["RED"]             # NAVY can only use V1
    a, b = _order("A", 900, "RED"), _order("B", 900, "NAVY")
    problem = _problem([_job(a, vessels, 130), _job(b, [vessels[0]], 130)], vessels)
    greedy = _greedy(problem, vessels)
    result, _ = cps.solve(problem, greedy, time_limit_s=3)
    assert cps.evaluate(problem, greedy)["late_orders"] == 1
    assert cps.evaluate(problem, result)["late_orders"] == 0
    assert cps.validate(problem, result) == []


def test_medium_problem_starts_from_the_greedy_plan():
    """Regression: the solver used to return nothing on ~20 orders despite the greedy hint."""
    vessels = _vessels(1800, 750, 150, 900, 300, 1500, 500, 1100)
    jobs = [_job(_order(f"M{i:02d}", 800 + 150 * i, ["NAVY", "RED"][i % 2], mins=240, wash=45), vessels,
                 1440 + 90 * i) for i in range(20)]
    problem = _problem(jobs, vessels)
    greedy = _greedy(problem, vessels)
    result, report = cps.solve(problem, greedy, time_limit_s=10)
    assert result, report
    assert cps.validate(problem, result) == []
    g, c = cps.evaluate(problem, greedy), cps.evaluate(problem, result)
    assert (c["unscheduled_kg"], c["weighted_late"], c["weighted_tardiness_min"]) <= (
        g["unscheduled_kg"], g["weighted_late"], g["weighted_tardiness_min"])


# --- multiple cycles, due dates, capacity -------------------------------------------------
def test_multiple_cycles_on_one_vessel(planner):
    planner(_vessels(1000), [_order("C", 3500, wash=30)])
    batches = _of("C")
    assert [b["batch_kg"] for b in batches] == [875, 875, 875, 875]
    for a, b in zip(batches, batches[1:]):
        assert b["start_minutes"] >= a["start_minutes"] + a["duration_minutes"] + 30
        assert b["wash_before"] == "30 min"


def test_realistic_future_due_dates_are_met_and_nothing_is_delayed(planner):
    due = (datetime.now() + timedelta(days=3)).strftime("%d/%m/%Y")
    planner(_vessels(500, 700, 1100), [_order(f"F{i}", 400 + 100 * i, due=due) for i in range(5)])
    m = vp.solver_report()
    used = m[m["used"]]
    assert used["late_orders"] == 0 and used["unscheduled_kg"] == 0
    earliest = max(vp._minutes_from_base(vp.current_config["vessels_free_from"]), vp._now_min())
    assert min(b["start_minutes"] for b in vp.current_batches) <= earliest  # no idle gap up front


def test_overdue_orders_are_still_planned_and_reported_late(planner):
    planner(_vessels(1000), [_order("OLD", 1500, due=PAST)])
    assert round(sum(b["batch_kg"] for b in _of("OLD")), 2) == 1500
    assert vp.current_orders[0]["split"]["late_min"] > 0


def test_insufficient_capacity_reports_unscheduled_and_lateness(planner):
    vessels = _vessels(1500, 1500)
    for v in vessels:
        v["min_cap"] = 1000.0
    planner(vessels, [_order("SMALL", 800), _order("BIG", 12000, due=PAST)])
    assert _of("SMALL") == [] and vp.current_orders[0]["split"]["unscheduled_kg"] == 800
    assert round(sum(b["batch_kg"] for b in _of("BIG")), 2) == 12000
    assert all(1000 <= b["batch_kg"] <= 1500 for b in _of("BIG"))
    assert vp.current_orders[1]["split"]["late_min"] > 0


# --- vessel specific durations, washing, working hours, material ---------------------------
def test_vessel_specific_durations(planner):
    vessels = _vessels(1000, 1000)
    vessels[0].update(processing_factor=2.0, load_mins=10, unload_mins=5)
    assert rules.batch_duration(_order("D", 1), vessels[0]) == 255
    assert rules.batch_duration(_order("D", 1), vessels[1]) == 120
    planner(vessels, [_order("D", 900)])
    assert [(b["vessel"], b["duration_minutes"]) for b in _of("D")] == [("V2", 120)]
    planner(vessels[:1], [_order("D", 900)])
    assert _of("D")[0]["duration_minutes"] == 255


@pytest.mark.parametrize("allow_zero, expected_wash", [(True, 60), (False, 120)])
def test_sequence_dependent_washing(planner, allow_zero, expected_wash):
    orders = [_order("R1", 900, "RED", wash=60), _order("B1", 900, "BLUE", wash=60),
              _order("R2", 900, "RED", wash=60)]
    planner(_vessels(1000), orders, cleaning_rules={"zero_wash_same_shade": allow_zero})
    used = vp.solver_report()[vp.solver_report()["used"]]
    assert used["wash_min"] == expected_wash
    shades = [b["shade"] for b in sorted(vp.current_batches, key=lambda b: b["start_minutes"])]
    if allow_zero:  # same shades run back to back, and the washing label follows the sequence
        assert shades.index("RED") + 1 == len(shades) - 1 - shades[::-1].index("RED")
        assert "0 min" in [b["wash_before"] for b in vp.current_batches]


def test_working_hours_are_respected(planner):
    planner(_vessels(1000), [_order("W", 5000, mins=200)], working_hours={"start": "06:00", "end": "14:00"})
    assert len(_of("W")) == 5
    for b in _of("W"):
        start = b["start_minutes"] % 1440
        assert 6 * 60 <= start and start + b["duration_minutes"] <= 14 * 60


def test_material_stock_enforced_only_when_configured(planner):
    planner(_vessels(1000), [_order("M", 900)], material_stock_kg=500, enforce_material_stock=True)
    assert sum(b["batch_kg"] for b in _of("M")) == 500
    assert vp.current_orders[0]["split"]["unscheduled_kg"] == 400


def test_no_new_production_in_the_past(planner):
    vp_past = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%dT06:00")
    planner(_vessels(1000), [_order("P", 900)])
    vp.build_schedule({"vessels_free_from": vp_past})
    assert all(b["start_minutes"] >= vp._now_min() - 1 for b in vp.current_batches)
    with pytest.raises(HTTPException):
        vp.move_batch(vp.MoveBatchRequest(batch_id=vp.current_batches[0]["id"], target_vessel="V1",
                                          target_start_min=0))


# --- protection of production and manual locks ----------------------------------------------
def _held(uid, start, **flags):
    return dict({"id": 1, "uid": uid, "order": "H", "shade": "NAVY", "batch_no": 1, "plan": "New",
                 "vessel": "V1", "min_cap": 0.0, "max_cap": 1500.0, "batch_kg": 1386.0, "fill_pct": 92,
                 "wash_before": "-", "start_minutes": start, "duration_minutes": 120, "is_fixed": False},
                **flags)


@pytest.mark.parametrize("flags", [
    {"execution_started": True, "execution_status": "RUNNING"},
    {"execution_started": True, "execution_status": "PAUSED"},
    {"moved_by_hand": True},
    {"is_fixed": True},
])
def test_running_paused_and_manually_locked_batches_never_move(planner, flags):
    start = vp._now_min() + 200
    held = _held("held-uid", start, **flags)
    planner(_vessels(1500, 1800), [_order("H", 3050, wash=30), _order("N", 1400, wash=30)],
            batches=[dict(held)])
    kept = vp.find_batch_by_uid("held-uid")
    assert (kept["vessel"], kept["start_minutes"], kept["batch_kg"]) == ("V1", start, 1386.0)
    assert round(sum(b["batch_kg"] for b in _of("H")), 2) == 3050
    for b in vp.current_batches:  # new work on V1 leaves room for washing around the held batch
        if b["uid"] != "held-uid" and b["vessel"] == "V1":
            end = b["start_minutes"] + b["duration_minutes"]
            assert end + 30 <= start or b["start_minutes"] >= start + 120 + 30
    assert vp._schedule_problems(vp.current_batches) == {}


# --- solver reliability ---------------------------------------------------------------------
@pytest.mark.parametrize("behaviour", ["timeout", "crash", "invalid"])
def test_solver_failure_falls_back_to_validated_greedy(planner, monkeypatch, behaviour):
    def fake(problem, hint, **kw):
        if behaviour == "crash":
            raise RuntimeError("solver exploded")
        if behaviour == "timeout":
            return None, {"status": "UNKNOWN"}
        bad = [cps.Placement(p.order_no, p.vessel, p.kg, problem.start_min, p.duration) for p in hint]
        return bad, {"status": "FEASIBLE"}  # all batches on top of each other
    monkeypatch.setattr(cps, "solve", fake)
    planner(_vessels(1000), [_order("T", 2000)])
    report = vp.solver_report()
    assert report["used"] == "greedy" and len(_of("T")) == 2
    assert vp._schedule_problems(vp.current_batches) == {}
    if behaviour == "invalid":
        assert report["rejected"]


def test_real_tiny_time_limit_still_publishes_a_valid_plan(planner):
    planner(_vessels(500, 700, 1100, 1500), [_order(f"Q{i}", 900 + 50 * i, wash=20) for i in range(12)],
            solver_time_limit_s=0.1)
    assert vp._schedule_problems(vp.current_batches) == {}
    assert abs(sum(b["batch_kg"] for b in vp.current_batches) - sum(900 + 50 * i for i in range(12))) < 1e-6


def test_invalid_plan_is_never_published(planner, monkeypatch):
    planner(_vessels(1000), [_order("K", 900)])
    before = [dict(b) for b in vp.current_batches]
    with monkeypatch.context() as m:  # undone before the fixture replans on teardown
        m.setattr(vp, "_greedy_plan", lambda problem: [
            cps.Placement("K", vp.current_vessels[0], 5000.0, problem.start_min, 120)])
        m.setattr(cps, "solve", lambda *a, **k: (None, {"status": "UNKNOWN"}))
        with pytest.raises(HTTPException) as e:
            vp.build_schedule({})  # full rebuild: only the broken planners are available
        assert e.value.status_code == 409
        assert vp.current_batches == before
        # an unrelated change keeps the previous valid plan (local repair, no broken planner)
        vp.add_downtime(vp.DowntimeCreate(vessel="V1", start_time="2099-01-01T00:00",
                                          end_time="2099-01-01T01:00", reason="x"))
    assert [b["uid"] for b in vp.current_batches] == [b["uid"] for b in before]


@pytest.mark.parametrize("bad", [
    {"optimizer": "magic"}, {"solver_time_limit_s": 0}, {"solver_workers": "x"},
    {"working_hours": {"start": "9"}}, {"cleaning_rules": {"skip_all": True}},
])
def test_solver_settings_are_validated(planner, bad):
    planner(_vessels(1000), [_order("S", 500)])
    with pytest.raises(HTTPException) as e:
        vp.build_schedule(bad)
    assert e.value.status_code == 400
