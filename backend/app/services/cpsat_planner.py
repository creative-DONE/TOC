"""Phase 3: CP-SAT optimisation of the unstarted part of the vessel plan.

Pure functions (no global state, no I/O). Only unstarted, unlocked quantity is optimised;
started / fixed / hand-placed batches are constants. The greedy EDD plan (Phase 2) is the
solver hint and the fallback, and both are checked by the same validate() and compared by
the same evaluate() / score_key().

Objective, solved in two stages:
  1. unscheduled quantity >> late orders (priority weighted) and weighted tardiness
  2. with stage 1 not allowed to get worse: batch count > fill difference above tolerance >
     moves to other vessels > washing minutes > unused capacity and completion time
Stage 2 is a weighted sum, so its lower priorities are approximately (not strictly) ordered.
The solver chooses vessels, batch count and sequence; quantities are then set exactly in
proportion to the chosen capacities (Phase 2 rounding) whenever the limits allow.
"""
import math
import time
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

from ortools.sat.python import cp_model

from app.services import resources as res
from app.services.production_rules import batch_duration, wash_between
from app.services.proportional_split import quantum_for, fill_spread, allocate_proportional


@dataclass
class Job:
    """An order's unstarted quantity."""
    order: Dict[str, Any]             # order_no, shade, wash_mins, mins_per_batch, priority
    remaining: float
    vessels: List[Dict[str, Any]]     # eligible (compatible, duration fits working hours)
    due_min: Optional[int] = None     # minutes from plan base; None = no due date
    prev_vessels: frozenset = frozenset()
    done_end: Optional[int] = None    # end of its locked batches, when not listed in `fixed`
    kept_fills: tuple = ()            # fill % of this order's batches that stay put
    ready_min: Optional[int] = None   # material / dye not available before this
    max_spread: Optional[float] = None  # hard limit on the fill difference (percentage points)

    @property
    def weight(self) -> int:
        return {1: 3, 2: 2}.get(int(self.order.get("priority", 2) or 2), 1)


@dataclass
class Placement:
    order_no: str
    vessel: Dict[str, Any]
    kg: float
    start: int
    duration: int


@dataclass
class Fixed:
    """A batch that must not move (started, fixed or hand placed)."""
    order: Dict[str, Any]
    start: int
    end: int


@dataclass
class Problem:
    jobs: List[Job]
    fixed: Dict[str, List[Fixed]]                 # vessel code -> immovable batches
    blocked: Dict[str, List[Tuple[int, int]]]     # vessel code -> downtime / off-shift
    start_min: int                                # nothing new starts before this
    rules: Dict[str, Any] = field(default_factory=dict)
    max_fill_diff_pct: float = 2.0
    strict_tolerance: bool = False
    vessel_count: int = 0
    end_max: Optional[int] = None     # new batches must end by then (rolling-horizon window)
    near: frozenset = frozenset()     # (order_no, vessel, start) planned in the near future
    max_tardiness: Optional[int] = None  # weighted late minutes the result may not exceed
    resources: tuple = ()             # shared operators / utilities, see services/resources.py


# ------------------------------------------------------------------------------ filling
def spread_of(fills) -> float:
    return max(fills) - min(fills) if len(fills) > 1 else 0.0


def order_spread(job: Job, placements: List[Placement]) -> float:
    """Fill difference between the batches of one order, including those that stay put."""
    new = [p.kg / float(p.vessel["max_cap"]) * 100 for p in placements]
    return spread_of(new + list(job.kept_fills)) if new else 0.0


def fill_limit(job: Job) -> Optional[float]:
    """The hard limit for new batches. History that already differs more cannot be changed,
    so it widens the limit to its own difference (never further)."""
    return None if job.max_spread is None else max(job.max_spread, spread_of(job.kept_fills))


