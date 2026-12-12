"""Phase 2: proportional batch splitting (isolated: temp plan file, no live data)."""
import pytest

from app.routers import vessel_planning as vp
from app.services.proportional_split import (
    allocate_proportional, fill_pcts, fill_spread, plan_split)

FAR = "31/12/2099"


def _vessels(*caps, mins=None):
    mins = mins or [0] * len(caps)
    return [{"id": i + 1, "code": f"V{i + 1}", "min_cap": float(m), "max_cap": float(c), "fill_pct": 0}
            for i, (c, m) in enumerate(zip(caps, mins))]


def _plan(total, vessels, due_min=None, busy=None, **kw):
    return plan_split(total, vessels, busy or {}, 0, 120, 0, due_min, vp._earliest_slot, **kw)


@pytest.fixture
def planner():
    """Plan with only the given vessels and orders; restores the sample plan afterwards."""
    def setup(vessels, orders, batches=()):
        vp._reset_state()
        vp.current_vessels[:] = vessels
        vp.current_orders[:] = [{"id": i + 1, "order_no": o[0], "shade": o[2] if len(o) > 2 else "NAVY",
                                 "order_qty": float(o[1]), "stock_qty": 0.0, "mins_per_batch": 120,
                                 "due_date": FAR, "priority": 2, "wash_mins": 0}
                                for i, o in enumerate(orders)]
        vp.current_batches[:] = list(batches)
        vp.current_breakdowns[:] = []
        vp.current_config["material_stock_kg"] = 1e6
        vp.reschedule()
        return vp.current_batches
    yield setup
    vp._reset_state()


def _of(order):
    return [b for b in vp.current_batches if b["order"] == order]


# --- mandatory scenario ------------------------------------------------------------------
def test_3050kg_on_1500_and_1800_vessels_gives_1386_and_1664():
    kgs = allocate_proportional(3050, [1500, 1800])
    assert kgs == [1386, 1664] and sum(kgs) == 3050
    assert fill_pcts(kgs, [1500, 1800]) == [92.40, 92.44]
    plan = _plan(3050, _vessels(1500, 1800))
    assert [(p.vessel["code"], p.kg, p.fill_pct) for p in sorted(plan.batches, key=lambda p: p.vessel["code"])] \
        == [("V1", 1386, 92.40), ("V2", 1664, 92.44)]
    assert plan.within_tolerance and plan.spread_pct <= 2


def test_mandatory_scenario_through_the_planner(planner):
    planner(_vessels(1500, 1800), [("Order X", 3050)])
    got = sorted((b["vessel"], b["batch_kg"], b["fill_pct_exact"]) for b in _of("Order X"))
    assert got == [("V1", 1386, 92.40), ("V2", 1664, 92.44)]
    o = vp.current_orders[0]
    assert o["split"]["within_tolerance"] and o["split"]["unscheduled_kg"] == 0
    assert vp._schedule_problems(vp.current_batches) == {}


# --- multiple vessels and processing cycles -------------------------------------------------
def test_three_vessels_share_proportionally_when_needed_for_due_date():
    vessels = _vessels(1500, 1800, 2500)
    on_time = _plan(5000, vessels, due_min=10_000)          # plenty of time: fewest batches
    assert [p.kg for p in on_time.batches] == [2500, 2500]
    assert {p.vessel["code"] for p in on_time.batches} == {"V3"}  # two cycles on one vessel
    tight = _plan(5000, vessels, due_min=130)                # only parallel vessels are on time
    assert len(tight.batches) == 3 and tight.late_min == 0
    assert sorted(p.kg for p in tight.batches) == [1293, 1552, 2155]
    assert sum(p.kg for p in tight.batches) == 5000 and tight.spread_pct < 0.1


def test_four_vessels_and_cycles_keep_exact_total():
    plan = _plan(9999, _vessels(700, 1100, 1100, 2500), due_min=125)
    assert abs(sum(p.kg for p in plan.batches) - 9999) < 1e-9
    assert plan.spread_pct <= 2


# --- rounding and conservation -----------------------------------------------------------
@pytest.mark.parametrize("total, caps", [
    (3050, [1500, 1800]), (7, [3, 5]), (1000.55, [700, 650, 1100]), (3299, [1100, 1100, 1100]),
    (0.03, [25, 25]), (8399.99, [2500, 1800, 1500, 1400, 1200]), (3300, [1100, 1100, 1100]),
])
def test_rounding_preserves_exact_quantity(total, caps):
    parts = allocate_proportional(total, caps)
    assert round(sum(parts), 2) == round(total, 2)
    assert all(p <= c for p, c in zip(parts, caps))


