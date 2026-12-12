"""Phase 5: filling policies, shared resources, material limits, stability, default due date
and schedule evaluation. Isolated: temporary plan file, no live data."""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.routers import vessel_planning as vp
from app.services import cpsat_planner as cps
from app.services import resources as res
from app.services import rolling_horizon as rolling

BASE = datetime(2030, 1, 7)
FAR = "31/12/2099"


def _vessel(i, cap, min_cap=0):
    return {"id": i, "code": f"V{i:02d}", "min_cap": float(min_cap), "max_cap": float(cap), "fill_pct": 0}


def _order(no, qty, shade="NAVY", due=FAR, mins=120, priority=2):
    return {"id": 0, "order_no": no, "shade": shade, "order_qty": float(qty), "stock_qty": 0.0,
            "mins_per_batch": mins, "due_date": due, "priority": priority, "wash_mins": 0}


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
        return vp.current_batches
    yield setup
    vp._reset_state()


def _of(no):
    return sorted((b for b in vp.current_batches if b["order"] == no), key=lambda b: b["start_minutes"])


def _snapshot():
    return {b["uid"]: (b["order"], b["vessel"], b["start_minutes"], b["batch_kg"]) for b in vp.current_batches}


def _spread(no):
    fills = [b["fill_pct_exact"] for b in _of(no)]
    return max(fills) - min(fills)


def _tight():
    """1200 kg due today, 16 h cycles. Within 2 points only two cycles on V01 work (late);
    700 + 500 kg in parallel is on time but 30 points apart."""
    return [_vessel(1, 1000), _vessel(2, 500, 500)], [_order("A", 1200, due="07/01/2030", mins=960)]


# --- filling policies ---------------------------------------------------------------------------
@pytest.mark.parametrize("optimizer", ["greedy", "hybrid"])
def test_strict_never_exceeds_the_tolerance_even_when_late(planner, optimizer):
    planner(*_tight(), fill_policy="strict", optimizer=optimizer)
    assert _spread("A") <= 2.011 and sum(b["batch_kg"] for b in _of("A")) == 1200
    assert vp.current_orders[0]["split"]["late_min"] > 0
    assert vp.fill_approvals()["pending"] is None
    with pytest.raises(HTTPException) as err:
        vp.approve_fill_deviation(vp.FillApproval(approved_by="planner"))
    assert err.value.status_code == 404


def test_flexible_proposes_the_deviation_and_waits_for_approval(planner):
    planner(*_tight(), optimizer="hybrid")  # only the optimiser makes unequal fills
    before = _snapshot()
    assert _spread("A") <= 2.011  # nothing over tolerance is published without approval
    pending = vp.fill_approvals()["pending"]
    assert pending["orders"][0]["order"] == "A" and pending["orders"][0]["fill_difference_pct"] > 2
    assert pending["with_approval"]["late_orders"] == 0 < pending["without_approval"]["late_orders"]
    assert _snapshot() == before

    vp.approve_fill_deviation(vp.FillApproval(approved_by="planner"))
    assert _spread("A") > 2 and sum(b["batch_kg"] for b in _of("A")) == 1200
    split = vp.current_orders[0]["split"]
    assert split["late_min"] == 0 and not split["within_tolerance"] and "approved by planner" in split["notes"][0]
    assert vp.fill_approvals()["pending"] is None and vp.fill_approvals()["approved"][0]["order"] == "A"


def test_rejected_deviation_is_not_proposed_again_until_the_order_changes(planner):
    planner(*_tight(), optimizer="hybrid")
    vp.reject_fill_deviation()
    vp.reschedule(full=True)
    assert _spread("A") <= 2.011 and vp.fill_approvals()["pending"] is None
    vp.current_orders[0]["order_qty"] = 1250.0
    vp.reschedule(full=True)
    assert vp.fill_approvals()["pending"] is not None


def test_second_search_only_runs_when_something_changed(planner, monkeypatch):
    planner(*_tight(), optimizer="hybrid")
    pending = vp.fill_approvals()["pending"]
    with monkeypatch.context() as patch:
        patch.setattr(rolling, "optimise", lambda *a, **k: pytest.fail("searched again"))
        vp.reschedule()
    assert vp.fill_approvals()["pending"] == pending


def test_stale_approval_is_refused(planner):
    planner(*_tight(), optimizer="hybrid")
    vp.current_orders[0]["order_qty"] = 1100.0
    with pytest.raises(HTTPException) as err:
        vp.approve_fill_deviation(vp.FillApproval(approved_by="planner"))
    assert err.value.status_code == 409


def test_switching_to_strict_withdraws_an_approval(planner):
    planner(*_tight(), optimizer="hybrid")
    vp.approve_fill_deviation(vp.FillApproval(approved_by="planner"))
    vp.build_schedule({"fill_policy": "strict"})
    assert _spread("A") <= 2.011 and vp.current_config["strict_fill_tolerance"] is True


def test_invalid_policy_is_rejected(planner):
    planner(*_tight())
    with pytest.raises(HTTPException):
        vp.build_schedule({"fill_policy": "whatever"})