# ------------------------------------------------------------------ evaluation / validation
def validate(problem: Problem, placements: List[Placement]) -> List[str]:
    """Hard-constraint violations of the new batches (empty list = publishable)."""
    errors: List[str] = []
    jobs = {j.order["order_no"]: j for j in problem.jobs}
    totals: Dict[str, float] = {}
    by_vessel: Dict[str, List[Placement]] = {}
    for p in placements:
        job = jobs.get(p.order_no)
        if job is None:
            errors.append(f"batch for unknown order {p.order_no}")
            continue
        code = p.vessel["code"]
        lo, hi = float(p.vessel.get("min_cap", 0) or 0), float(p.vessel["max_cap"])
        if p.kg <= 0 or p.kg < lo - 1e-6 or p.kg > hi + 1e-6:
            errors.append(f"{p.order_no}: {p.kg} kg outside {code} capacity {lo:g}-{hi:g}")
        if code not in {v["code"] for v in job.vessels}:
            errors.append(f"{p.order_no}: vessel {code} is not allowed")
        if p.duration != batch_duration(job.order, p.vessel):
            errors.append(f"{p.order_no}: wrong duration on {code}")
        if p.start < problem.start_min:
            errors.append(f"{p.order_no}: starts before the planning start / in the past")
        for s, e in problem.blocked.get(code, []):
            if p.start < e and s < p.start + p.duration:
                errors.append(f"{p.order_no}: overlaps downtime or non-working time on {code}")
                break
        totals[p.order_no] = totals.get(p.order_no, 0.0) + p.kg
        by_vessel.setdefault(code, []).append(p)
    for no, job in jobs.items():
        if totals.get(no, 0.0) > job.remaining + 1e-6:
            errors.append(f"{no}: {totals[no]:g} kg planned but only {job.remaining:g} kg is left")
        limit = fill_limit(job)
        mine = [p for p in placements if p.order_no == no]
        if job.ready_min is not None and any(p.start < job.ready_min for p in mine):
            errors.append(f"{no}: starts before its material is available")
        if limit is not None and order_spread(job, mine) > limit + 0.011:
            errors.append(f"{no}: fill difference {order_spread(job, mine):.2f} pp exceeds {limit:.2f} pp")
    if problem.resources:
        errors += res.violations(problem.resources, [(p.start, p.start + p.duration, p.vessel["code"])
                                                     for p in placements])
    for code, news in by_vessel.items():
        vessel = news[0].vessel
        items = [(f.start, f.end, f.order, False) for f in problem.fixed.get(code, [])]
        items += [(p.start, p.start + p.duration, jobs[p.order_no].order, True) for p in news]
        items.sort(key=lambda i: (i[0], i[1]))
        for i, (s, e, order, new) in enumerate(items):
            for j in range(i + 1, len(items)):
                s2, _, order2, new2 = items[j]
                if (new or new2) and s2 < e:
                    errors.append(f"overlap on {code}: {order['order_no']} and {order2['order_no']}")
            if i + 1 < len(items):
                s2, _, order2, new2 = items[i + 1]
                gap = wash_between(order, order2, vessel, problem.rules)
                if (new or new2) and e <= s2 < e + gap:
                    errors.append(f"washing time missing on {code}: {order['order_no']} -> {order2['order_no']}")
    return errors


def evaluate(problem: Problem, placements: List[Placement]) -> Dict[str, Any]:
    """Measured metrics, computed identically for every algorithm."""
    unscheduled = late = weighted_late = tardiness = max_late = changed = 0
    spreads = []
    for job in problem.jobs:
        no = job.order["order_no"]
        mine = [p for p in placements if p.order_no == no]
        unscheduled += max(0.0, job.remaining - sum(p.kg for p in mine))
        spreads.append(order_spread(job, mine))
        if job.prev_vessels:
            changed += sum(1 for p in mine if p.vessel["code"] not in job.prev_vessels)
        ends = [p.start + p.duration for p in mine]
        ends += [f.end for fl in problem.fixed.values() for f in fl if f.order["order_no"] == no]
        ends += [job.done_end] if job.done_end is not None else []
        if mine and job.due_min is not None:
            lateness = max(0, max(ends) - job.due_min)
            if lateness:
                late += 1
                weighted_late += job.weight
                tardiness += lateness * job.weight
                max_late = max(max_late, lateness)

    wash = busy = 0
    codes = {p.vessel["code"]: p.vessel for p in placements}
    for code, vessel in codes.items():
        jobs = {j.order["order_no"]: j for j in problem.jobs}
        items = [(f.start, f.end, f.order, False) for f in problem.fixed.get(code, [])]
        items += [(p.start, p.start + p.duration, jobs[p.order_no].order, True)
                  for p in placements if p.vessel["code"] == code]
        items.sort(key=lambda i: (i[0], i[1]))
        for a, b in zip(items, items[1:]):
            if a[3] or b[3]:
                wash += wash_between(a[2], b[2], vessel, problem.rules)
        busy += sum(e - s for s, e, _, new in items if new)
    makespan = max((p.start + p.duration for p in placements), default=problem.start_min) - problem.start_min
    fills = [p.kg / float(p.vessel["max_cap"]) * 100 for p in placements]
    capacity_minutes = makespan * max(1, problem.vessel_count or len(codes))
    return {
        "unscheduled_kg": round(unscheduled, 2), "late_orders": late, "weighted_late": weighted_late,
        "weighted_tardiness_min": tardiness, "max_lateness_min": max_late, "batches": len(placements),
        "fill_spread_sum_pct": round(sum(spreads), 2),
        "max_fill_spread_pct": round(max(spreads, default=0), 2),
        "fill_excess_pct": round(sum(max(0.0, s - problem.max_fill_diff_pct) for s in spreads), 2),
        "avg_fill_pct": round(sum(fills) / len(fills), 2) if fills else 0.0,
        "near_changes": near_changes(problem, placements),
        "moved_vessels": changed, "wash_min": wash, "makespan_min": makespan,
        "utilization_pct": round(busy / capacity_minutes * 100, 2) if capacity_minutes else 0.0,
    }


