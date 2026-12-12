"""Phase 4: rolling horizon, adaptive candidates, local rescheduling and disruptions.
Isolated: temporary plan file, no live data."""
import random
import threading
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.routers import vessel_planning as vp
from app.services import cpsat_planner as cps
from app.services import rolling_horizon as rolling

FAR = "31/12/2099"


def _vessels(*caps):
    return [{"id": i + 1, "code": f"V{i + 1:02d}", "min_cap": 0.0, "max_cap": float(c), "fill_pct": 0}
            for i, c in enumerate(caps)]


def _order(no, qty, shade="NAVY", due=FAR, mins=120, wash=0, priority=2):
    return {"id": 0, "order_no": no, "shade": shade, "order_qty": float(qty), "stock_qty": 0.0,
            "mins_per_batch": mins, "due_date": due, "priority": priority, "wash_mins": wash}


@pytest.fixture
def planner():
    def setup(vessels, orders, **config):
        vp._reset_state()
        vp.current_vessels[:] = vessels
        for i, o in enumerate(orders):
            o["id"] = i + 1
        vp.current_orders[:] = orders
        vp.current_batches[:] = []
        vp.current_breakdowns[:] = []
        vp.current_config.update({"material_stock_kg": 1e7, "optimizer": "greedy", **config})
        vp.reschedule()
        return vp.current_batches
    yield setup
    vp._reset_state()


def _snapshot():
    return {b["uid"]: (b["order"], b["vessel"], b["start_minutes"], b["batch_kg"]) for b in vp.current_batches}


def _of(no):
    return sorted((b for b in vp.current_batches if b["order"] == no), key=lambda b: b["start_minutes"])


