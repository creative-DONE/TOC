"""Shared timing rules for the greedy and CP-SAT vessel planners (identical constraints).

All optional fields fall back to the existing values, so plans without them are unchanged:
  vessel.load_mins / unload_mins   (default 0)
  vessel.processing_factor         (default 1.0 x order.mins_per_batch)
  vessel.clean_mins                (default: the previous order's wash_mins)
  vessel.compatible_shades         (default: every shade)
  config.cleaning_rules            {"zero_wash_same_order": bool, "zero_wash_same_shade": bool}
                                   (default: always wash between batches)
  config.working_hours             {"start": "HH:MM", "end": "HH:MM"} (default: 24 h)
Nothing here invents factory data: unset fields mean "no extra constraint".
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple


def batch_duration(order: Dict[str, Any], vessel: Dict[str, Any]) -> int:
    """Vessel occupancy for one batch: loading + processing + unloading (minutes)."""
    base = max(1, int(order.get("mins_per_batch", 60) or 60))
    factor = float(vessel.get("processing_factor", 1.0) or 1.0)
    return (int(vessel.get("load_mins", 0) or 0) + max(1, int(round(base * factor)))
            + int(vessel.get("unload_mins", 0) or 0))


def default_wash(prev_order: Dict[str, Any], vessel: Dict[str, Any]) -> int:
    """Cleaning after a batch when no zero-wash rule applies."""
    if vessel.get("clean_mins") not in (None, ""):
        return max(0, int(vessel["clean_mins"]))
    return max(0, int(prev_order.get("wash_mins", 0) or 0))


def wash_between(prev_order: Dict[str, Any], next_order: Dict[str, Any], vessel: Dict[str, Any],
                 rules: Optional[Dict[str, Any]]) -> int:
    """Sequence-dependent washing between two consecutive batches on one vessel."""
    rules = rules or {}
    if rules.get("zero_wash_same_order") and prev_order.get("order_no") == next_order.get("order_no"):
        return 0
    if rules.get("zero_wash_same_shade") and \
            str(prev_order.get("shade", "")).upper() == str(next_order.get("shade", "")).upper():
        return 0
    return default_wash(prev_order, vessel)


def compatible(order: Dict[str, Any], vessel: Dict[str, Any]) -> bool:
    shades = vessel.get("compatible_shades")
    return not shades or str(order.get("shade", "")).upper() in {str(s).upper() for s in shades}


def _hhmm(value: str) -> int:
    h, m = str(value).strip().split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 24 and 0 <= m < 60) or h * 60 + m > 1440:
        raise ValueError(value)
    return h * 60 + m


def validate_working_hours(wh: Any) -> Optional[Dict[str, str]]:
    if not wh:
        return None
    s, e = _hhmm(wh["start"]), _hhmm(wh["end"])
    if s == e:
        raise ValueError("start and end must differ")
    return {"start": str(wh["start"]).strip(), "end": str(wh["end"]).strip()}


def off_shift_intervals(wh: Optional[Dict[str, str]], base: datetime, from_min: int,
                        days: int = 120) -> List[Tuple[int, int]]:
    """Non-working periods (minutes from plan base) for `days` days after from_min."""
    if not wh:
        return []
    s, e = _hhmm(wh["start"]), _hhmm(wh["end"])
    first_day = max(0, from_min // 1440 - 1)
    out = []
    for d in range(first_day, first_day + days):
        day0 = d * 1440
        if s < e:   # e.g. 06:00-22:00 -> closed 22:00 to 06:00 next day
            out.append((day0 + e, day0 + 1440 + s))
        else:       # night shift, e.g. 22:00-06:00 -> closed 06:00-22:00
            out.append((day0 + e, day0 + s))
    if s < e and first_day == 0:
        out.insert(0, (0, s))
    return out