def near_changes(problem: Problem, placements: List[Placement]) -> int:
    """Near-future batches no longer on the same vessel at the same (or an earlier) time."""
    free = sorted(placements, key=lambda p: p.start)
    changes = 0
    for no, code, start in sorted(problem.near, key=lambda n: n[2]):
        match = next((p for p in free if p.order_no == no and p.vessel["code"] == code and p.start <= start), None)
        if match is None:
            changes += 1
        else:
            free.remove(match)
    return changes


def not_worse_delivery(m: Dict[str, Any], base: Dict[str, Any]) -> bool:
    """Never trade delivery away: unless more gets scheduled, a plan may not have more late
    orders (priority weighted) or more weighted late minutes than the plan it replaces."""
    if m["unscheduled_kg"] < base["unscheduled_kg"] - 1e-6:
        return True
    return (m["unscheduled_kg"] <= base["unscheduled_kg"] + 1e-6 and m["weighted_late"] <= base["weighted_late"]
            and m["weighted_tardiness_min"] <= base["weighted_tardiness_min"])


def score_key(m: Dict[str, Any]) -> tuple:
    """Lexicographic comparison in the optimisation priority order (smaller is better)."""
    return (m["unscheduled_kg"], m["weighted_late"], m["weighted_tardiness_min"], m["fill_excess_pct"],
            m["batches"], m["near_changes"], m["moved_vessels"], m["wash_min"], -m["avg_fill_pct"],
            m["makespan_min"], m["fill_spread_sum_pct"])


# ------------------------------------------------------------------------------- compaction
def rebalance(problem: Problem, placements: List[Placement]) -> List[Placement]:
    """Share each order's new quantity exactly in proportion to the chosen capacities, across
    the whole order. Returns copies; durations don't depend on quantity, so times stay valid."""
    out = [replace(p) for p in placements]
    for job in problem.jobs:
        mine = sorted((p for p in out if p.order_no == job.order["order_no"]),
                      key=lambda p: (p.start, p.vessel["code"]))
        if len(mine) < 2:
            continue
        total = round(sum(p.kg for p in mine), 2)
        kgs = allocate_proportional(total, [float(p.vessel["max_cap"]) for p in mine])
        shared = [replace(p, kg=kg) for p, kg in zip(mine, kgs)]
        if all(float(p.vessel.get("min_cap", 0) or 0) - 1e-9 <= p.kg <= float(p.vessel["max_cap"]) + 1e-9
               and p.kg > 0 for p in shared) and order_spread(job, shared) <= order_spread(job, mine) + 1e-9:
            for p, kg in zip(mine, kgs):
                p.kg = kg
    return out