def test_optimiser_respects_the_limit_across_a_large_plan():
    caps = [150, 300, 500, 750, 900, 1100, 1500, 1800]
    vessels = [_vessel(i + 1, caps[(i * 3 + 7) % 8], round(caps[(i * 3 + 7) % 8] * 0.4)) for i in range(8)]
    jobs = [cps.Job(_order(f"O{i}", 900 + 350 * i), 900 + 350 * i, vessels, 600 * (1 + i % 4), max_spread=2.0)
            for i in range(14)]
    vp.current_vessels[:] = vessels
    problem = cps.Problem(jobs=jobs, fixed={}, blocked={}, start_min=0, vessel_count=8)
    greedy = vp._greedy_plan(problem)
    result, _ = rolling.optimise(problem, greedy, time_limit_s=4)
    assert cps.validate(problem, result) == []
    for job in jobs:
        mine = [p for p in result if p.order_no == job.order["order_no"]]
        assert cps.order_spread(job, mine) <= 2.011
    vp._reset_state()


# --- manpower, utilities, material --------------------------------------------------------------
def _two_orders():
    return [_vessel(1, 1000), _vessel(2, 1000)], [_order("A", 1000), _order("B", 1000, shade="RED")]


def _overlap(a, b):
    return a["start_minutes"] < b["start_minutes"] + b["duration_minutes"] and \
        b["start_minutes"] < a["start_minutes"] + a["duration_minutes"]


@pytest.mark.parametrize("optimizer", ["greedy", "hybrid"])
def test_one_operator_means_one_batch_at_a_time(planner, optimizer):
    planner(*_two_orders(), optimizer=optimizer,
            resources=[{"name": "operators", "capacity": 1, "per_batch": 1}])
    batches = vp.current_batches
    assert len(batches) == 2 and not _overlap(*batches)


def test_unavailable_utility_delays_the_start(planner):
    steam = res.validate_config([{"name": "steam", "capacity": 5, "per_batch": 5,
                                  "unavailable": [{"start": "2030-01-07T00:00", "end": "2030-01-07T08:00",
                                                   "amount": 1}]}])
    planner(*_two_orders(), resources=steam)
    first, second = sorted(vp.current_batches, key=lambda b: b["start_minutes"])
    assert first["start_minutes"] >= 480 and second["start_minutes"] >= first["start_minutes"] + 120


def test_vessel_needing_more_than_exists_is_not_used(planner):
    planner(*_two_orders(), resources=[{"name": "operators", "capacity": 1, "per_batch": 1,
                                        "per_vessel": {"V02": 2}}])
    assert {b["vessel"] for b in vp.current_batches} == {"V01"}


def test_dye_stock_caps_quantity_and_arrival_delays_it(planner):
    planner(*_two_orders(), material_limits={"NAVY": {"available_kg": 600},
                                             "RED": {"available_from": "2030-01-08T00:00"}})
    assert sum(b["batch_kg"] for b in _of("A")) == 600
    split = vp.current_orders[0]["split"]
    assert split["unscheduled_kg"] == 400 and "stock for NAVY" in split["issue"]
    assert _of("B")[0]["start_minutes"] >= 1440


@pytest.mark.parametrize("bad", [
    {"resources": [{"name": "operators"}]},
    {"resources": [{"name": "a", "capacity": -1}]},
    {"material_limits": {"NAVY": {"available_kg": -5}}},
    {"default_due_days": 4000},
])
def test_bad_resource_settings_are_rejected(planner, bad):
    planner(*_two_orders())
    with pytest.raises(HTTPException) as err:
        vp.build_schedule(bad)
    assert err.value.status_code == 400


def test_resource_peak_ignores_back_to_back_use():
    assert res.peak([(0, 10, 1), (10, 20, 1)], 0, 20) == 1
    assert res.capped_profile([(0, 10, 3), (5, 15, 3)], 4) == [(0, 5, 3), (5, 10, 4), (10, 15, 3)]


# --- stability, due date, evaluation ------------------------------------------------------------
def test_urgent_order_moves_as_little_as_possible(planner):
    planner([_vessel(i, 1000) for i in range(1, 5)], [_order(f"O{i}", 1000, mins=240) for i in range(24)])
    before = _snapshot()
    vp.add_order(vp.OrderCreate(order_no="URGENT", shade="RED", order_qty=1000, mins_per_batch=240,
                                due_date="07/01/2030", priority=1))
    after = _snapshot()
    assert vp.current_orders[-1]["split"]["late_min"] == 0  # appended at the end it would be late
    assert sum(1 for uid, v in before.items() if after.get(uid) == v) >= 18  # at most one vessel shifts


def test_blank_due_date_defaults_to_a_week_from_today(planner):
    planner(*_two_orders())
    vp.add_order(vp.OrderCreate(order_no="C", shade="NAVY", order_qty=100))
    assert vp.current_orders[-1]["due_date"] == (datetime.now() + timedelta(days=7)).strftime("%d/%m/%Y")


def test_evaluation_compares_both_schedulers_and_changes_nothing(planner):
    planner(*_two_orders())
    before, orders = _snapshot(), [dict(o) for o in vp.current_orders]
    report = vp.evaluate_schedulers()
    assert _snapshot() == before and vp.current_orders == orders
    for name in ("basic", "hybrid"):
        m = report[name]
        assert m["unscheduled_kg"] == 0 and m["overlapping_batches"] == 0 and m["capacity_violations"] == 0
        assert m["on_time_order_pct"] == 100.0 and m["hard_constraint_errors"] == 0
        assert m["batches_outside_preferred_vessels"] is None and m["execution_seconds"] >= 0
    assert report["solver"]["status"]