# --- capacity limits ---------------------------------------------------------------------
def test_minimum_loading_limits_are_hard(planner):
    vessels = _vessels(1500, 1500, mins=[1000, 1000])
    assert [p.kg for p in _plan(2100, vessels).batches] == [1050, 1050]
    assert _plan(1900, vessels) is None          # 950 + 950 would be below the 1000 kg minimum
    assert _plan(800, vessels) is None           # smaller than any vessel minimum
    planner(vessels, [("Order S", 800)])
    assert _of("Order S") == []
    assert vp.current_orders[0]["split"]["unscheduled_kg"] == 800
    assert "min/max capacity" in vp.current_orders[0]["split"]["issue"]


def test_no_batch_exceeds_maximum(planner):
    planner(_vessels(650, 1100, 2500), [("Order A", 7000), ("Order B", 333)])
    for b in vp.current_batches:
        assert b["batch_kg"] <= b["max_cap"]
    assert round(sum(b["batch_kg"] for b in _of("Order A")), 2) == 7000
    assert vp._schedule_problems(vp.current_batches) == {}


def test_insufficient_capacity_uses_cycles_and_reports_lateness():
    plan = _plan(3500, _vessels(1000), due_min=200)
    assert [p.kg for p in plan.batches] == [875, 875, 875, 875]
    assert len({p.start for p in plan.batches}) == 4    # sequential cycles, no overlap
    assert plan.late_min > 0


# --- tolerance ---------------------------------------------------------------------------
def test_tolerance_is_configurable_and_deviation_reported():
    loose = _plan(7, _vessels(5))                     # 4 + 3 kg: 80% vs 60%
    assert not loose.within_tolerance and loose.notes
    assert _plan(7, _vessels(5), strict_tolerance=True) is None
    strict0 = _plan(3050, _vessels(1500, 1800, 1800), strict_tolerance=True, max_fill_diff_pct=0)
    assert strict0.spread_pct == 0                    # 1525 + 1525 on the two 1800 kg vessels


def test_tolerance_settings_via_build(planner):
    planner(_vessels(1500, 1800), [("Order X", 3050)])
    r = vp.build_schedule({"max_fill_diff_pct": 0.5, "strict_fill_tolerance": True})
    assert "rebuilt" in r["message"] and vp.current_config["max_fill_diff_pct"] == 0.5
    with pytest.raises(Exception):
        vp.build_schedule({"max_fill_diff_pct": "abc"})


# --- splitting only when needed, compatibility --------------------------------------------
def test_no_unnecessary_split():
    plan = _plan(1400, _vessels(1500, 1800))
    assert len(plan.batches) == 1 and plan.batches[0].vessel["code"] == "V1"  # best fill


def test_incompatible_vessels_are_not_used(planner):
    vessels = _vessels(1500, 1800)
    vessels[1]["compatible_shades"] = ["RED"]
    planner(vessels, [("Order N", 1400, "NAVY")])
    assert {b["vessel"] for b in _of("Order N")} == {"V1"}


# --- started production is protected; partially completed orders -------------------------------
@pytest.mark.parametrize("status", ["RUNNING", "PAUSED", "COMPLETED"])
def test_partially_completed_order_keeps_started_batch_and_conserves_total(planner, status):
    started = {"id": 1, "uid": "started-uid", "order": "Order P", "shade": "NAVY", "batch_no": 1,
               "plan": "New", "vessel": "V1", "min_cap": 0.0, "max_cap": 1500.0, "batch_kg": 1386.0,
               "fill_pct": 92, "wash_before": "-", "start_minutes": 0, "duration_minutes": 120,
               "is_fixed": False, "execution_started": True, "execution_status": status}
    planner(_vessels(1500, 1800), [("Order P", 3050)], batches=[dict(started)])
    kept = vp.find_batch_by_uid("started-uid")
    assert (kept["vessel"], kept["batch_kg"], kept["start_minutes"]) == ("V1", 1386.0, 0)
    assert round(sum(b["batch_kg"] for b in _of("Order P")), 2) == 3050
    new = [b for b in _of("Order P") if b["uid"] != "started-uid"]
    assert [b["batch_kg"] for b in new] == [1664] and new[0]["vessel"] == "V2"
    assert vp._schedule_problems(vp.current_batches) == {}