def earliest_fit(problem: Problem, items: list, vessel: Dict[str, Any], order: Dict[str, Any],
                 t: int, duration: int, taken: Optional[list] = None) -> int:
    """First start >= t on the vessel clear of downtime and of `items` (start, end, order),
    with washing before and after, and with the shared resources free (`taken` = new batches
    on any vessel as (start, end, vessel code))."""
    moved = True
    while moved:
        moved = False
        for s, e in problem.blocked.get(vessel["code"], []):
            if t < e and s < t + duration:
                t, moved = e, True
        for s, e, other in items:
            after = e + wash_between(other, order, vessel, problem.rules)
            if t + duration + wash_between(order, other, vessel, problem.rules) > s and t < after:
                t, moved = after, True
        if problem.resources:
            free = res.next_start(problem.resources, taken or [], vessel["code"], t, duration)
            if free != t:
                t, moved = free, True
    return t


def level(problem: Problem, placements: List[Placement]) -> List[Placement]:
    """Push batches later where shared resources (or the vessel) are not free; keeps order."""
    jobs = {j.order["order_no"]: j for j in problem.jobs}
    occupied: Dict[str, list] = {c: [(f.start, f.end, f.order) for f in items] for c, items in problem.fixed.items()}
    taken: list = []
    out = []
    for p in sorted(placements, key=lambda x: (x.start, x.vessel["code"])):
        code, order = p.vessel["code"], jobs[p.order_no].order
        t = earliest_fit(problem, occupied.setdefault(code, []), p.vessel, order, p.start, p.duration, taken)
        occupied[code].append((t, t + p.duration, order))
        taken.append((t, t + p.duration, code))
        out.append(replace(p, start=t))
    return out


def compact(problem: Problem, placements: List[Placement]) -> List[Placement]:
    """Left-shift every new batch to its earliest valid start, keeping the vessel sequence."""
    jobs = {j.order["order_no"]: j for j in problem.jobs}
    placed: Dict[str, List[Tuple[int, int, Dict[str, Any]]]] = {}
    out = []
    for p in sorted(placements, key=lambda x: (x.start, x.vessel["code"])):
        code, order = p.vessel["code"], jobs[p.order_no].order
        items = placed.setdefault(code, [(f.start, f.end, f.order) for f in problem.fixed.get(code, [])])
        # not before the new batches already placed on this vessel
        t = max([problem.start_min, jobs[p.order_no].ready_min or 0] + [q.start + q.duration + wash_between(
            jobs[q.order_no].order, order, p.vessel, problem.rules) for q in out if q.vessel["code"] == code])
        moved = True
        while moved and t < p.start:
            moved = False
            for s, e in problem.blocked.get(code, []):
                if t < e and s < t + p.duration:
                    t, moved = e, True
            for s, e, other in items:
                before = t + p.duration + wash_between(order, other, p.vessel, problem.rules)
                after = e + wash_between(other, order, p.vessel, problem.rules)
                if before > s and t < after:
                    t, moved = after, True
            if problem.resources:
                free = res.next_start(problem.resources, [(q.start, q.start + q.duration, q.vessel["code"])
                                                          for q in out], code, t, p.duration)
                if free != t:
                    t, moved = free, True
        start = min(t, p.start)
        items.append((start, start + p.duration, order))
        out.append(Placement(p.order_no, p.vessel, p.kg, start, p.duration))
    return out


# ----------------------------------------------------------------------------------- CP-SAT
def _free_from(problem: Problem, code: str, duration: int) -> int:
    """First minute a batch of this length fits on the vessel around its immovable work."""
    t = problem.start_min
    for s, e in sorted([(f.start, f.end) for f in problem.fixed.get(code, [])] + problem.blocked.get(code, [])):
        if t + duration <= s:
            break
        t = max(t, e)
    return t


def _candidates(problem: Problem, job: Job, hinted: set, limit: int) -> List[Dict[str, Any]]:
    """Vessels worth modelling for this order: those the incumbent uses, then alternately the
    best capacity fit and the earliest available. `limit` shrinks as the model grows."""
    q = quantum_for(job.remaining)
    usable = [v for v in job.vessels
              if float(v["max_cap"]) >= q and float(v.get("min_cap", 0) or 0) <= job.remaining + 1e-9]
    if not usable or len(usable) <= limit:
        return usable
    biggest = max(float(v["max_cap"]) for v in usable)
    share = job.remaining / max(1, math.ceil(job.remaining / biggest))  # typical batch size
    by_fit = sorted(usable, key=lambda v: (abs(float(v["max_cap"]) - share), -float(v["max_cap"]), v["code"]))
    by_time = sorted(usable, key=lambda v: (_free_from(problem, v["code"], batch_duration(job.order, v)),
                                            -float(v["max_cap"]), v["code"]))
    chosen = [v for v in usable if v["code"] in hinted]
    codes = {v["code"] for v in chosen}
    for pair in zip(by_fit, by_time):
        for v in pair:
            if len(chosen) < limit and v["code"] not in codes:
                chosen.append(v)
                codes.add(v["code"])
    return chosen


