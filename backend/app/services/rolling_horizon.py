"""Phase 4: rolling-horizon optimisation for plans too big for one CP-SAT model.

Starts from a complete valid plan (greedy or locally repaired). Each step frees the batches
of one window (a few vessels, a stretch of time), re-optimises them with CP-SAT while all
other batches stay put, and keeps the result only if the whole plan stays valid and scores
strictly better. So the result is never worse than the starting plan, however little time
there is. Windows alternate between the worst late orders and a slide along the timeline;
their size adapts to what the solver manages to finish.
"""
import random
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional, Tuple

from app.services import cpsat_planner as cps
from app.services import resources as res
from app.services.production_rules import batch_duration, default_wash

SINGLE_MODEL_ARCS = 6000     # up to this size one model can usually be proved optimal
MIN_WINDOW, MAX_WINDOW = 6, 24   # batches freed per window
VESSELS_PER_WINDOW = 4
WINDOW_SECONDS = 0.35          # solver time per window (at most an eighth of the total)
WINDOW_EXTRA_SLOTS = 0


def optimise(problem: cps.Problem, incumbent: List[cps.Placement], time_limit_s: float = 5.0,
             workers: int = 8, window_batches: int = 10, only: Optional[set] = None
             ) -> Tuple[Optional[List[cps.Placement]], Dict[str, Any]]:
    """Single model when small, rolling windows when large. `only` limits re-optimisation to
    windows touching those orders (local rescheduling). Returns (placements or None, report)."""
    if only is None:
        _, _, _, arcs = cps.select_model(problem, incumbent)
        if arcs <= SINGLE_MODEL_ARCS:
            result, report = cps.solve(problem, incumbent, time_limit_s=time_limit_s, workers=workers)
            report["mode"] = "single_model"
            return result, report
    return _roll(problem, incumbent, time_limit_s, workers, window_batches, only)


def _roll(problem, incumbent, time_limit_s, workers, size, only):
    started = time.perf_counter()
    rng = random.Random(1)
    start_metrics = cps.evaluate(problem, incumbent)
    best, best_key = list(incumbent), cps.score_key(start_metrics)
    best_tard = start_metrics["weighted_tardiness_min"]
    size = min(MAX_WINDOW, max(MIN_WINDOW, size))
    seconds = min(WINDOW_SECONDS, max(0.2, time_limit_s / 8))
    solved = accepted = invalid = misses = step = 0
    tried: set = set()

    while time.perf_counter() - started < time_limit_s - 0.25 and misses < 60:
        step += 1
        window = _next_window(problem, best, size, only, rng, step, tried)
        if window is None:
            misses += 1
            continue
        free, vessels = window
        sub, hint = _window_problem(problem, best, free, vessels)
        if sub is None:
            misses += 1
            continue
        before = cps.evaluate(sub, hint)
        if before["unscheduled_kg"] <= 1e-6:  # the window may use what lateness headroom is left
            sub = replace(sub, max_tardiness=before["weighted_tardiness_min"]
                          + max(0, start_metrics["weighted_tardiness_min"] - best_tard))
        left = time_limit_s - (time.perf_counter() - started)
        try:
            result, rep = cps.solve(sub, hint, time_limit_s=min(seconds, left), workers=workers,
                                    max_candidates=VESSELS_PER_WINDOW, max_arcs=30000,
                                    extra_slots=WINDOW_EXTRA_SLOTS)
        except Exception:               # one bad window never stops planning
            result, rep = None, {}
        solved += 1
        if result is None:
            size = max(MIN_WINDOW, size - 3)
            misses += 1
            continue
        if rep.get("status") == "OPTIMAL":
            size = min(MAX_WINDOW, size + 2)
        taken = {id(p) for p in free}
        # rebalance across whole orders, not only the batches this window freed
        candidate = cps.rebalance(problem, [p for p in best if id(p) not in taken] + result)
        if cps.validate(problem, candidate):
            invalid += 1
            misses += 1
            continue
        metrics = cps.evaluate(problem, candidate)
        key = cps.score_key(metrics)
        if key < best_key and cps.not_worse_delivery(metrics, start_metrics):
            best, best_key, accepted, misses = candidate, key, accepted + 1, 0
            best_tard = metrics["weighted_tardiness_min"]
            tried.clear()               # the plan changed, earlier windows may improve now
        else:
            misses += 1

    shifted = cps.compact(problem, best)    # close gaps; kept only if valid and not worse
    if not cps.validate(problem, shifted) and cps.score_key(cps.evaluate(problem, shifted)) <= best_key \
            and cps.not_worse_delivery(cps.evaluate(problem, shifted), start_metrics):
        best = shifted
    report = {"mode": "rolling_horizon", "status": "FEASIBLE" if solved else "NOT_RUN",
              "windows_solved": solved, "windows_accepted": accepted, "windows_invalid": invalid,
              "time_limit_s": time_limit_s,
              "wall_s": round(time.perf_counter() - started, 3)}  # no global bound, so no gap
    return best, report


