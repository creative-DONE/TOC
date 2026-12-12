"""Phase 5: schedule effectiveness, measured the same way for every algorithm.

All numbers are computed from the plan passed in; nothing is assumed or estimated. Times are
in hours, quantities in kg. Metrics that need data the factory has not configured are None.
"""
from typing import Any, Dict, List, Sequence

from app.services import cpsat_planner as cps
from app.services.production_rules import wash_between


def measure(problem: "cps.Problem", placements: List["cps.Placement"],
            previous: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    """`previous` = the unstarted batches of the published plan, to count what would change."""
    base = cps.evaluate(problem, placements)
    locked_ends: Dict[str, int] = {}
    for items in problem.fixed.values():
        for f in items:
            no = f.order["order_no"]
            locked_ends[no] = max(locked_ends.get(no, f.end), f.end)

    slacks, spreads, unfinished = [], [], 0
    for job in problem.jobs:
        no = job.order["order_no"]
        mine = [p for p in placements if p.order_no == no]
        complete = sum(p.kg for p in mine) >= job.remaining - 1e-6
        unfinished += not complete
        if len(mine) + len(job.kept_fills) > 1 and mine:
            spreads.append(cps.order_spread(job, mine))
        if job.due_min is not None and mine:
            finish = max([p.start + p.duration for p in mine] + [locked_ends.get(no, 0)])
            slacks.append((job.due_min - finish, complete))
    late = [-s for s, _ in slacks if s < 0]
    dated = sum(1 for j in problem.jobs if j.due_min is not None)
    on_time = sum(1 for s, complete in slacks if s >= 0 and complete)

    fills = [p.kg / float(p.vessel["max_cap"]) * 100 for p in placements]
    overlaps = washing = 0
    by_vessel: Dict[str, list] = {}
    for p in placements:
        by_vessel.setdefault(p.vessel["code"], []).append(p)
    orders = {j.order["order_no"]: j.order for j in problem.jobs}
    for code, news in by_vessel.items():
        items = [(f.start, f.end, f.order) for f in problem.fixed.get(code, [])]
        items += [(p.start, p.start + p.duration, orders[p.order_no]) for p in news]
        items.sort(key=lambda i: (i[0], i[1]))
        for a, b in zip(items, items[1:]):
            overlaps += b[0] < a[1]
            washing += wash_between(a[2], b[2], news[0].vessel, problem.rules)

    free = sorted(placements, key=lambda p: p.start)
    rescheduled = 0
    for b in sorted(previous, key=lambda b: b["start_minutes"]):
        same = next((p for p in free if p.order_no == b["order"] and p.vessel["code"] == b["vessel"]
                     and p.start == b["start_minutes"]), None)
        if same is None:
            rescheduled += 1
        else:
            free.remove(same)

    return {
        "orders": len(problem.jobs),
        "on_time_order_pct": round(on_time / dated * 100, 1) if dated else None,
        "late_orders": base["late_orders"],
        "total_overdue_hours": round(sum(late) / 60, 2),
        "max_lateness_hours": round(max(late, default=0) / 60, 2),
        "tightest_slack_hours": round(min(s for s, _ in slacks) / 60, 2) if slacks else None,
        "average_slack_hours": round(sum(s for s, _ in slacks) / len(slacks) / 60, 2) if slacks else None,
        "batches": len(placements),
        "batches_below_60pct_fill": sum(1 for f in fills if f < 60),
        "batches_below_technical_min": sum(1 for p in placements
                                           if p.kg < float(p.vessel.get("min_cap", 0) or 0) - 1e-6),
        "average_fill_pct": round(sum(fills) / len(fills), 2) if fills else None,
        "max_fill_difference_pct": round(max(spreads, default=0), 2),
        "average_fill_difference_pct": round(sum(spreads) / len(spreads), 2) if spreads else 0,
        "orders_over_fill_tolerance": sum(1 for s in spreads if s > problem.max_fill_diff_pct + 0.011),
        "unused_capacity_kg": round(sum(float(p.vessel["max_cap"]) - p.kg for p in placements), 2),
        "washing_hours": round(washing / 60, 2),
        "batches_outside_preferred_vessels": None,  # preferred vessels are not configured data
        "vessel_utilization_pct": base["utilization_pct"],
        "plan_length_hours": round(base["makespan_min"] / 60, 2),
        "unscheduled_kg": base["unscheduled_kg"],
        "orders_not_fully_scheduled": unfinished,
        "capacity_violations": sum(1 for p in placements if p.kg > float(p.vessel["max_cap"]) + 1e-6),
        "overlapping_batches": overlaps,
        "started_batches_moved": 0,  # locked batches are inputs, never decisions
        "existing_batches_rescheduled": rescheduled,
        "hard_constraint_errors": len(cps.validate(problem, placements)),
    }