def select_model(problem: Problem, hint: List[Placement], extra_slots: int = 2,
                 max_candidates: int = 8, max_arcs: int = 40000) -> tuple:
    """Pick candidate vessels and batch slots, shrinking them until the model is small enough.
    Returns (plan_jobs, candidates_per_order, extra_slots, sequencing_arcs)."""
    hint_by_order: Dict[str, List[Placement]] = {}
    for p in hint:
        hint_by_order.setdefault(p.order_no, []).append(p)
    limit = max_candidates
    while True:
        plan_jobs = []
        per_vessel: Dict[str, int] = {}
        for job in problem.jobs:
            mine = hint_by_order.get(job.order["order_no"], [])
            cands = _candidates(problem, job, {p.vessel["code"] for p in mine}, limit)
            if not cands:
                continue
            biggest = max(float(v["max_cap"]) for v in cands)
            slots = max(math.ceil(job.remaining / biggest - 1e-9) + extra_slots, len(mine), 1)
            plan_jobs.append((job, cands, slots))
            for v in cands:
                per_vessel[v["code"]] = per_vessel.get(v["code"], 0) + slots
        arcs = sum(n * n + (2 * n + 1) * len(problem.fixed.get(c, [])) for c, n in per_vessel.items())
        if arcs <= max_arcs or (limit <= 2 and extra_slots <= 0):
            return plan_jobs, limit, extra_slots, arcs
        if limit > 2:
            limit = max(2, limit - 2)
        else:
            extra_slots -= 1