def _iso(minute):
    return (vp.PLAN_BASE_TIME + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M")


def _big_problem(n_orders=60, n_vessels=20, seed=2):
    """Same generator as the benchmark's 'large' set."""
    caps = [150, 300, 500, 750, 900, 1100, 1500, 1800]
    rng = random.Random(seed)
    vessels = _vessels(*[caps[(i * 3 + 7) % len(caps)] for i in range(n_vessels)])
    for v in vessels:
        v["min_cap"] = round(v["max_cap"] * 0.4)
    total = sum(v["max_cap"] for v in vessels)
    orders = []
    for i in range(n_orders):
        o = _order(f"O{i + 1:02d}", rng.randrange(200, int(total * 0.6), 50),
                   rng.choice(["NAVY", "RED", "WHITE", "BLACK", "TEAL"]), mins=rng.choice([180, 240, 360, 480]),
                   wash=rng.choice([30, 45, 60]), priority=rng.choice([1, 2, 2, 3]))
        o["due_days"], o["id"] = rng.choice([1, 2, 3, 4, 6]), i + 1
        orders.append(o)
    load_days = sum(o["order_qty"] * o["mins_per_batch"] for o in orders) / (total * 0.8) / 1440
    jobs = [cps.Job(o, o["order_qty"], vessels, int(max(0.5, o["due_days"] / 6 * load_days * 1.2) * 1440))
            for o in orders]
    jobs.sort(key=lambda j: (j.due_min, j.order["priority"], j.order["id"]))
    vp.current_vessels[:] = vessels
    return cps.Problem(jobs=jobs, fixed={}, blocked={}, start_min=0, rules={"zero_wash_same_shade": True},
                       vessel_count=n_vessels)


# --- scalability ------------------------------------------------------------------------------
def test_rolling_horizon_improves_60_orders_on_20_vessels():
    problem = _big_problem()
    greedy = vp._greedy_plan(problem)
    result, report = rolling.optimise(problem, greedy, time_limit_s=8)
    assert report["mode"] == "rolling_horizon" and report["windows_accepted"] > 0, report
    assert report["wall_s"] < 12
    assert cps.validate(problem, result) == []
    g, r = cps.evaluate(problem, greedy), cps.evaluate(problem, result)
    assert cps.not_worse_delivery(r, g) and cps.score_key(r) < cps.score_key(g)
    assert r["unscheduled_kg"] == 0
    for job in problem.jobs:  # exact quantity conservation across windows
        kg = sum(p.kg for p in result if p.order_no == job.order["order_no"])
        assert abs(kg - job.remaining) < 1e-6
    vp._reset_state()


@pytest.mark.parametrize("junk", ["overlap", "nothing", "crash"])
def test_bad_window_results_never_reach_the_plan(monkeypatch, junk):
    problem = _big_problem(20, 8, seed=1)
    greedy = vp._greedy_plan(problem)

    def fake(sub, hint, **kw):
        if junk == "crash":
            raise RuntimeError("boom")
        if junk == "nothing":
            return None, {"status": "UNKNOWN"}
        return [cps.Placement(p.order_no, p.vessel, p.kg, sub.start_min, p.duration) for p in hint], {}

    monkeypatch.setattr(cps, "solve", fake)
    result, _ = rolling.optimise(problem, greedy, time_limit_s=1.5)
    assert cps.validate(problem, result) == []
    assert cps.score_key(cps.evaluate(problem, result)) <= cps.score_key(cps.evaluate(problem, greedy))
    vp._reset_state()


def test_candidates_include_incumbent_and_early_available_vessels():
    vessels = _vessels(*[1000] * 6, 950, 940, 930, 920)
    order = _order("A", 900)
    busy = {v["code"]: [cps.Fixed(order, 0, 5000)] for v in vessels if v["code"] not in ("V09", "V10")}
    problem = cps.Problem(jobs=[cps.Job(order, 900, vessels)], fixed=busy, blocked={}, start_min=0)
    chosen = {v["code"] for v in cps._candidates(problem, problem.jobs[0], {"V07"}, 4)}
    assert "V07" in chosen and chosen & {"V09", "V10"} and len(chosen) == 4


# --- never replace a better greedy plan -------------------------------------------------------
def test_inferior_cpsat_plan_does_not_replace_greedy(planner, monkeypatch):
    def worse(problem, hint, **kw):  # valid, but everything one day later
        return [cps.Placement(p.order_no, p.vessel, p.kg, p.start + 1440, p.duration) for p in hint], \
               {"status": "FEASIBLE"}
    monkeypatch.setattr(cps, "solve", worse)
    planner(_vessels(1000), [_order("A", 900)], optimizer="hybrid")
    report = vp.solver_report()
    assert report["used"] == "greedy" and report["cpsat"]["makespan_min"] > report["greedy"]["makespan_min"]
    assert _of("A")[0]["start_minutes"] < vp._now_min() + 120


def test_fewer_late_orders_with_more_late_minutes_is_not_accepted():
    base = {"unscheduled_kg": 0, "weighted_late": 12, "weighted_tardiness_min": 6000}
    assert not cps.not_worse_delivery(dict(base, weighted_late=9, weighted_tardiness_min=16000), base)
    assert cps.not_worse_delivery(dict(base, weighted_late=9, weighted_tardiness_min=3000), base)
    assert cps.not_worse_delivery(dict(base, unscheduled_kg=0, weighted_tardiness_min=6000), base)
    assert cps.not_worse_delivery(dict(base, weighted_tardiness_min=9000), dict(base, unscheduled_kg=500))


# --- local rescheduling -----------------------------------------------------------------------
def _three_orders():
    return _vessels(1000, 1000, 1000), [_order("A", 900), _order("B", 900), _order("C", 900)]


def test_breakdown_moves_only_the_affected_vessel(planner):
    planner(*_three_orders(), optimizer="hybrid")
    before = _snapshot()
    victim = vp.current_batches[0]["vessel"]
    now = vp._now_min()
    vp.add_downtime(vp.DowntimeCreate(vessel=victim, start_time=_iso(now - 10), end_time=_iso(now + 3000),
                                      reason="breakdown"))
    for uid, (order, vessel, start, kg) in before.items():
        if vessel != victim:
            assert _snapshot()[uid] == (order, vessel, start, kg)  # untouched
    assert vp.solver_report()["scope"] in ("local", "full")
    assert round(sum(b["batch_kg"] for b in vp.current_batches), 1) == 2700
    for b in vp.current_batches:
        assert b["vessel"] != victim or b["start_minutes"] >= now + 3000


def test_unrelated_change_leaves_plan_alone_and_skips_the_solver(planner):
    planner(_vessels(1000, 1000, 1000, 100), [_order("A", 900), _order("B", 900)], optimizer="hybrid")
    before = _snapshot()
    vp.add_downtime(vp.DowntimeCreate(vessel="V04", start_time="2099-01-01T00:00",
                                      end_time="2099-01-02T00:00", reason="maintenance"))
    assert _snapshot() == before
    assert vp.solver_report()["scope"] == "local" and "solver" not in vp.solver_report()


def test_urgent_order_is_inserted_without_losing_quantities(planner):
    planner(_vessels(1000, 1000), [_order("A", 1800), _order("B", 1800)])
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    vp.add_order(vp.OrderCreate(order_no="URGENT", shade="RED", order_qty=900, due_date=tomorrow,
                                mins_per_batch=60, priority=1))
    assert round(sum(b["batch_kg"] for b in _of("URGENT")), 1) == 900
    assert vp.current_orders[-1]["split"]["late_min"] == 0
    assert round(sum(b["batch_kg"] for b in vp.current_batches), 1) == 4500
    assert vp._schedule_problems(vp.current_batches) == {}


def test_quantity_change_replans_only_that_order(planner):
    planner(*_three_orders())
    before = _snapshot()
    order = vp.current_orders[1]
    vp.update_order(order["id"], vp.OrderUpdate(order_qty=1500))
    assert round(sum(b["batch_kg"] for b in _of("B")), 1) == 1500
    for uid, row in before.items():
        if row[0] != "B":
            assert _snapshot()[uid][:2] == row[:2]


def test_cancelled_order_closes_the_gap(planner):
    planner(_vessels(1000), [_order("A", 900), _order("B", 900), _order("C", 900)])
    first, kept = _of("A")[0]["start_minutes"], _of("B")[0]["uid"]
    vp.delete_order(vp.current_orders[0]["id"])
    assert _of("A") == [] and _of("B")[0]["start_minutes"] == first
    assert _of("B")[0]["uid"] == kept  # same batch, just earlier


def test_build_rebuilds_everything(planner):
    planner(*_three_orders())
    vp.build_schedule({})
    assert vp.solver_report()["scope"] == "full"


# --- disruptions ------------------------------------------------------------------------------
def test_paused_batch_without_restart_time_blocks_its_vessel(planner):
    planner(_vessels(1000, 1000), [_order("A", 900), _order("B", 900), _order("C", 900)])
    held = _of("A")[0]
    vp.set_execution_status(held["uid"], "PAUSED")
    vp.reschedule_now()
    assert vp.solver_report()["disruptions"]["vessels_paused_without_restart_time"] == [held["vessel"]]
    assert [b["uid"] for b in vp.current_batches if b["vessel"] == held["vessel"]] == [held["uid"]]
    assert vp.find_batch_by_uid(held["uid"])["start_minutes"] == held["start_minutes"]
    assert round(sum(b["batch_kg"] for b in vp.current_batches), 1) == 2700


def test_paused_batch_with_known_restart_reserves_remaining_time(planner, monkeypatch):
    planner(_vessels(1000), [_order("A", 900), _order("B", 900)])
    held = _of("A")[0]
    vp.set_execution_status(held["uid"], "PAUSED")
    monkeypatch.setattr(vp, "_execution_progress_provider", lambda: {held["uid"]: {"remaining_min": 90}})
    now = vp._now_min()
    vp.add_downtime(vp.DowntimeCreate(vessel="V01", start_time=_iso(now - 30), end_time=_iso(now + 600),
                                      reason="power failure"))
    assert _of("B")[0]["start_minutes"] >= now + 600 + 90
    kept = vp.find_batch_by_uid(held["uid"])
    assert (kept["start_minutes"], kept["duration_minutes"]) == (held["start_minutes"], held["duration_minutes"])
    assert kept["expected_end_iso"] == _iso(now + 690)


@pytest.mark.parametrize("remaining, wait", [(300, 300), (0, 45)])
def test_running_batch_overrun_delays_the_next_batch(planner, monkeypatch, remaining, wait):
    planner(_vessels(1000), [_order("A", 900), _order("B", 900)], overrun_allowance_min=45)
    held = _of("A")[0]
    vp.set_execution_status(held["uid"], "RUNNING")
    monkeypatch.setattr(vp, "_execution_progress_provider",
                        lambda: {held["uid"]: {"remaining_min": remaining}})
    now = vp._now_min()
    vp.reschedule_now()
    assert _of("B")[0]["start_minutes"] >= max(now + wait, held["start_minutes"] + held["duration_minutes"])


def test_events_reschedule_only_when_configured(planner, monkeypatch):
    planner(_vessels(1000), [_order("A", 900), _order("B", 900)])
    held = _of("A")[0]
    vp.set_execution_status(held["uid"], "RUNNING")
    monkeypatch.setattr(vp, "_execution_progress_provider", lambda: {held["uid"]: {"remaining_min": 900}})
    before = _snapshot()
    vp.on_production_event()
    assert _snapshot() == before
    vp.current_config["reschedule_on_production_events"] = True
    now = vp._now_min()
    vp.on_production_event()
    assert _of("B")[0]["start_minutes"] >= now + 900


def test_reprocessing_needs_a_completed_batch_and_a_supervisor(planner):
    planner(_vessels(1000), [_order("A", 900)])
    held = _of("A")[0]
    request = vp.ReprocessRequest(authorized_by="Supervisor", reason="shade off")
    with pytest.raises(HTTPException):
        vp.reprocess_batch(held["uid"], request)
    vp.set_execution_status(held["uid"], "COMPLETED")
    with pytest.raises(HTTPException):
        vp.reprocess_batch(held["uid"], vp.ReprocessRequest(authorized_by=" ", reason="x"))
    vp.reprocess_batch(held["uid"], request)
    history, redo = _of("A")
    assert history["uid"] == held["uid"] and history["batch_kg"] == 900 and history["reprocess"]["reason"]
    assert redo["batch_kg"] == 900 and redo["start_minutes"] >= vp._now_min() - 1
    with pytest.raises(HTTPException):
        vp.reprocess_batch(held["uid"], request)


def test_production_updates_wait_while_the_solver_runs(planner, monkeypatch):
    planner(_vessels(1000), [_order("A", 900)])
    got_lock = []

    def try_lock():
        got_lock.append(vp.plan_lock.acquire(timeout=0.2))
        if got_lock[-1]:  # never leave it held by a finished thread: that hangs every later test
            vp.plan_lock.release()

    def slow_solver(problem, hint, **kw):
        t = threading.Thread(target=try_lock)
        t.start()
        t.join()
        return None, {"status": "UNKNOWN"}

    with monkeypatch.context() as m:  # undone before the fixture replans on teardown
        m.setattr(cps, "solve", slow_solver)
        vp.build_schedule({"optimizer": "hybrid"})
    assert got_lock == [False]


@pytest.mark.parametrize("bad", [{"stable_window_hours": -1}, {"rolling_window_batches": 2},
                                 {"overrun_allowance_min": "soon"}])
def test_phase4_settings_are_validated(planner, bad):
    planner(_vessels(1000), [_order("A", 900)])
    with pytest.raises(HTTPException) as e:
        vp.build_schedule(bad)
    assert e.value.status_code == 400