def _next_window(problem, plan, size, only, rng, step, tried):
    """(batches to free, vessel codes). Odd steps target a late order, even steps slide."""
    if not plan:
        return None
    jobs = {j.order["order_no"]: j for j in problem.jobs}
    by_vessel: Dict[str, list] = {}
    for p in plan:
        by_vessel.setdefault(p.vessel["code"], []).append(p)
    all_codes = sorted({v["code"] for j in problem.jobs for v in j.vessels})

    anchors = [p for p in plan if only is None or p.order_no in only]
    if not anchors:
        return None
    if step % 2:
        late: Dict[str, tuple] = {}
        for p in anchors:
            job = jobs[p.order_no]
            over = 0 if job.due_min is None else (p.start + p.duration - job.due_min) * job.weight
            if over > 0 and (p.order_no not in late or over > late[p.order_no][0]):
                late[p.order_no] = (over, p)
        if not late:
            return None
        worst = sorted(late.values(), key=lambda x: -x[0])
        # mostly the worst ones, sometimes any late order
        anchor = worst[min(int(rng.expovariate(0.4)), len(worst) - 1)][1]
    else:
        anchor = rng.choice(sorted(anchors, key=lambda p: (p.start, p.vessel["code"], p.order_no)))

    allowed = [v["code"] for v in jobs[anchor.order_no].vessels]
    home = anchor.vessel["code"]
    # other vessels: the ones free soonest before the anchor, plus some variety
    others = [c for c in allowed if c != home] or [c for c in all_codes if c != home]
    load = {c: sum(p.duration for p in by_vessel.get(c, []) if p.start < anchor.start) for c in others}
    others.sort(key=lambda c: (load[c] + rng.random() * 600, c))
    codes = [home] + others[:VESSELS_PER_WINDOW - 1]

    pool = [p for c in codes for p in by_vessel.get(c, [])]
    # nearest in time, favouring work ahead of the anchor
    pool.sort(key=lambda p: (anchor.start - p.start if p.start <= anchor.start else (p.start - anchor.start) * 2,
                             p.vessel["code"]))
    free = pool[:size]
    if not any(p is anchor for p in free):
        free = [anchor] + free[:size - 1]
    mark = frozenset(id(p) for p in free)
    if mark in tried:
        return None
    tried.add(mark)
    return free, set(codes)


def _window_problem(problem, plan, free, vessels):
    """Sub-problem over `vessels` only: the freed quantity of each order, everything else fixed."""
    jobs = {j.order["order_no"]: j for j in problem.jobs}
    taken = {id(p) for p in free}
    rest = [p for p in plan if id(p) not in taken]
    orders = {no: j.order for no, j in jobs.items()}

    sub_jobs = []
    for no in sorted({p.order_no for p in free}):
        job = jobs[no]
        kept = [p for p in rest if p.order_no == no]
        missing = max(0.0, job.remaining - sum(p.kg for p in plan if p.order_no == no))
        quantity = round(sum(p.kg for p in free if p.order_no == no) + missing, 2)
        ends = [p.start + p.duration for p in kept]
        ends += [f.end for items in problem.fixed.values() for f in items if f.order["order_no"] == no]
        sub_jobs.append(replace(
            job, remaining=quantity, vessels=[v for v in job.vessels if v["code"] in vessels],
            done_end=max(ends) if ends else None,
            kept_fills=job.kept_fills + tuple(p.kg / float(p.vessel["max_cap"]) * 100 for p in kept)))
    if not sub_jobs or any(not j.vessels for j in sub_jobs):
        return None, None

    longest = max(batch_duration(j.order, v) for j in sub_jobs for v in j.vessels)
    wash = max([default_wash(o, v) for o in orders.values() for j in sub_jobs for v in j.vessels]
               + [int(f.order.get("wash_mins", 0) or 0) for items in problem.fixed.values() for f in items] + [0])
    low = max(problem.start_min, min(p.start for p in free) - longest - wash)
    high = max(p.start + p.duration for p in free) + longest + wash

    around: Dict[str, list] = {c: list(problem.fixed.get(c, [])) for c in vessels}
    for p in rest:
        if p.vessel["code"] in vessels:
            around[p.vessel["code"]].append(cps.Fixed(orders[p.order_no], p.start, p.start + p.duration))
    fixed = {c: [f for f in items if f.end + wash > low and f.start < high + wash] for c, items in around.items()}
    blocked = {c: [(s, e) for s, e in problem.blocked.get(c, []) if e > low and s < high] for c in vessels}
    names = {j.order["order_no"] for j in sub_jobs}
    near = frozenset(n for n in problem.near if n[0] in names and n[1] in vessels and low <= n[2] < high)
    # batches on any vessel that stay put also occupy operators and utilities
    shared = tuple(dict(item, reserved=list(item.get("reserved", ())) + [
        (p.start, p.start + p.duration, res.demand(item, p.vessel["code"]))
        for p in rest if p.start < high and p.start + p.duration > low]) for item in problem.resources)
    sub = replace(problem, jobs=sub_jobs, fixed=fixed, blocked=blocked, start_min=low, end_max=high, near=near,
                  resources=shared)
    return sub, list(free)