def solve(problem: Problem, hint: List[Placement], time_limit_s: float = 5.0, workers: int = 8,
          extra_slots: int = 2, max_candidates: int = 8,
          max_arcs: int = 40000) -> Tuple[Optional[List[Placement]], Dict[str, Any]]:
    """Optimise with CP-SAT. Returns (placements or None, report). None = use the fallback."""
    started = time.perf_counter()
    report: Dict[str, Any] = {"status": "NOT_RUN", "time_limit_s": time_limit_s}

    def done(status: str, result=None):
        report["status"] = status
        report["wall_s"] = round(time.perf_counter() - started, 3)
        return result, report

    if not problem.jobs:
        return done("NOTHING_TO_SCHEDULE", [])
    hint_by_order: Dict[str, List[Placement]] = {}
    for p in sorted(hint, key=lambda x: x.start):
        hint_by_order.setdefault(p.order_no, []).append(p)

    plan_jobs, limit, extra_slots, arcs = select_model(problem, hint, extra_slots, max_candidates, max_arcs)
    report.update({"arcs": arcs, "candidate_vessels_per_order": limit, "extra_slots": extra_slots})
    if arcs > max_arcs:
        return done("MODEL_TOO_LARGE")

    model = cp_model.CpModel()
    max_wash = max([int(j.order.get("wash_mins", 0) or 0) for j in problem.jobs]
                   + [int(v.get("clean_mins") or 0) for j in problem.jobs for v in j.vessels] + [0])
    work = sum(slots * (max(batch_duration(job.order, v) for v in cands) + max_wash)
               for job, cands, slots in plan_jobs)
    real_ends = [p.start + p.duration for p in hint] + [f.end for fl in problem.fixed.values() for f in fl]
    horizon = max([problem.start_min] + real_ends) + work + 2 * 1440
    if problem.end_max is not None:
        horizon = max(problem.end_max, problem.start_min)

    nodes: Dict[str, list] = {}        # vessel -> [(present literal, start, duration, order, slot)]
    hint_slot = {(ji, s): p for ji, (job, _, _) in enumerate(plan_jobs)
                 for s, p in enumerate(hint_by_order.get(job.order["order_no"], []))}
    sequence_vars = []                 # circuit literals: hinted too, so the hint is complete
    intervals: Dict[str, list] = {}
    vessel_of: Dict[str, Dict[str, Any]] = {}
    slot_vars = []                     # (job, slot, used, start, {code: (x, qv, vessel, dur)})
    primary, secondary = [], []
    shared: List[list] = [[] for _ in problem.resources]  # per resource: (interval, demand)
    late_minutes = []                  # weighted tardiness terms
    for ji, (job, cands, slots) in enumerate(plan_jobs):
        no = job.order["order_no"]
        q = quantum_for(job.remaining)
        units = int(round(job.remaining / q))
        used_list, qty_list, end_list = [], [], []
        hi = model.NewIntVar(0, 10000, f"hi{ji}")
        lo = model.NewIntVar(0, 10000, f"lo{ji}")
        model.Add(lo <= hi)
        for s in range(slots):
            used = model.NewBoolVar(f"u{ji}_{s}")
            start = model.NewIntVar(problem.start_min, horizon, f"s{ji}_{s}")
            end = model.NewIntVar(problem.start_min, horizon + 1440 * 30, f"e{ji}_{s}")
            fill = model.NewIntVar(0, 10000, f"f{ji}_{s}")
            xs = {}
            for v in cands:
                code = v["code"]
                vessel_of[code] = v
                maxu = int(math.floor(float(v["max_cap"]) / q + 1e-9))
                minu = max(1, int(math.ceil(float(v.get("min_cap", 0) or 0) / q - 1e-9)))
                if maxu < minu:
                    continue
                dur = batch_duration(job.order, v)
                x = model.NewBoolVar(f"x{ji}_{s}_{code}")
                qv = model.NewIntVar(0, min(maxu, units), f"q{ji}_{s}_{code}")
                model.Add(qv >= minu).OnlyEnforceIf(x)
                model.Add(qv == 0).OnlyEnforceIf(x.Not())
                model.Add(end == start + dur).OnlyEnforceIf(x)
                if problem.end_max is not None:
                    model.Add(start + dur <= problem.end_max).OnlyEnforceIf(x)
                model.Add(fill * maxu <= 10000 * qv).OnlyEnforceIf(x)          # fill = floor of
                model.Add(10000 * qv <= fill * maxu + maxu - 1).OnlyEnforceIf(x)  # kg / capacity
                intervals.setdefault(code, []).append(
                    model.NewOptionalIntervalVar(start, dur, start + dur, x, f"i{ji}_{s}_{code}"))
                for ri, r in enumerate(problem.resources):
                    if res.demand(r, code):
                        shared[ri].append((intervals[code][-1], res.demand(r, code)))
                if job.ready_min is not None:
                    model.Add(start >= job.ready_min).OnlyEnforceIf(x)
                nodes.setdefault(code, []).append((x, start, dur, job.order, (ji, s)))
                xs[code] = (x, qv, v, dur)
                if job.prev_vessels and code not in job.prev_vessels:
                    secondary.append(100_000 * x)
                secondary.append((10 * maxu) * x - 10 * qv)  # unused capacity
            model.Add(sum(x for x, _, _, _ in xs.values()) == used)
            model.Add(end == problem.start_min).OnlyEnforceIf(used.Not())
            model.Add(start == problem.start_min).OnlyEnforceIf(used.Not())
            model.Add(hi >= fill).OnlyEnforceIf(used)
            model.Add(lo <= fill).OnlyEnforceIf(used)
            if used_list:
                model.AddImplication(used, used_list[-1])  # symmetry: fill slots in order
            used_list.append(used)
            qty_list += [qv for _, qv, _, _ in xs.values()]
            end_list.append(end)
            slot_vars.append((job, s, used, start, xs))
        for kept in job.kept_fills:  # stay close to the batches this order keeps
            model.Add(hi >= int(kept * 100))
            model.Add(lo <= int(kept * 100))
        unsched = model.NewIntVar(0, units, f"un{ji}")
        model.Add(sum(qty_list) + unsched == units)
        primary.append(1_000_000_000 * unsched)
        limit_pct = fill_limit(job)
        if limit_pct is not None:  # +1: both sides are rounded down to 0.01 %
            model.Add(hi - lo <= int(round(limit_pct * 100)) + 1)
        excess = model.NewIntVar(0, 10000, f"x{ji}")
        model.Add(excess >= hi - lo - int(round(problem.max_fill_diff_pct * 100)))
        secondary.append(1_000_000_000 * excess)  # one point over tolerance outweighs a batch
        secondary += [10_000_000_000 * u for u in used_list]

        own_fixed = [f.end for fl in problem.fixed.values() for f in fl if f.order["order_no"] == no]
        own_fixed += [job.done_end] if job.done_end is not None else []
        completion = model.NewIntVar(problem.start_min, horizon + 1440 * 30, f"c{ji}")
        for e in end_list + own_fixed:
            model.Add(completion >= e)
        secondary.append(completion - problem.start_min)
        if job.due_min is not None:
            tard = model.NewIntVar(0, horizon + 1440 * 30 + abs(job.due_min), f"t{ji}")
            late = model.NewBoolVar(f"l{ji}")
            model.Add(tard >= completion - job.due_min)
            model.Add(tard == 0).OnlyEnforceIf(late.Not())
            primary.append(1_000_000 * job.weight * late)
            primary.append(job.weight * tard)
            late_minutes.append(job.weight * tard)

    limit_tard = problem.max_tardiness
    if limit_tard is None and hint and not validate(problem, hint):
        base = evaluate(problem, hint)
        if base["unscheduled_kg"] <= 1e-6:
            limit_tard = base["weighted_tardiness_min"]
    if limit_tard is not None and late_minutes:
        model.Add(sum(late_minutes) <= int(limit_tard))

    for ri, r in enumerate(problem.resources):
        capacity = int(r["capacity"])
        for k, (s, e, amount) in enumerate(res.capped_profile(r.get("reserved", ()), capacity)):
            if e > problem.start_min and s < horizon:
                shared[ri].append((model.NewIntervalVar(s, e - s, e, f"r{ri}_{k}"), amount))
        if shared[ri]:
            model.AddCumulative([i for i, _ in shared[ri]], [d for _, d in shared[ri]], capacity)

    # per vessel: no overlap, and a circuit so washing depends on the actual predecessor
    for code, cands in nodes.items():
        vessel = vessel_of[code]
        fixed = sorted(problem.fixed.get(code, []), key=lambda f: (f.start, f.end))
        spans = sorted([(f.start, f.end) for f in fixed]
                       + [(s, e) for s, e in problem.blocked.get(code, []) if s < horizon and e > 0])
        merged: List[List[int]] = []
        for s, e in spans:  # union, so overlapping history never makes the model infeasible
            if merged and s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        for k, (s, e) in enumerate(merged):
            if e > s:
                intervals[code].append(model.NewIntervalVar(s, e - s, e, f"b{code}_{k}"))
        model.AddNoOverlap(intervals[code])

        n_new = len(cands)
        items = cands + [(None, f.start, f.end - f.start, f.order, None) for f in fixed]
        arcs_list = []
        empty = model.NewBoolVar(f"empty{code}")
        arcs_list.append((0, 0, empty))
        for i, (xi, si, di, oi, _) in enumerate(items, start=1):
            first, last = model.NewBoolVar(""), model.NewBoolVar("")
            arcs_list += [(0, i, first), (i, 0, last)]
            if xi is not None:
                arcs_list.append((i, i, xi.Not()))
                model.AddImplication(xi, empty.Not())
            else:
                model.Add(empty == 0)
            for j, (xj, sj, dj, oj, _) in enumerate(items, start=1):
                if i == j or (i > n_new and j > n_new and j != i + 1):
                    continue  # immovable batches follow each other in time order
                lit = model.NewBoolVar("")
                arcs_list.append((i, j, lit))
                if i > n_new and j > n_new:
                    continue
                gap = wash_between(oi, oj, vessel, problem.rules)
                model.Add(sj >= si + di + gap).OnlyEnforceIf(lit)
                if gap:
                    secondary.append((100 * gap) * lit)
        model.AddCircuit(arcs_list)

        # the order the greedy plan runs this vessel in
        active = []
        for i, (xi, si, _, _, slot) in enumerate(items, start=1):
            p = hint_slot.get(slot)
            if xi is None:
                active.append((si, i))
            elif p is not None and p.vessel["code"] == code:
                active.append((p.start, i))
        seq = [0] + [i for _, i in sorted(active)] + [0]
        followed = set(zip(seq, seq[1:]))
        for i, j, lit in arcs_list:
            if i != j or i == 0:  # self-loops follow from the vessel choice
                model.AddHint(lit, (i, j) in followed)
                sequence_vars.append(lit)

    # stability: reward keeping a near-future batch on its vessel, no later than planned
    claimed: Dict[tuple, list] = {}
    for n, (no, code, prev_start) in enumerate(sorted(problem.near)):
        options = []
        for job, s, used, start, xs in slot_vars:
            if job.order["order_no"] == no and code in xs and prev_start >= problem.start_min:
                b = model.NewBoolVar(f"k{n}_{s}")
                model.AddImplication(b, xs[code][0])
                model.Add(start <= prev_start).OnlyEnforceIf(b)
                claimed.setdefault((no, s), []).append(b)
                options.append(b)
        if options:
            kept = model.NewBoolVar(f"kept{n}")
            model.Add(kept <= sum(options))
            secondary.append(200_000 * kept.Not())
    for group in claimed.values():
        model.AddAtMostOne(group)

    # greedy plan as the starting solution
    for job, s, used, start, xs in slot_vars:
        mine = hint_by_order.get(job.order["order_no"], [])
        p = mine[s] if s < len(mine) else None
        q = quantum_for(job.remaining)
        model.AddHint(used, p is not None)
        model.AddHint(start, min(max(p.start, problem.start_min), horizon) if p else problem.start_min)
        for code, (x, qv, _, _) in xs.items():
            chosen = p is not None and p.vessel["code"] == code
            model.AddHint(x, chosen)
            model.AddHint(qv, int(round(p.kg / q)) if chosen else 0)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = max(1, int(workers))
    solver.parameters.random_seed = 1
    # presolve probing alone used up the time limit on 20-order models, before any search
    solver.parameters.cp_model_probing_level = 0
    names = {cp_model.OPTIMAL: "OPTIMAL", cp_model.FEASIBLE: "FEASIBLE",
             cp_model.INFEASIBLE: "INFEASIBLE", cp_model.MODEL_INVALID: "MODEL_INVALID",
             cp_model.UNKNOWN: "UNKNOWN"}

    def extract():
        out = []
        for job, s, used, start, xs in slot_vars:
            q = quantum_for(job.remaining)
            for code, (x, qv, v, dur) in xs.items():
                if solver.Value(x):
                    out.append(Placement(job.order["order_no"], v,
                                         round(solver.Value(qv) * q, 0 if q >= 1 else 2),
                                         solver.Value(start), dur))
        return out

    def run(objective, seconds):
        model.Minimize(objective)
        solver.parameters.max_time_in_seconds = max(0.05, seconds)
        status = solver.Solve(model)
        info = {"status": names.get(status, str(status))}
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            obj, bound = solver.ObjectiveValue(), solver.BestObjectiveBound()
            info.update({"objective": obj, "best_bound": bound,
                         "gap": round(abs(obj - bound) / max(1.0, abs(obj)), 6)})
        return status, info

    primary_expr = sum(primary)
    status, report["stage1"] = run(primary_expr, time_limit_s * 0.5)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return done(names.get(status, str(status)))
    best = extract()
    model.Add(primary_expr <= int(round(solver.ObjectiveValue())))
    stage1_sequence = [solver.Value(lit) for lit in sequence_vars]
    model.ClearHints()
    for lit, value in zip(sequence_vars, stage1_sequence):
        model.AddHint(lit, value)
    for job, s, used, start, xs in slot_vars:
        model.AddHint(used, solver.Value(used))
        model.AddHint(start, solver.Value(start))
        for code, (x, qv, _, _) in xs.items():
            model.AddHint(x, solver.Value(x))
            model.AddHint(qv, solver.Value(qv))
    status2, report["stage2"] = run(sum(secondary), time_limit_s - (time.perf_counter() - started))
    finished = [compact(problem, rebalance(problem, best))]
    if status2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        finished.insert(0, compact(problem, rebalance(problem, extract())))
    # a time-limited stage 2 can end on more batches / washing than stage 1 already had
    best = min(finished, key=lambda p: (bool(validate(problem, p)), score_key(evaluate(problem, p))))
    both_optimal = report["stage1"]["status"] == "OPTIMAL" and report["stage2"]["status"] == "OPTIMAL"
    return done("OPTIMAL" if both_optimal else "FEASIBLE", best)
