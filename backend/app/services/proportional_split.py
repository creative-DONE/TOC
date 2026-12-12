"""Phase 2: proportional batch splitting for vessel planning.

When an order needs more than one batch, its quantity is shared in proportion to the
capacity of the chosen vessels, so every batch has (almost) the same fill percentage:

    common fill = order qty / sum of chosen capacities
    batch kg    = order qty x vessel capacity / sum of chosen capacities

e.g. 3050 kg on 1500 + 1800 kg vessels -> 1386 kg (92.40 %) + 1664 kg (92.44 %).
Quantities are integer-scaled (whole kg, or 0.01 kg if the order has decimals) and the
rounding remainder is handed out by largest remainder, so the total is always exact.

Vessel combinations (including several cycles on one vessel) are chosen by, in order:
on-time delivery, fewest batches, fill tolerance, best loading (least spare capacity),
earliest finish, smallest fill spread. Technical min/max capacities are hard limits.
"""
from dataclasses import dataclass, field
from itertools import combinations_with_replacement
from typing import Callable, Dict, List, Optional, Sequence, Tuple

DEFAULT_MAX_FILL_DIFF_PCT = 2.0


def quantum_for(total: float) -> float:
    """Whole kg for whole-kg orders, otherwise 0.01 kg."""
    return 1.0 if abs(total - round(total)) < 1e-9 else 0.01


def allocate_proportional(total: float, caps: Sequence[float], quantum: Optional[float] = None) -> List[float]:
    """Split `total` in proportion to `caps`; the parts always add up to `total` exactly."""
    if not caps or total <= 0:
        return []
    q = quantum or quantum_for(total)
    units = int(round(total / q))
    cap_sum = float(sum(caps))
    exact = [units * c / cap_sum for c in caps]
    parts = [int(e) for e in exact]  # floor (all positive)
    leftover = units - sum(parts)
    # largest fractional remainder first; ties go to the bigger vessel
    order = sorted(range(len(caps)), key=lambda i: (-(exact[i] - parts[i]), -caps[i], i))
    for i in order[:leftover]:
        parts[i] += 1
    decimals = 0 if q >= 1 else 2
    return [round(p * q, decimals) for p in parts]


def fill_pcts(kgs: Sequence[float], caps: Sequence[float]) -> List[float]:
    return [round(k / c * 100, 2) if c else 0.0 for k, c in zip(kgs, caps)]


def fill_spread(kgs: Sequence[float], caps: Sequence[float]) -> float:
    f = [k / c * 100 for k, c in zip(kgs, caps) if c]
    return round(max(f) - min(f), 4) if len(f) > 1 else 0.0


@dataclass
class SplitBatch:
    vessel: dict
    kg: float
    start: int
    fill_pct: float


@dataclass
class SplitPlan:
    batches: List[SplitBatch]
    spread_pct: float
    within_tolerance: bool
    late_min: int
    finish: int
    notes: List[str] = field(default_factory=list)


def _feasible_kgs(total, caps, mins, maxs):
    kgs = allocate_proportional(total, caps)
    for kg, lo, hi in zip(kgs, mins, maxs):
        if kg <= 0 or kg < lo - 1e-9 or kg > hi + 1e-9:
            return None
    return kgs


def plan_split(
    total: float,
    vessels: List[dict],
    busy: Dict[str, List[Tuple[int, int]]],
    start_min: int,
    duration,
    wash,
    due_min: Optional[int],
    earliest_slot: Callable[[List[Tuple[int, int]], int, int], int],
    max_fill_diff_pct: float = DEFAULT_MAX_FILL_DIFF_PCT,
    strict_tolerance: bool = False,
    extra_batches: int = 2,
    budget: int = 6000,
    kept_fills: Sequence[float] = (),
) -> Optional[SplitPlan]:
    """Best split of `total` kg over `vessels` (each dict: code, min_cap, max_cap), or None
    when no combination respects the technical minimum / maximum capacities.
    `busy` is not modified. `duration` and `wash` are minutes, or functions of the vessel
    (vessel-specific loading / processing / unloading / cleaning)."""
    dur_of = duration if callable(duration) else (lambda v: duration)
    wash_of = wash if callable(wash) else (lambda v: wash)
    usable = [v for v in vessels if float(v.get("max_cap", 0) or 0) > 0]
    if total <= 0 or not usable:
        return None
    # vessels with the same capacity limits are interchangeable when choosing a combination
    types: Dict[Tuple[float, float], List[dict]] = {}
    for v in usable:
        types.setdefault((float(v.get("min_cap", 0) or 0), float(v["max_cap"])), []).append(v)
    type_keys = sorted(types, key=lambda t: -t[1])
    biggest = type_keys[0][1]
    n_min = max(1, int(-(-total // biggest)))
    # each vessel's duration, washing and first free slot are needed for every combination
    durations = {v["code"]: dur_of(v) for v in usable}
    washes = {v["code"]: wash_of(v) for v in usable}
    first_free = {v["code"]: earliest_slot(list(busy.get(v["code"], [])), start_min, durations[v["code"]])
                  for v in usable}

    # No plan can finish before the earliest any vessel can complete one batch
    earliest_finish = min(first_free[c] + durations[c] for c in durations)
    best_key, best = None, None
    evaluated = 0
    for k in range(n_min, n_min + extra_batches + 1):
        for combo in combinations_with_replacement(type_keys, k):
            if evaluated >= budget:
                break
            caps = [t[1] for t in combo]
            if sum(caps) + 1e-9 < total:
                continue
            kgs = _feasible_kgs(total, caps, [t[0] for t in combo], caps)
            if kgs is None:
                continue
            # includes the order's batches that are already fixed (kept_fills)
            fills = [kg / c * 100 for kg, c in zip(kgs, caps)] + list(kept_fills)
            spread = round(max(fills) - min(fills), 4) if len(fills) > 1 else 0.0
            within = spread <= max_fill_diff_pct + 1e-9
            if strict_tolerance and not within:
                continue
            evaluated += 1
            # place the batches: each on the earliest-free vessel of its type (several
            # cycles on one vessel are allowed), largest batch first
            local = {}
            placed = []
            for kg, t in sorted(zip(kgs, combo), key=lambda x: -x[0]):
                options = []
                for v in types[t]:
                    code = v["code"]
                    b = local.get(code)
                    if b is None:
                        b, s0 = busy.get(code, []), first_free[code]
                    else:
                        s0 = earliest_slot(b, start_min, durations[code])
                    options.append((s0 + durations[code], code, v, b, s0))
                end, _, v, b, s = min(options, key=lambda o: (o[0], o[1]))
                b = b + [(s, end + washes[v["code"]])]
                local[v["code"]] = b
                placed.append(SplitBatch(v, kg, s, round(kg / t[1] * 100, 2)))
            finish = max(p.start + durations[p.vessel["code"]] for p in placed)
            late = max(0, finish - due_min) if due_min is not None else 0
            key = (late, k, not within, round(sum(caps) - total, 6), finish, spread)
            if best_key is None or key < best_key:
                best_key = key
                best = SplitPlan(sorted(placed, key=lambda p: (p.start, p.vessel["code"])),
                                 spread, within, late, finish)
        if best is not None and (best.late_min == 0 or best.finish <= earliest_finish):
            break  # on time, or already finishing as early as possible: more splitting cannot help
    if best is not None and not best.within_tolerance:
        best.notes.append(f"fill difference {best.spread_pct:.2f} pp exceeds the preferred "
                          f"{max_fill_diff_pct:g} pp")
    return best
