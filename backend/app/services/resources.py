"""Phase 5: shared limited resources (operators, steam, water, power ...).

Only what is configured is enforced. A resource is a dict:
    {"name": "operators", "capacity": 6, "per_batch": 1, "per_vessel": {"V1": 2},
     "unavailable": [{"start": "2026-12-08T06:00", "end": "2026-12-08T14:00", "amount": 2}]}
A running batch holds its demand from start to end. Inside the planner each resource also has
"reserved": [(start, end, amount)] from unavailable periods and from batches that cannot move.
"""
from typing import Any, Dict, Iterable, List, Tuple

Span = Tuple[int, int, int]  # start, end, amount


def demand(resource: Dict[str, Any], code: str) -> int:
    return int((resource.get("per_vessel") or {}).get(code, resource.get("per_batch", 0)) or 0)


def fits_at_all(resources: Iterable[Dict[str, Any]], code: str) -> bool:
    return all(demand(r, code) <= int(r["capacity"]) for r in resources)


def peak(spans: Iterable[Span], start: int, end: int) -> int:
    """Largest total amount in use at any moment of [start, end)."""
    events = []
    for s, e, amount in spans:
        if s < end and e > start and amount:
            events += [(max(s, start), amount), (min(e, end), -amount)]
    level = highest = 0
    for _, change in sorted(events):  # releases sort before takes at the same minute
        level += change
        highest = max(highest, level)
    return highest


def next_start(resources, taken: List[Tuple[int, int, str]], code: str, t: int, duration: int) -> int:
    """First start >= t at which every resource has room. `taken` = (start, end, vessel) of
    batches placed so far that are not already in each resource's "reserved"."""
    moved = True
    while moved:
        moved = False
        for r in resources:
            need = demand(r, code)
            if not need or need > int(r["capacity"]):
                continue  # an impossible vessel is excluded before planning
            spans = list(r.get("reserved", ())) + [(s, e, demand(r, c)) for s, e, c in taken]
            while peak(spans, t, t + duration) + need > int(r["capacity"]):
                t = min(e for s, e, a in spans if a and e > t and s < t + duration)
                moved = True
    return t


def violations(resources, new: List[Tuple[int, int, str]]) -> List[str]:
    """Moments where a new batch would need more than is available."""
    out = []
    for r in resources:
        capacity = int(r["capacity"])
        spans = list(r.get("reserved", ())) + [(s, e, demand(r, c)) for s, e, c in new]
        for s, e, code in new:
            if demand(r, code) and peak(spans, s, e) > capacity:
                out.append(f"not enough {r['name']} for a batch on {code}")
                break
    return out


def capped_profile(spans: Iterable[Span], capacity: int) -> List[Span]:
    """Reserved amounts as non-overlapping steps, never above capacity (so history that
    already exceeds it cannot make the optimisation model infeasible)."""
    events: Dict[int, int] = {}
    for s, e, amount in spans:
        if e > s and amount:
            events[s] = events.get(s, 0) + amount
            events[e] = events.get(e, 0) - amount
    out, level, last = [], 0, None
    for t in sorted(events):
        if level > 0 and last is not None and t > last:
            out.append((last, t, min(level, capacity)))
        level += events[t]
        last = t
    return out


def validate_config(value: Any) -> List[Dict[str, Any]]:
    """Check and normalise the configured list; raises ValueError with a readable message."""
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ValueError("resources must be a list")
    out, names = [], set()
    for r in value:
        name = str(r.get("name", "")).strip() if isinstance(r, dict) else ""
        if not name or name.lower() in names:
            raise ValueError("every resource needs its own name")
        names.add(name.lower())
        try:
            capacity = int(r["capacity"])
            per_batch = int(r.get("per_batch", 0))
            per_vessel = {str(k).upper(): int(v) for k, v in (r.get("per_vessel") or {}).items()}
            unavailable = [{"start": str(u["start"]), "end": str(u["end"]), "amount": int(u["amount"])}
                           for u in (r.get("unavailable") or [])]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError(f"resource {name}: capacity, demands and unavailable amounts must be whole numbers")
        if capacity < 0 or per_batch < 0 or any(v < 0 for v in per_vessel.values()):
            raise ValueError(f"resource {name}: values cannot be negative")
        out.append({"name": name, "capacity": capacity, "per_batch": per_batch,
                    "per_vessel": per_vessel, "unavailable": unavailable})
    return out
