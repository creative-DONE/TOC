from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from typing import List, Optional, Dict, Any, Callable, Set
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import functools
import math
import json
import os
import hashlib
import threading
import time
import uuid

from app.config import DATA_DIR, guard_not_live
from app.services.proportional_split import plan_split, fill_spread, DEFAULT_MAX_FILL_DIFF_PCT
from app.services import cpsat_planner as cps
from app.services import production_rules as rules_
from app.services import rolling_horizon as rolling
from app.services import resources as res
from app.services import schedule_evaluation
from app.db.vessel_planning_data import (
    VESSELS_DATA, INITIAL_ORDERS, GANTT_SCHEDULE_DATA,
    SCHEDULE_EFFECTIVENESS, BREAKDOWNS_AND_HOLIDAYS
)

router = APIRouter(prefix="/api/vessel-planning", tags=["Vessel Planning"])

def _now_rounded() -> datetime:
    """Current local time rounded up to the next 10 minutes (the real plan start)."""
    now = datetime.now().replace(second=0, microsecond=0)
    return now + timedelta(minutes=(-now.minute) % 10)


# Midnight of the day the plan starts. Batch start_minutes are counted from here, so the
# Gantt chart, batch table and calendar export all show real calendar dates and times.
PLAN_BASE_TIME = _now_rounded().replace(hour=0, minute=0)
CONFIG_KEYS = {"vessels_free_from", "safety_buffer_hrs", "overdue_new_due_days", "schedule_shown",
               "max_fill_diff_pct", "strict_fill_tolerance", "optimizer", "solver_time_limit_s",
               "solver_workers", "cleaning_rules", "working_hours", "enforce_material_stock",
               "stable_window_hours", "overrun_allowance_min", "rolling_window_batches",
               "reschedule_on_production_events",
               "fill_policy", "resources", "material_limits", "default_due_days"}


def _fmt_plan_time(dt: datetime) -> str:
    # Include the real day so batches that run past midnight don't wrap back to "28-Oct".
    return dt.strftime("%d-%b %H:%M")


def _refresh_batch_times(b: Dict[str, Any]) -> None:
    start_dt = PLAN_BASE_TIME + timedelta(minutes=b.get("start_minutes", 0))
    end_dt = start_dt + timedelta(minutes=b.get("duration_minutes", 0))
    b["start"] = _fmt_plan_time(start_dt)
    b["end"] = _fmt_plan_time(end_dt)
    b["start_iso"] = start_dt.strftime("%Y-%m-%dT%H:%M")
    b["end_iso"] = end_dt.strftime("%Y-%m-%dT%H:%M")


INITIAL_ORDER_COUNT = 10


def _initial_orders_and_batches():
    """Starting dataset: only the first 10 ERP orders, renamed "Order 1" .. "Order 10".

    Batches belonging to any other order are dropped so every section stays consistent.
    More orders can still be added through the API / "Add order" button.
    """
    orders = deepcopy(INITIAL_ORDERS[:INITIAL_ORDER_COUNT])
    for i, o in enumerate(orders, start=1):
        o["order_no"] = f"Order {i}"
        # The whole order quantity is dyed; material comes from the shared stock pool
        o["to_dye_kg"] = round(float(o["order_qty"]), 2)
    # Batches are generated from the orders by reschedule() (the ERP sample batches don't
    # match the order quantities), so every section agrees from the start.
    return orders, []


def _fresh_batches() -> List[Dict[str, Any]]:
    return _initial_orders_and_batches()[1]


def _default_config() -> Dict[str, Any]:
    return {
        "vessels_free_from": _now_rounded().strftime("%Y-%m-%dT%H:%M"),
        "safety_buffer_hrs": 4,
        "overdue_new_due_days": 0,
        "schedule_shown": "Optimised (fewest batches)",
        # One shared pool of material (kg) for all orders, used up in order sequence
        "material_stock_kg": 500.0,
        "fixed_plan_count": 0,
        # Proportional splitting: preferred max fill difference between batches of one order
        # (percentage points); strict = never exceed it (otherwise it is reported)
        "max_fill_diff_pct": DEFAULT_MAX_FILL_DIFF_PCT,
        "strict_fill_tolerance": False,
        # Phase 3: "hybrid" = greedy plan improved by CP-SAT; "greedy" = greedy only
        "optimizer": os.environ.get("VP_OPTIMIZER_DEFAULT", "hybrid"),
        "solver_time_limit_s": 5.0,
        "solver_workers": 8,
        # Optional factory rules (empty = not configured), see services/production_rules.py
        "cleaning_rules": {},
        "working_hours": None,
        "enforce_material_stock": False,
        # Phase 4: rolling horizon and dynamic rescheduling (planning policy, not factory data)
        "stable_window_hours": 24.0,        # near-future batches are kept where possible
        "rolling_window_batches": 10,       # batches re-optimised per window on large plans
        "overrun_allowance_min": 30,        # time still reserved for a batch running over
        "reschedule_on_production_events": False,  # the screen doesn't reload after START/STOP
        # Phase 5: "strict" = never exceed max_fill_diff_pct; "flexible" = exceed it only to
        # deliver better, and only after approval
        "fill_policy": "flexible",
        "resources": [],           # operators / utilities, see services/resources.py
        "material_limits": {},     # {"SHADE": {"available_kg": ..., "available_from": ...}}
        "default_due_days": 7,     # same as the Add Order form
    }


def _parse_due(due: str) -> Optional[datetime]:
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(due).strip(), fmt)
        except (ValueError, TypeError):
            continue
    return None


def _normalise_due(due: str) -> str:
    """Accept dd/mm/yyyy or the date picker's yyyy-mm-dd; store as dd/mm/yyyy."""
    parsed = _parse_due(due)
    if parsed is None:
        raise HTTPException(status_code=400, detail="Due date must be a valid date (dd/mm/yyyy)")
    return parsed.strftime("%d/%m/%Y")


def _parse_start(value: str) -> datetime:
    try:
        return datetime.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        return PLAN_BASE_TIME


def _set_plan_base(new_base: datetime) -> None:
    """Move the plan's day-0 to new_base, keeping locked batches at the same real time."""
    global PLAN_BASE_TIME
    delta = int((PLAN_BASE_TIME - new_base).total_seconds() // 60)
    PLAN_BASE_TIME = new_base
    if delta:
        for b in current_batches:
            b["start_minutes"] = b.get("start_minutes", 0) + delta
    for b in current_batches:
        _refresh_batch_times(b)


def _validate_caps(min_cap: float, max_cap: float) -> None:
    if max_cap is None or max_cap <= 0:
        raise HTTPException(status_code=400, detail="Max capacity must be greater than 0 kg")
    if min_cap is None or min_cap < 0:
        raise HTTPException(status_code=400, detail="Min capacity cannot be negative")
    if min_cap > max_cap:
        raise HTTPException(status_code=400, detail="Min capacity cannot be greater than max capacity")


def _vessel_by_code(code: str) -> Optional[Dict[str, Any]]:
    code = (code or "").strip().upper()
    return next((v for v in current_vessels if str(v["code"]).upper() == code), None)


# In-memory working copy for fast, reactive manipulation
current_vessels = deepcopy(VESSELS_DATA)
current_orders, current_batches = _initial_orders_and_batches()
current_breakdowns = deepcopy(BREAKDOWNS_AND_HOLIDAYS)
current_config = _default_config()


# ============================================================================
# PERSISTENCE: the planning data is kept in memory for speed, but every change is also
# written to data/vessel_planning_state.json. Without this, any server restart (including
# uvicorn's auto-reload, which OneDrive syncing can trigger) silently threw edits away.
# ============================================================================
STATE_FILE = Path(os.environ.get("VESSEL_PLANNING_STATE_FILE", DATA_DIR / "vessel_planning_state.json"))
guard_not_live(STATE_FILE, "vessel planning state")  # tests never load or save the live plan
STATE_VERSION = 1


def _save_state() -> None:
    payload = {
        "version": STATE_VERSION,
        "plan_base": PLAN_BASE_TIME.strftime("%Y-%m-%dT%H:%M"),
        "config": current_config,
        "vessels": current_vessels,
        "orders": current_orders,
        "batches": current_batches,
        "breakdowns": current_breakdowns,
    }
    path = Path(STATE_FILE)
    guard_not_live(path, "vessel planning state")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash mid-write never leaves a half-written file


def _load_state() -> bool:
    """Load the saved plan. Returns False (keep defaults) if there is none or it's unreadable."""
    global PLAN_BASE_TIME, current_config, current_vessels, current_orders, current_batches, current_breakdowns
    path = Path(STATE_FILE)
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != STATE_VERSION:
            return False
        base = datetime.fromisoformat(data["plan_base"])
        config = {**_default_config(), **data["config"]}
        vessels, orders = list(data["vessels"]), list(data["orders"])
        batches, breakdowns = list(data["batches"]), list(data["breakdowns"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Vessel planning: ignoring unreadable saved state ({exc}); starting fresh.")
        return False
    PLAN_BASE_TIME = base
    current_config, current_vessels, current_orders = config, vessels, orders
    current_batches, current_breakdowns = batches, breakdowns
    _ensure_batch_uids()  # plans saved before uids existed
    return True

class OrderCreate(BaseModel):
    order_no: str
    shade: str
    order_qty: float
    stock_qty: float = 0.0
    mins_per_batch: int = 60
    due_date: Optional[str] = None  # default: today + default_due_days
    priority: int = 2
    wash_mins: int = 30

class OrderUpdate(BaseModel):
    order_no: Optional[str] = None
    shade: Optional[str] = None
    order_qty: Optional[float] = None
    stock_qty: Optional[float] = None
    mins_per_batch: Optional[int] = None
    due_date: Optional[str] = None
    priority: Optional[int] = None
    wash_mins: Optional[int] = None

class VesselCreate(BaseModel):
    code: str
    min_cap: float = 0.0
    max_cap: float = 500.0

class VesselUpdate(BaseModel):
    code: Optional[str] = None
    min_cap: Optional[float] = None
    max_cap: Optional[float] = None

class DowntimeCreate(BaseModel):
    vessel: Optional[str] = ""
    start_time: str
    end_time: str
    reason: str

class MoveBatchRequest(BaseModel):
    batch_id: int
    target_vessel: str
    target_start_min: int
    uid: Optional[str] = None           # guards against a screen that hasn't reloaded
    ref_batch_id: Optional[int] = None  # dropped on a batch: place before / after it
    side: Optional[str] = None          # "before" | "after"
    quantity: Optional[float] = None    # kg to transfer; None = the whole batch
    accept_fill_difference: bool = False  # flexible filling: confirmed by the user

class BatchUpdate(BaseModel):
    order: Optional[str] = None
    shade: Optional[str] = None
    vessel: Optional[str] = None
    batch_no: Optional[int] = None
    batch_kg: Optional[float] = None
    start_minutes: Optional[int] = None
    duration_minutes: Optional[int] = None
    wash_before: Optional[str] = None
    is_fixed: Optional[bool] = None
# ============================================================================
# SCHEDULER: rebuilds the proposed (unlocked) batches whenever planning data changes
# ============================================================================
def _minutes_from_base(value: str) -> int:
    return max(0, int((_parse_start(value) - PLAN_BASE_TIME).total_seconds() // 60))


def _downtime_intervals(vessel_code: str) -> List[tuple]:
    out = []
    for d in current_breakdowns:
        if d.get("vessel") in ("ALL VESSELS", vessel_code):
            try:
                s = datetime.fromisoformat(str(d["start_time"]).strip())
                e = datetime.fromisoformat(str(d["end_time"]).strip())
            except (ValueError, TypeError):
                continue
            out.append((int((s - PLAN_BASE_TIME).total_seconds() // 60),
                        int((e - PLAN_BASE_TIME).total_seconds() // 60)))
    return out


def _earliest_slot(busy: List[tuple], t0: int, duration: int) -> int:
    """First start >= t0 where [start, start+duration) overlaps no busy interval."""
    t = t0
    for s, e in sorted(busy):
        if t + duration <= s:
            break
        if e > t:
            t = e
    return t


def _order_sort_key(o: Dict[str, Any]):
    due = _parse_due(o.get("due_date")) or datetime.max
    mode = current_config.get("schedule_shown", "")
    if mode.startswith("Basic"):
        return (due, o.get("id", 0))
    if mode.startswith("Minimise"):
        return (str(o.get("shade", "")), due, o.get("id", 0))
    return (o.get("priority", 2), due, o.get("id", 0))  # Optimised: priority, then due date


def _is_pinned(b: Dict[str, Any]) -> bool:
    """Batches the planner must leave exactly where they are: fixed plan, moved/edited by
    hand, or already started on the shop floor (execution tracking)."""
    return bool(b.get("is_fixed") or b.get("moved_by_hand") or b.get("execution_started"))


def _ensure_batch_uids() -> None:
    for b in current_batches:
        if not b.get("uid"):
            b["uid"] = uuid.uuid4().hex


def find_batch_by_uid(uid: str) -> Optional[Dict[str, Any]]:
    return next((b for b in current_batches if b.get("uid") == uid), None)


def mark_execution_started(uid: str) -> None:
    """Called by execution tracking: keep a started batch fixed in place from now on."""
    set_execution_status(uid, "RUNNING")


# ============================================================================
# PRODUCTION LOCKING AND SCHEDULE VALIDATION
# A batch whose START was pressed is production: its vessel, actual start, quantity and
# uid are frozen. RUNNING / PAUSED batches are locked, COMPLETED ones are history.
# Every plan change runs as one transaction (see _atomic): it is validated before it is
# saved, and on any error the previous valid plan is restored untouched.
# ============================================================================
plan_lock = threading.RLock()  # serialises plan changes and production status updates
LOCKED_STATUSES = ("RUNNING", "PAUSED", "COMPLETED")
_execution_status_provider: Optional[Callable[[], Dict[str, str]]] = None
_txn_baseline: Optional[Dict[str, Any]] = None


def set_execution_status_provider(fn: Optional[Callable[[], Dict[str, str]]]) -> None:
    """Tracking registers a {batch_uid: status} lookup on its database (source of truth)."""
    global _execution_status_provider
    _execution_status_provider = fn


_execution_progress_provider: Optional[Callable[[], Dict[str, Dict[str, float]]]] = None


def set_execution_progress_provider(fn) -> None:
    """Tracking registers {batch_uid: {"remaining_min": ...}} for unfinished executions."""
    global _execution_progress_provider
    _execution_progress_provider = fn


def _execution_progress() -> Dict[str, Dict[str, float]]:
    try:
        return (_execution_progress_provider() or {}) if _execution_progress_provider else {}
    except Exception as exc:  # fall back to planned durations
        print(f"Vessel planning: could not read execution progress ({exc})")
        return {}


def set_execution_status(uid: str, status: str) -> bool:
    """Record a batch's production status in the plan. Returns False if the uid is unknown."""
    with plan_lock:
        b = find_batch_by_uid(uid)
        if b is None:
            return False
        if b.get("execution_status") != status or not b.get("execution_started"):
            b["execution_started"] = True
            b["execution_status"] = status
            _save_state()
        return True


def _sync_execution_status() -> None:
    """Copy production status from the tracking database onto the plan, so locking never
    depends only on the saved plan file (or on the Gantt's red time line)."""
    if _execution_status_provider is None:
        return
    try:
        statuses = _execution_status_provider() or {}
    except Exception as exc:  # tracking DB unavailable: fall back to the plan's own flags
        print(f"Vessel planning: could not read execution status ({exc})")
        return
    for b in current_batches:
        st = statuses.get(b.get("uid"))
        if st:
            b["execution_started"] = True
            b["execution_status"] = st


def production_status(b: Dict[str, Any]) -> Optional[str]:
    """RUNNING / PAUSED / COMPLETED for started batches, None for planned ones."""
    if b.get("execution_status") in LOCKED_STATUSES:
        return b["execution_status"]
    return "RUNNING" if b.get("execution_started") else None  # plans saved before statuses


def _is_production_locked(b: Dict[str, Any]) -> bool:
    return production_status(b) is not None


def _lock_error(b: Dict[str, Any], action: str) -> HTTPException:
    st = production_status(b)
    what = f"{b.get('order')} batch #{b.get('batch_no')} on {b.get('vessel')}"
    if st == "COMPLETED":
        msg = f"{what} is completed production history and cannot be {action}."
    else:
        msg = (f"{what} is {st.lower()} in production and cannot be {action}. "
               f"Started batches keep their vessel, start time and quantity.")
    return HTTPException(status_code=409, detail=msg)


def _locked_in(batches: List[Dict[str, Any]], **match) -> List[Dict[str, Any]]:
    return [b for b in batches if _is_production_locked(b)
            and all(b.get(k) == v for k, v in match.items())]


def _locked_fingerprint() -> Dict[str, tuple]:
    """Production-critical fields of every locked batch, using real (not relative) time."""
    return {
        b["uid"]: (
            b.get("vessel"),
            (PLAN_BASE_TIME + timedelta(minutes=b.get("start_minutes", 0))).isoformat(),
            b.get("duration_minutes"),
            round(float(b.get("batch_kg", 0) or 0), 3),
        )
        for b in current_batches if _is_production_locked(b) and b.get("uid")
    }


def _schedule_problems(batches: List[Dict[str, Any]]) -> Dict[tuple, str]:
    """Hard-constraint violations in a plan: unknown vessel, above max capacity, overlap."""
    problems: Dict[tuple, str] = {}
    vessels = {v["code"]: v for v in current_vessels}
    by_vessel: Dict[str, List[Dict[str, Any]]] = {}
    for b in batches:
        label = f"{b.get('order')} batch #{b.get('batch_no')}"
        v = vessels.get(b.get("vessel"))
        if v is None:
            problems[("vessel", b.get("uid"))] = f"{label} is on unknown vessel {b.get('vessel')}"
            continue
        if float(b.get("batch_kg", 0) or 0) > float(v["max_cap"]) + 1e-6:
            problems[("capacity", b.get("uid"), v["max_cap"])] = (
                f"{label} ({b.get('batch_kg')} kg) exceeds {v['code']} max capacity ({v['max_cap']:g} kg)")
        elif float(b.get("batch_kg", 0) or 0) < float(v.get("min_cap", 0) or 0) - 1e-6:
            problems[("min_capacity", b.get("uid"), v.get("min_cap"))] = (
                f"{label} ({b.get('batch_kg')} kg) is below {v['code']} technical minimum ({v['min_cap']:g} kg)")
        by_vessel.setdefault(v["code"], []).append(b)
    for code, bs in by_vessel.items():
        bs = sorted(bs, key=lambda x: (x.get("start_minutes", 0), x.get("duration_minutes", 0)))
        last = None  # batch with the latest end so far
        for b in bs:
            if last is not None:
                last_end = last.get("start_minutes", 0) + last.get("duration_minutes", 0)
                if b.get("start_minutes", 0) < last_end:
                    key = ("overlap",) + tuple(sorted((str(last.get("uid")), str(b.get("uid")))))
                    problems[key] = (f"{last.get('order')} batch #{last.get('batch_no')} and "
                                     f"{b.get('order')} batch #{b.get('batch_no')} overlap on {code}")
            b_end = b.get("start_minutes", 0) + b.get("duration_minutes", 0)
            if last is None or b_end > last.get("start_minutes", 0) + last.get("duration_minutes", 0):
                last = b
    return problems


def _validate_candidate() -> None:
    """Reject the candidate plan if it adds a hard-constraint violation or alters production.
    Problems that already existed before this change are reported by /validate, not blocked."""
    if _txn_baseline is None:
        return
    after = _locked_fingerprint()
    for uid, before in _txn_baseline["locked"].items():
        if after.get(uid) != before:
            raise HTTPException(status_code=409, detail=(
                "Change rejected: it would move, resize or remove a batch that has started production."))
    new = [msg for key, msg in _schedule_problems(current_batches).items()
           if key not in _txn_baseline["problems"]]
    if new:
        raise HTTPException(status_code=409, detail="Change rejected: " + "; ".join(new[:5]))


def _commit() -> None:
    """Validate, then save. Nothing reaches disk unless the plan is valid."""
    _validate_candidate()
    _save_state()


def _snapshot() -> tuple:
    return deepcopy((PLAN_BASE_TIME, current_config, current_vessels, current_orders,
                     current_batches, current_breakdowns))


def _restore(snap: tuple) -> None:
    global PLAN_BASE_TIME, current_config, current_vessels, current_orders, current_batches, current_breakdowns
    (PLAN_BASE_TIME, current_config, current_vessels, current_orders,
     current_batches, current_breakdowns) = snap


def _atomic(fn):
    """Run a plan-changing endpoint as one all-or-nothing transaction under plan_lock."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        global _txn_baseline
        with plan_lock:
            if _txn_baseline is not None:  # nested call: the outer transaction covers it
                return fn(*args, **kwargs)
            _sync_execution_status()
            snap = _snapshot()
            _txn_baseline = {"locked": _locked_fingerprint(),
                             "problems": set(_schedule_problems(current_batches))}
            try:
                return fn(*args, **kwargs)
            except BaseException:
                _restore(snap)  # keep the previous valid plan, in memory and on disk
                raise
            finally:
                _txn_baseline = None
    return wrapper


def _allocate_stock() -> None:
    """Share one pool of material between all orders, in order-list sequence.

    Order 1 takes what it needs first, then Order 2 gets what's left, and so on. Each order
    gets: stock_available_kg (pool left when its turn comes), stock_used_kg, stock_left_kg
    (pool after it) and stock_short_kg / stock_short (material it is missing -> shown red).
    """
    pool = round(max(0.0, float(current_config.get("material_stock_kg", 0) or 0)), 2)
    for o in current_orders:
        need = round(max(0.0, float(o.get("order_qty", 0) or 0)), 2)
        used = min(need, pool)
        o["to_dye_kg"] = need
        o["stock_available_kg"] = pool
        o["stock_used_kg"] = round(used, 2)
        pool = round(pool - used, 2)
        o["stock_left_kg"] = pool
        o["stock_short_kg"] = round(need - used, 2)
        o["stock_short"] = need - used > 0


def _fill_policy() -> str:
    strict = current_config.get("fill_policy") == "strict" or current_config.get("strict_fill_tolerance")
    return "strict" if strict else "flexible"


def _with_reserved(resources: tuple, spans: list) -> tuple:
    """Resources with extra batches (start, end, vessel code) counted as already in use."""
    return tuple(dict(r, reserved=list(r.get("reserved", ())) + [(s, e, res.demand(r, c)) for s, e, c in spans])
                 for r in resources)


def reschedule(full: bool = False, use_solver: bool = True, seed: Optional[list] = None) -> None:
    """Re-plan, then save to disk so the change survives refreshes and server restarts.
    By default only what the change affects is rearranged; full=True rebuilds everything."""
    _replan(full, use_solver, seed)
    _commit()


LAST_SOLVER_REPORT: Dict[str, Any] = {"status": "NOT_RUN"}


def _now_min() -> int:
    """Current time in plan minutes (rounded up): nothing new is planned before this."""
    return int(-(-(datetime.now() - PLAN_BASE_TIME).total_seconds() // 60))


def _occupancy(pinned: List[Dict[str, Any]]) -> tuple:
    """When each locked batch really frees its vessel. Returns ({uid: end minute},
    {vessels paused with no known restart time}).

    RUNNING: now + remaining processing time (an allowance once it runs over).
    PAUSED: restart + remaining, where restart is the end of a downtime covering now. With no
    downtime entered the restart is unknown, so no new work is planned on that vessel."""
    now, progress, ends, unknown = _now_min(), _execution_progress(), {}, set()
    allowance = int(current_config.get("overrun_allowance_min", 30) or 0)
    for b in pinned:
        planned_end = b["start_minutes"] + b["duration_minutes"]
        status = production_status(b)
        if status not in ("RUNNING", "PAUSED"):
            ends[b.get("uid")] = planned_end
            continue
        remaining = (progress.get(b.get("uid")) or {}).get("remaining_min")
        if remaining is None:
            remaining = max(0, planned_end - max(now, b["start_minutes"]))
        remaining = int(-(-remaining // 1))
        if status == "RUNNING":
            expected = now + (remaining if remaining > 0 else allowance)
        else:
            restart = max((e for s, e in _downtime_intervals(b["vessel"]) if s <= now < e), default=None)
            if restart is None:
                unknown.add(b["vessel"])
            expected = (restart if restart is not None else now) + remaining
        ends[b.get("uid")] = max(planned_end, expected)
    return ends, unknown


def _build_problem(pinned: List[Dict[str, Any]], full: bool = False, relaxed: bool = False) -> tuple:
    """Planning inputs shared by the greedy and CP-SAT planners.
    Returns (problem, issues) where issues = {order_no: (kg not schedulable, reason)}."""
    start_min = max(_minutes_from_base(current_config.get("vessels_free_from")), _now_min())
    working = current_config.get("working_hours")
    off = rules_.off_shift_intervals(working, PLAN_BASE_TIME, start_min)
    shift = None
    if working:
        s, e = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in (working["start"], working["end"]))
        shift = (e - s) % 1440
    blocked = {v["code"]: _downtime_intervals(v["code"]) + off for v in current_vessels}
    orders = {o["order_no"]: o for o in current_orders}
    fixed: Dict[str, List[cps.Fixed]] = {}
    ends, unknown_restart = _occupancy(pinned)
    for b in pinned:
        order = orders.get(b["order"]) or {"order_no": b["order"], "shade": b.get("shade"), "wash_mins": 0}
        end = ends[b.get("uid")]
        b.pop("expected_end_iso", None)
        if end > b["start_minutes"] + b["duration_minutes"]:  # informative; planned times stay
            b["expected_end_iso"] = (PLAN_BASE_TIME + timedelta(minutes=end)).strftime("%Y-%m-%dT%H:%M")
        fixed.setdefault(b["vessel"], []).append(cps.Fixed(order, b["start_minutes"], end))

    previous: Dict[str, set] = {}
    for b in current_batches:
        if not _is_pinned(b):
            previous.setdefault(b.get("order"), set()).add(b.get("vessel"))

    # shared resources: unavailable periods and the batches that cannot move use them first
    resources = tuple(dict(r, reserved=[(_minutes_from_base(u["start"]), _minutes_from_base(u["end"]), u["amount"])
                                        for u in r.get("unavailable", [])])
                      for r in (current_config.get("resources") or []))
    resources = _with_reserved(resources, [(b["start_minutes"], ends[b.get("uid")], b["vessel"]) for b in pinned])
    # dye / chemical stock per shade, as kg of fabric it can still dye
    limits = {str(k).upper(): v for k, v in (current_config.get("material_limits") or {}).items()}
    dye_left = {shade: max(0.0, float(v["available_kg"]) - sum(
        b.get("batch_kg", 0) for b in pinned
        if str(b.get("shade", "")).upper() == shade and not _is_production_locked(b)))
        for shade, v in limits.items() if v.get("available_kg") is not None}
    strict = _fill_policy() == "strict"
    tolerance = float(current_config.get("max_fill_diff_pct", DEFAULT_MAX_FILL_DIFF_PCT) or 0)
    caps = {v["code"]: float(v["max_cap"]) for v in current_vessels}

    jobs, issues = [], {}
    for o in sorted(current_orders, key=_order_sort_key):
        no = o["order_no"]
        # a batch sent for reprocessing stays as history but no longer counts as done
        done_kg = sum(b.get("batch_kg", 0) for b in pinned if b["order"] == no and not b.get("reprocess"))
        remaining = round(o.get("to_dye_kg", 0) - done_kg, 2)
        o["split"] = None
        if remaining <= 0:
            continue
        if current_config.get("enforce_material_stock"):
            available = round(max(0.0, o.get("stock_used_kg", 0) - done_kg), 2)
            if available < remaining:
                issues[no] = (round(remaining - available, 2), "not enough material in stock")
                remaining = available
                if remaining <= 0:
                    continue
        shade, ready = str(o.get("shade", "")).upper(), None
        if shade in limits and limits[shade].get("available_from"):
            ready = _minutes_from_base(limits[shade]["available_from"])
        if shade in dye_left:
            take = round(min(remaining, dye_left[shade]), 2)
            dye_left[shade] = round(dye_left[shade] - take, 2)
            if take < remaining:
                already = issues.get(no, (0, None))[0]
                issues[no] = (round(already + remaining - take, 2), f"not enough dye / chemical stock for {shade}")
                remaining = take
                if remaining <= 0:
                    continue
        eligible = [v for v in current_vessels if rules_.compatible(o, v) and v["code"] not in unknown_restart
                    and res.fits_at_all(resources, v["code"])
                    and (shift is None or rules_.batch_duration(o, v) <= shift)]
        # batches that stay put count toward the order's fill difference
        kept = tuple(b["batch_kg"] / caps[b["vessel"]] * 100 for b in pinned
                     if b["order"] == no and caps.get(b["vessel"]) and not b.get("reprocess")
                     and (strict or _is_production_locked(b)))
        approval = o.get("fill_approval") or {}
        limit = tolerance
        if not strict and abs(approval.get("order_qty", -1) - o.get("order_qty", 0)) < 0.01:
            limit = max(tolerance, approval["max_pct"])
        due = _parse_due(o.get("due_date"))
        due_min = int((due + timedelta(days=1) - PLAN_BASE_TIME).total_seconds() // 60) if due else None
        jobs.append(cps.Job(o, remaining, eligible, due_min, frozenset(previous.get(no, ())), kept_fills=kept,
                            ready_min=ready, max_spread=None if relaxed and not strict else limit))
    problem = cps.Problem(
        jobs=jobs, fixed=fixed, blocked=blocked, start_min=start_min,
        rules=current_config.get("cleaning_rules") or {},
        max_fill_diff_pct=float(current_config.get("max_fill_diff_pct", DEFAULT_MAX_FILL_DIFF_PCT) or 0),
        strict_tolerance=bool(current_config.get("strict_fill_tolerance", False)),
        vessel_count=len(current_vessels), resources=resources)
    window = float(current_config.get("stable_window_hours", 24) or 0) * 60
    if not full and window:
        problem.near = frozenset(
            (b["order"], b["vessel"], b["start_minutes"]) for b in current_batches
            if not _is_pinned(b) and start_min <= b.get("start_minutes", 0) < start_min + window)
    return problem, issues


def _greedy_plan(problem: "cps.Problem") -> List["cps.Placement"]:
    """Phase 2 greedy EDD / priority plan: the CP-SAT starting solution and fallback."""
    vessels = {v["code"]: v for v in current_vessels}
    booked: Dict[str, List[tuple]] = {}   # batches: (start, end + washing after)
    for code, items in problem.fixed.items():
        if code in vessels:
            booked[code] = [(f.start, f.end + rules_.default_wash(f.order, vessels[code])) for f in items]
    placements: List[cps.Placement] = []
    for job in problem.jobs:
        order = job.order
        wash_of = lambda v, o=order: rules_.default_wash(o, v)
        busy = {v["code"]: problem.blocked.get(v["code"], [])
                + [(s - wash_of(v), e) for s, e in booked.get(v["code"], [])]  # room to wash first
                for v in job.vessels}
        limit = cps.fill_limit(job)

        def split(extra):
            return plan_split(job.remaining, job.vessels, busy, max(problem.start_min, job.ready_min or 0),
                              lambda v, o=order: rules_.batch_duration(o, v), wash_of, job.due_min,
                              _earliest_slot, max_fill_diff_pct=problem.max_fill_diff_pct if limit is None else limit,
                              strict_tolerance=limit is not None, extra_batches=extra, kept_fills=job.kept_fills)

        plan = split(2) or split(5)  # more batches may be needed to stay within the limits
        if plan is None:
            continue
        for part in plan.batches:
            duration = rules_.batch_duration(order, part.vessel)
            placements.append(cps.Placement(order["order_no"], part.vessel, part.kg, part.start, duration))
            booked.setdefault(part.vessel["code"], []).append(
                (part.start, part.start + duration + wash_of(part.vessel)))
    return cps.level(problem, placements) if problem.resources else placements


def _local_repair(problem: "cps.Problem", previous: List[Dict[str, Any]], insert_first: bool = False) -> tuple:
    """Local rescheduling: orders whose planned batches still fit keep their vessels and
    sequence (pushed later only where something now blocks them, pulled earlier into gaps);
    only the other orders are planned again, either into the free time left (default) or, with
    insert_first, ahead of the kept batches (urgent work). Returns (placements, affected)."""
    mine: Dict[str, list] = {}
    for b in previous:
        mine.setdefault(b["order"], []).append(b)
    keep, replan = [], []
    for job in problem.jobs:
        vessels = {v["code"]: v for v in job.vessels}
        old = mine.get(job.order["order_no"], [])
        intact = old and abs(sum(b["batch_kg"] for b in old) - job.remaining) < 0.01 and all(
            b["vessel"] in vessels and float(vessels[b["vessel"]].get("min_cap", 0) or 0) - 1e-6 <= b["batch_kg"]
            <= float(vessels[b["vessel"]]["max_cap"]) + 1e-6 for b in old)
        if intact and cps.fill_limit(job) is not None:
            fills = [b["batch_kg"] / float(vessels[b["vessel"]]["max_cap"]) * 100 for b in old]
            intact = cps.spread_of(fills + list(job.kept_fills)) <= cps.fill_limit(job) + 0.011
        if intact:
            keep += [(b["start_minutes"], job, vessels[b["vessel"]], b["batch_kg"]) for b in old]
        else:
            replan.append(job)

    placed: List[cps.Placement] = []
    occupied: Dict[str, list] = {c: [(f.start, f.end, f.order) for f in items] for c, items in problem.fixed.items()}
    taken: list = []

    def book(p, order):
        occupied.setdefault(p.vessel["code"], []).append((p.start, p.start + p.duration, order))
        taken.append((p.start, p.start + p.duration, p.vessel["code"]))
        placed.append(p)

    if replan and insert_first:
        orders = {j.order["order_no"]: j.order for j in replan}
        for p in _greedy_plan(replace(problem, jobs=replan)):
            book(p, orders[p.order_no])
    for planned, job, vessel, kg in sorted(keep, key=lambda k: (k[0], k[2]["code"])):
        duration = rules_.batch_duration(job.order, vessel)
        t = cps.earliest_fit(problem, occupied.setdefault(vessel["code"], []), vessel, job.order,
                             max(planned, problem.start_min, job.ready_min or 0), duration, taken)
        book(cps.Placement(job.order["order_no"], vessel, kg, t, duration), job.order)
    if replan and not insert_first:
        fixed = {c: [cps.Fixed(order, s, e) for s, e, order in items] for c, items in occupied.items()}
        placed += _greedy_plan(replace(problem, jobs=replan, fixed=fixed,
                                       resources=_with_reserved(problem.resources, taken)))
    return cps.compact(problem, placed), {j.order["order_no"] for j in replan}


def _optimise(problem: "cps.Problem", previous: List[Dict[str, Any]], full: bool = False,
              use_solver: bool = True) -> List["cps.Placement"]:
    """Pick the best validated plan: greedy, local repair of the previous plan, or CP-SAT
    on top of the better of the two. Nothing replaces a plan that is better than it."""
    global LAST_SOLVER_REPORT
    greedy = _greedy_plan(problem)
    greedy_errors = cps.validate(problem, greedy)
    greedy_metrics = cps.evaluate(problem, greedy)
    report: Dict[str, Any] = {"optimizer": current_config.get("optimizer", "hybrid"), "used": "greedy",
                              "greedy": greedy_metrics, "generated_at": datetime.now().isoformat(timespec="seconds")}
    chosen, metrics = (None, None) if greedy_errors else (greedy, greedy_metrics)
    only = None  # None = optimise everything

    def better(candidate_metrics, ties=False):
        if metrics is None:
            return True
        key, current = cps.score_key(candidate_metrics), cps.score_key(metrics)
        return (key < current or (ties and key == current)) and cps.not_worse_delivery(candidate_metrics, metrics)

    if previous and not full:
        repair = None
        for insert_first in (False, True):
            candidate, affected = _local_repair(problem, previous, insert_first)
            if not cps.validate(problem, candidate):
                found = cps.evaluate(problem, candidate)
                if repair is None or cps.score_key(found) < cps.score_key(repair[1]):
                    repair = (candidate, found, affected)
            if not affected:
                break  # nothing to insert, both strategies are the same
        if repair is not None:
            report["local_repair"] = repair[1]
            if better(repair[1], ties=True):  # widen to a full rebuild only when that is better
                chosen, metrics, report["used"], only = repair[0], repair[1], "local_repair", repair[2]
    report["scope"] = "full" if only is None else "local"

    if report["optimizer"] == "hybrid" and use_solver and problem.jobs and (only is None or only):
        seconds = float(current_config.get("solver_time_limit_s", 5.0))
        if _fill_policy() == "flexible" and (greedy_metrics["unscheduled_kg"] or greedy_metrics["weighted_late"]):
            seconds *= 0.65  # the rest is used to look for a better plan that would need approval
        try:
            result, solver_report = rolling.optimise(
                problem, chosen if chosen is not None else greedy, time_limit_s=seconds,
                workers=int(current_config.get("solver_workers", 8)),
                window_batches=int(current_config.get("rolling_window_batches", 10)), only=only)
        except Exception as exc:  # a solver problem must never stop planning
            result, solver_report = None, {"status": "ERROR", "error": str(exc)[:200]}
        report["solver"] = solver_report
        if result is not None:
            errors = cps.validate(problem, result)
            if errors:
                report["rejected"] = errors[:5]
            else:
                found = cps.evaluate(problem, result)
                report["cpsat"] = found
                if better(found):
                    chosen, metrics, report["used"] = result, found, "cpsat"
    LAST_SOLVER_REPORT = report
    if chosen is None:  # never publish an infeasible schedule; _atomic keeps the old plan
        raise HTTPException(status_code=409, detail="No valid schedule: " + "; ".join(greedy_errors[:3]))
    return chosen


def _consider_deviation(pinned: list, full: bool, problem: "cps.Problem",
                        placements: List["cps.Placement"]) -> List["cps.Placement"]:
    """Flexible filling: if exceeding the tolerance would deliver better, store that plan as a
    request for approval. The published plan stays within the tolerance."""
    searched = hashlib.sha1(repr((
        sorted((p.order_no, p.vessel["code"], p.start, p.kg) for p in placements),
        sorted((j.order["order_no"], j.remaining, j.due_min, j.order.get("priority")) for j in problem.jobs),
    )).encode()).hexdigest()
    if not full and current_config.get("fill_search_key") == searched:
        return placements  # nothing changed since the last search; its result still stands
    current_config["fill_search_key"] = searched
    current_config.pop("fill_approval_request", None)
    base = cps.evaluate(problem, placements)
    if base["unscheduled_kg"] <= 1e-6 and not base["weighted_late"]:
        return placements
    relaxed, _ = _build_problem(pinned, full, relaxed=True)
    limited = {j.order["order_no"]: j for j in problem.jobs}
    relaxed.jobs = [limited.get(j.order["order_no"], j)  # declined for this quantity: keep the limit
                    if j.order.get("fill_declined_qty") == j.order.get("order_qty") else j for j in relaxed.jobs]
    options = [p for p in (placements, _greedy_plan(relaxed)) if not cps.validate(relaxed, p)]
    if not options:
        return placements
    best = min(options, key=lambda p: cps.score_key(cps.evaluate(relaxed, p)))
    if current_config.get("optimizer", "hybrid") == "hybrid":
        try:
            result, _ = rolling.optimise(
                relaxed, best, time_limit_s=float(current_config.get("solver_time_limit_s", 5.0)) * 0.35,
                workers=int(current_config.get("solver_workers", 8)),
                window_batches=int(current_config.get("rolling_window_batches", 10)))
        except Exception:
            result = None
        if result is not None and not cps.validate(relaxed, result):
            if cps.score_key(cps.evaluate(relaxed, result)) < cps.score_key(cps.evaluate(relaxed, best)):
                best = result
    found = cps.evaluate(relaxed, best)

    def delivery(m):
        return (m["unscheduled_kg"], m["weighted_late"], m["weighted_tardiness_min"])

    if not (delivery(found) < delivery(base) and cps.not_worse_delivery(found, base)):
        return placements
    deviating = []
    for job in problem.jobs:
        mine = [p for p in best if p.order_no == job.order["order_no"]]
        spread = cps.order_spread(job, mine)
        if mine and spread > cps.fill_limit(job) + 0.011:
            deviating.append({"order": job.order["order_no"], "order_qty": job.order.get("order_qty"),
                              "fill_difference_pct": round(spread, 2),
                              "fill_pcts": [round(p.kg / float(p.vessel["max_cap"]) * 100, 2) for p in mine]})
    if not deviating:  # a better plan that is within the limits after all
        return best if not cps.validate(problem, best) else placements
    keys = ("unscheduled_kg", "late_orders", "weighted_tardiness_min")
    current_config["fill_approval_request"] = {
        "created": datetime.now().isoformat(timespec="seconds"), "orders": deviating,
        "without_approval": {k: base[k] for k in keys}, "with_approval": {k: found[k] for k in keys},
        "plan": [{"order": p.order_no, "vessel": p.vessel["code"], "batch_kg": p.kg,
                  "start": (PLAN_BASE_TIME + timedelta(minutes=p.start)).strftime("%Y-%m-%dT%H:%M")} for p in best],
    }
    return placements


def _replan(full: bool = False, use_solver: bool = True, seed: Optional[list] = None) -> None:
    """Re-plan every order into vessels.

    Locked batches (fixed plan, moved by hand, or started in production) stay where they are
    and count toward their order's quantity; all other batches are rebuilt from scratch, so
    adding, editing or deleting an order (or vessels / downtimes) reorganises the Gantt chart.
    """
    global current_batches
    _allocate_stock()  # keeps to_dye_kg in step with the order quantities
    if not current_vessels:
        current_batches = [b for b in current_batches if _is_pinned(b)]
        _ensure_batch_uids()
        return

    order_nos = {o["order_no"] for o in current_orders}
    vessel_codes = {v["code"] for v in current_vessels}
    pinned = [
        b for b in current_batches
        if _is_production_locked(b)  # started production is never dropped by the planner
        or (_is_pinned(b) and b.get("order") in order_nos and b.get("vessel") in vessel_codes)
    ]
    published = [b for b in current_batches if not _is_pinned(b)]
    problem, issues = _build_problem(pinned, full)
    # seed = an approved proposal, taken over as the plan to keep
    placements = _optimise(problem, published if seed is None else seed, full, use_solver and seed is None)
    if _fill_policy() == "strict":
        current_config.pop("fill_approval_request", None)
    elif use_solver and seed is None:
        placements = _consider_deviation(pinned, full, problem, placements)
    LAST_SOLVER_REPORT["fill_approval_pending"] = bool(current_config.get("fill_approval_request"))
    paused = sorted(_occupancy(pinned)[1])
    LAST_SOLVER_REPORT["disruptions"] = {"vessels_paused_without_restart_time": paused}
    spare = list(published)  # an unchanged batch keeps its identity

    next_id = max([b["id"] for b in current_batches], default=0) + 1
    new_batches: List[Dict[str, Any]] = []
    for job in problem.jobs:
        o, no = job.order, job.order["order_no"]
        mine = sorted((p for p in placements if p.order_no == no), key=lambda p: (p.start, p.vessel["code"]))
        batch_no = max([b.get("batch_no", 0) for b in pinned if b["order"] == no], default=0)
        fills = [round(p.kg / p.vessel["max_cap"] * 100, 2) for p in mine]
        spread = round(cps.order_spread(job, mine), 4)
        unscheduled = round(job.remaining - sum(p.kg for p in mine), 2)
        extra_kg, reason = issues.get(no, (0, None))
        o["split"] = {
            "batches": len(mine), "fill_pcts": fills, "fill_spread_pct": spread,
            "within_tolerance": spread <= problem.max_fill_diff_pct + 0.011,
            "late_min": max(0, max((p.start + p.duration for p in mine), default=0) - job.due_min)
            if job.due_min is not None and mine else 0,
            "notes": [] if spread <= problem.max_fill_diff_pct + 0.011 else [
                f"fill difference {spread:.2f} pp exceeds the preferred {problem.max_fill_diff_pct:g} pp"
                + (f" (approved by {o['fill_approval']['approved_by']})" if o.get("fill_approval") else "")],
            "unscheduled_kg": round(max(0.0, unscheduled) + extra_kg, 2),
        }
        if unscheduled > 0:
            o["split"]["issue"] = (
                f"{unscheduled:g} kg cannot be loaded within the min/max capacity of any "
                f"{'compatible ' if len(job.vessels) < len(current_vessels) else ''}vessel combination"
                + (f" ({', '.join(paused)} paused with no restart time)" if paused else "")
                + (f" within the {job.max_spread:g}-point fill difference" if job.max_spread is not None else ""))
        elif reason:
            o["split"]["issue"] = reason
        for p, fill in zip(mine, fills):
            v = p.vessel
            batch_no += 1
            same = min((x for x in spare if x["order"] == no and x["vessel"] == v["code"]
                        and abs(x.get("batch_kg", 0) - p.kg) < 0.01),
                       key=lambda x: abs(x["start_minutes"] - p.start), default=None)
            if same is not None:
                spare.remove(same)
            b = {
                "id": same["id"] if same else next_id,
                # permanent identity; a batch moved to another vessel gets a new one, so a
                # screen that hasn't reloaded cannot START it against the wrong vessel
                "uid": (same or {}).get("uid") or uuid.uuid4().hex,
                "order": no,
                "shade": o["shade"],
                "batch_no": batch_no,
                "plan": "New",
                "vessel": v["code"],
                "min_cap": v["min_cap"],
                "max_cap": v["max_cap"],
                "batch_kg": p.kg,
                "fill_pct": min(100, int(round(p.kg / v["max_cap"] * 100))) if v["max_cap"] else 0,
                "fill_pct_exact": fill,  # 2 decimals, e.g. 92.40 / 92.44
                "wash_before": "-",
                "start_minutes": p.start,
                "duration_minutes": p.duration,
                "is_fixed": False,
            }
            _refresh_batch_times(b)
            next_id += 0 if same else 1
            new_batches.append(b)
    for no, (kg, reason) in issues.items():  # orders with nothing at all to plan
        o = next(o for o in current_orders if o["order_no"] == no)
        if o["split"] is None:
            o["split"] = {"batches": 0, "unscheduled_kg": kg, "issue": reason}

    current_batches = sorted(pinned + new_batches, key=lambda b: (b["start_minutes"], b["vessel"]))
    # washing before each new batch depends on the batch that now precedes it on the vessel
    orders = {o["order_no"]: o for o in current_orders}
    vessels = {v["code"]: v for v in current_vessels}
    new_ids = {b["id"] for b in new_batches}
    last: Dict[str, Dict[str, Any]] = {}
    for b in current_batches:
        prev = last.get(b["vessel"])
        if b["id"] in new_ids and prev is not None and prev["order"] in orders:
            wash = rules_.wash_between(orders[prev["order"]], orders[b["order"]], vessels[b["vessel"]],
                                       problem.rules)
            b["wash_before"] = f"{wash} min"
        last[b["vessel"]] = b
    _ensure_batch_uids()


def _restore_or_initialise() -> None:
    """Server start: use the saved plan as it is; build one only when there is none. A saved
    plan that cannot be read is copied aside before anything is written over it."""
    if _load_state():
        return
    path = Path(STATE_FILE)
    if path.exists():
        kept = path.with_name(f"{path.stem}.unreadable-{datetime.now():%Y%m%d-%H%M%S}.json")
        kept.write_bytes(path.read_bytes())
        print(f"Vessel planning: the unreadable saved plan was kept as {kept.name}")
    reschedule()


_restore_or_initialise()


class StockUpdate(BaseModel):
    material_stock_kg: float


@router.put("/stock")
@router.post("/stock")
@_atomic
def update_stock(payload: StockUpdate):
    if payload.material_stock_kg < 0:
        raise HTTPException(status_code=400, detail="Available stock cannot be negative")
    current_config["material_stock_kg"] = round(float(payload.material_stock_kg), 2)
    _allocate_stock()
    _commit()
    short = sum(1 for o in current_orders if o.get("stock_short"))
    return {
        "message": f"Available stock set to {current_config['material_stock_kg']:g} kg — "
                   f"{short} order(s) without enough stock",
        "material_stock_kg": current_config["material_stock_kg"],
    }


@router.get("/state")
def get_planning_state():
    current_config["fixed_plan_count"] = sum(1 for b in current_batches if b.get("is_fixed"))
    for v in current_vessels:
        fills = [b.get("fill_pct", 0) for b in current_batches if b.get("vessel") == v["code"]]
        v["fill_pct"] = round(sum(fills) / len(fills)) if fills else 0
    total_batches = len(current_batches)
    _allocate_stock()
    total_to_dye = sum(o.get("to_dye_kg", 0.0) for o in current_orders)
    plan_start = _parse_start(current_config.get("vessels_free_from"))

    # Completion time per order = end of its last scheduled batch
    last_end_by_order: Dict[str, int] = {}
    count_by_order: Dict[str, int] = {}
    for b in current_batches:
        end_min = b.get("start_minutes", 0) + b.get("duration_minutes", 0)
        key = b.get("order")
        last_end_by_order[key] = max(last_end_by_order.get(key, 0), end_min)
        count_by_order[key] = count_by_order.get(key, 0) + 1

    orders_to_dye = 0
    orders_late = 0
    already_overdue = 0
    for o in current_orders:
        if o.get("to_dye_kg", 0) > 0:
            orders_to_dye += 1
        if o["order_no"] in last_end_by_order:
            done = PLAN_BASE_TIME + timedelta(minutes=last_end_by_order[o["order_no"]])
            o["completes"] = _fmt_plan_time(done)
            o["batches_count"] = count_by_order[o["order_no"]]
        else:
            done = None
            o["batches_count"] = 0
        due = _parse_due(o.get("due_date"))
        o["due_iso"] = due.strftime("%Y-%m-%d") if due else None
        if due is None:
            continue
        due_end = due + timedelta(days=1)  # due any time on the due date
        if due_end <= plan_start:
            already_overdue += 1
        if done is not None and done > due_end:
            orders_late += 1

    # Calculate average vessel fill
    avg_fill = (
        round(sum(b.get("fill_pct", 0) for b in current_batches) / total_batches)
        if total_batches > 0 else 0
    )

    kpis = {
        "orders_to_dye": orders_to_dye,
        "batches": total_batches,
        "total_to_dye_kg": f"{int(round(total_to_dye)):,}",
        "orders_late": orders_late,
        "already_overdue": already_overdue,
        "avg_vessel_fill": f"{avg_fill}%"
    }
    new_batches = [b for b in current_batches if not b.get("is_fixed", False)]

    return {
        "config": current_config,
        "plan_start": PLAN_BASE_TIME.strftime("%Y-%m-%dT%H:%M"),  # day 0 of start_minutes
        "server_now": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "kpis": kpis,
        "orders": current_orders,
        "vessels": current_vessels,
        "batches": current_batches,
        "breakdowns": current_breakdowns,
        "schedule_effectiveness": SCHEDULE_EFFECTIVENESS,
        "proposed_summary": {
            "new_batches": len(new_batches),
            "total_orders": len({b.get("order") for b in new_batches}),
            "fixed_count": current_config["fixed_plan_count"]
        }
    }

# ============================================================================
# ORDER CRUD ENDPOINTS
# ============================================================================
@router.post("/order")
@_atomic
def add_order(payload: OrderCreate):
    order_no = " ".join(payload.order_no.split()).upper()  # normalised form, used only for the duplicate check
    if not order_no or not payload.shade.strip():
        raise HTTPException(status_code=400, detail="Order no and shade are required")
    if payload.order_qty <= 0 or payload.stock_qty < 0:
        raise HTTPException(status_code=400, detail="Order qty must be > 0 and stock cannot be negative")
    if any(str(o["order_no"]).upper() == order_no for o in current_orders):
        raise HTTPException(status_code=409, detail=f"Order {order_no} already exists")
    due_date = _normalise_due((payload.due_date or "").strip() or (
        datetime.now() + timedelta(days=int(current_config.get("default_due_days", 7)))).strftime("%d/%m/%Y"))
    new_id = max([o["id"] for o in current_orders], default=0) + 1
    to_dye = float(payload.order_qty)  # material comes from the shared stock pool
    new_order = {
        "id": new_id,
        "order_no": " ".join(payload.order_no.split()),  # keep "Order 11" as typed (no forced upper-case)
        "shade": payload.shade.strip().upper(),
        "order_qty": payload.order_qty,
        "stock_qty": payload.stock_qty,
        "mins_per_batch": payload.mins_per_batch,
        "due_date": due_date,
        "priority": payload.priority,
        "wash_mins": payload.wash_mins,
        "already_fixed_kg": 0.0,
        "to_dye_kg": to_dye,
        "batches_count": 0,
        "completes": "-"
    }
    current_orders.append(new_order)
    reschedule()
    planned = sum(1 for b in current_batches if b.get("order") == new_order["order_no"])
    return {
        "message": f"{new_order['order_no']} added and scheduled in {planned} batch(es)",
        "order": new_order,
    }

@router.put("/order/{order_id}")
@router.post("/order/{order_id}")
@_atomic
def update_order(order_id: int, payload: OrderUpdate):
    order = next((o for o in current_orders if o["id"] == order_id), None)
    if not order:
        order = next((o for o in current_orders if str(o["order_no"]).upper() == str(order_id).upper()), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    old_order_no = order["order_no"]
    if payload.order_no is not None and payload.order_no.strip():
        new_no = " ".join(payload.order_no.split()).upper()
        if new_no != str(old_order_no).upper() and any(
            str(o["order_no"]).upper() == new_no for o in current_orders if o is not order
        ):
            raise HTTPException(status_code=409, detail=f"Order {new_no} already exists")
    new_qty = payload.order_qty if payload.order_qty is not None else order["order_qty"]
    new_stock = payload.stock_qty if payload.stock_qty is not None else order["stock_qty"]
    if new_qty <= 0 or new_stock < 0:
        raise HTTPException(status_code=400, detail="Order qty must be > 0 and stock cannot be negative")
    new_due = _normalise_due(payload.due_date) if payload.due_date is not None else None

    # Started batches of this order are production: their shade and kg are fixed
    started = _locked_in(current_batches, order=old_order_no)
    if started:
        started_kg = round(sum(float(b.get("batch_kg", 0) or 0) for b in started), 2)
        if payload.shade is not None and payload.shade.strip() \
                and payload.shade.strip().upper() != str(order.get("shade", "")).upper():
            raise HTTPException(status_code=409, detail=(
                f"{old_order_no} has {len(started)} batch(es) in production; its shade cannot be changed."))
        if float(new_qty) + 1e-6 < started_kg:
            raise HTTPException(status_code=409, detail=(
                f"{old_order_no} already has {started_kg:g} kg in production; "
                f"the order quantity cannot be set below that."))

    if payload.order_no is not None and payload.order_no.strip():
        order["order_no"] = " ".join(payload.order_no.split())
    if payload.shade is not None and payload.shade.strip():
        order["shade"] = payload.shade.strip().upper()
    if payload.order_qty is not None:
        order["order_qty"] = float(payload.order_qty)
    if payload.stock_qty is not None:
        order["stock_qty"] = float(payload.stock_qty)
    if payload.mins_per_batch is not None:
        order["mins_per_batch"] = int(payload.mins_per_batch)
    if new_due is not None:
        order["due_date"] = new_due
    if payload.priority is not None:
        order["priority"] = int(payload.priority)
    if payload.wash_mins is not None:
        order["wash_mins"] = int(payload.wash_mins)

    order["to_dye_kg"] = float(order["order_qty"])  # material comes from the shared stock pool

    # Synchronize batches for this order
    for b in current_batches:
        if b.get("order") == old_order_no:
            b["order"] = order["order_no"]
            b["shade"] = order["shade"]

    reschedule()
    return {"message": f"{order['order_no']} updated and schedule reorganised", "order": order}

@router.delete("/order/{order_id}")
@_atomic
def delete_order(order_id: int):
    global current_orders, current_batches
    order = next((o for o in current_orders if o["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    started = _locked_in(current_batches, order=order["order_no"])
    if started:
        raise HTTPException(status_code=409, detail=(
            f"{order['order_no']} has {len(started)} batch(es) that started production "
            f"and cannot be deleted."))

    current_orders = [o for o in current_orders if o["id"] != order["id"]]
    # Drop all of the order's batches (fixed ones too: the order no longer exists), then
    # re-plan so the remaining orders move up into the freed vessel time
    current_batches = [b for b in current_batches if b.get("order") != order["order_no"]]
    reschedule()
    return {"message": f"{order['order_no']} deleted and schedule reorganised"}

# ============================================================================
# VESSEL CRUD ENDPOINTS
# ============================================================================
@router.post("/vessel")
@_atomic
def add_vessel(payload: VesselCreate):
    code = payload.code.strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="Vessel code is required")
    if _vessel_by_code(code):
        raise HTTPException(status_code=409, detail=f"Vessel {code} already exists")
    _validate_caps(payload.min_cap, payload.max_cap)
    new_id = max([v["id"] for v in current_vessels], default=0) + 1
    new_vessel = {
        "id": new_id,
        "code": code,
        "min_cap": payload.min_cap,
        "max_cap": payload.max_cap,
        "fill_pct": 0
    }
    current_vessels.append(new_vessel)
    reschedule()
    return {"message": f"Vessel {code} added and schedule reorganised", "vessel": new_vessel}

@router.put("/vessel/{vessel_id}")
@router.post("/vessel/{vessel_id}")
@_atomic
def update_vessel(vessel_id: int, payload: VesselUpdate):
    vessel = next((v for v in current_vessels if v["id"] == vessel_id), None)
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")

    old_code = vessel["code"]
    if payload.code is not None and payload.code.strip():
        clash = _vessel_by_code(payload.code)
        if clash is not None and clash is not vessel:
            raise HTTPException(status_code=409, detail=f"Vessel {payload.code.strip().upper()} already exists")
    _validate_caps(
        payload.min_cap if payload.min_cap is not None else vessel["min_cap"],
        payload.max_cap if payload.max_cap is not None else vessel["max_cap"],
    )
    started = _locked_in(current_batches, vessel=old_code)
    if started:
        if payload.code is not None and payload.code.strip() and payload.code.strip().upper() != old_code:
            raise HTTPException(status_code=409, detail=(
                f"Vessel {old_code} has batch(es) in production; it cannot be renamed."))
        active = [b for b in started if production_status(b) != "COMPLETED"]
        if payload.max_cap is not None and any(float(b.get("batch_kg", 0)) > payload.max_cap + 1e-6 for b in active):
            raise HTTPException(status_code=409, detail=(
                f"Vessel {old_code} has a running/paused batch heavier than {payload.max_cap:g} kg; "
                f"max capacity cannot be reduced below it."))
    if payload.code is not None and payload.code.strip():
        vessel["code"] = payload.code.strip().upper()
    if payload.min_cap is not None:
        vessel["min_cap"] = float(payload.min_cap)
    if payload.max_cap is not None:
        vessel["max_cap"] = float(payload.max_cap)

    # Synchronize batches for this vessel so min_cap, max_cap, and fill_pct are updated
    for b in current_batches:
        if b.get("vessel") == old_code:
            b["vessel"] = vessel["code"]
            b["min_cap"] = vessel["min_cap"]
            b["max_cap"] = vessel["max_cap"]
            if vessel["max_cap"] > 0:
                b["fill_pct"] = min(100, int(round((b.get("batch_kg", 0) / vessel["max_cap"]) * 100)))
            # A hand-moved batch that no longer fits the vessel goes back to the scheduler
            if b.get("moved_by_hand") and not b.get("is_fixed") and b.get("batch_kg", 0) > vessel["max_cap"]:
                b["moved_by_hand"] = False

    reschedule()
    return {"message": f"Vessel {vessel['code']} updated and schedule reorganised", "vessel": vessel}

@router.delete("/vessel/{vessel_id}")
@_atomic
def delete_vessel(vessel_id: int):
    global current_vessels
    vessel = next((v for v in current_vessels if v["id"] == vessel_id), None)
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")
    started = _locked_in(current_batches, vessel=vessel["code"])
    if started:
        raise HTTPException(status_code=409, detail=(
            f"Vessel {vessel['code']} has {len(started)} batch(es) that started production "
            f"and cannot be deleted."))

    fixed = sum(1 for b in current_batches if b.get("vessel") == vessel["code"] and b.get("is_fixed"))
    if fixed:
        raise HTTPException(
            status_code=409,
            detail=f"Vessel {vessel['code']} has {fixed} fixed (locked) batch(es) and cannot be deleted."
        )
    current_vessels = [v for v in current_vessels if v["id"] != vessel["id"]]
    # Its unlocked batches are re-planned onto the remaining vessels
    reschedule()
    return {"message": f"Vessel {vessel['code']} deleted and its batches re-planned"}

# ============================================================================
# DOWNTIME CRUD ENDPOINTS
# ============================================================================
@router.post("/downtime")
@_atomic
def add_downtime(payload: DowntimeCreate):
    try:
        start = datetime.fromisoformat(payload.start_time.strip())
        end = datetime.fromisoformat(payload.end_time.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Start and end time must look like 2026-10-28T08:00")
    if end <= start:
        raise HTTPException(status_code=400, detail="End time must be after start time")
    vessel_code = (payload.vessel or "").strip().upper()
    if vessel_code and not _vessel_by_code(vessel_code):
        raise HTTPException(status_code=404, detail=f"Vessel {vessel_code} not found")
    # max+1 (not len+1) so ids stay unique after a downtime is deleted
    new_id = max([d["id"] for d in current_breakdowns], default=0) + 1
    dt_entry = {
        "id": new_id,
        "vessel": vessel_code or "ALL VESSELS",
        "start_time": payload.start_time,
        "end_time": payload.end_time,
        "reason": payload.reason
    }
    current_breakdowns.append(dt_entry)
    reschedule()
    return {"message": "Downtime entered and schedule reorganised around it", "downtime": dt_entry}

@router.delete("/downtime/{downtime_id}")
@_atomic
def delete_downtime(downtime_id: int):
    global current_breakdowns
    current_breakdowns = [d for d in current_breakdowns if d["id"] != downtime_id]
    reschedule()
    return {"message": "Downtime removed and schedule reorganised"}

# ============================================================================
# SCHEDULE PLANNING ENDPOINTS
# ============================================================================
def _validate_solver_settings(updates: Dict[str, Any]) -> None:
    def bad(msg):
        raise HTTPException(status_code=400, detail=msg)
    if "optimizer" in updates and updates["optimizer"] not in ("hybrid", "greedy"):
        bad('Optimizer must be "hybrid" or "greedy"')
    for key, low, high, kind in (("solver_time_limit_s", 0.1, 120, float), ("solver_workers", 1, 32, int)):
        if key in updates:
            try:
                updates[key] = kind(updates[key])
            except (TypeError, ValueError):
                bad(f"{key} must be a number")
            if not low <= updates[key] <= high:
                bad(f"{key} must be between {low} and {high}")
    if "working_hours" in updates:
        try:
            updates["working_hours"] = rules_.validate_working_hours(updates["working_hours"])
        except (TypeError, ValueError, KeyError, AttributeError):
            bad('Working hours must look like {"start": "06:00", "end": "22:00"}')
    if "cleaning_rules" in updates:
        value = updates["cleaning_rules"] or {}
        if not isinstance(value, dict) or set(value) - {"zero_wash_same_order", "zero_wash_same_shade"}:
            bad("Cleaning rules may only set zero_wash_same_order and zero_wash_same_shade")
        updates["cleaning_rules"] = {k: bool(v) for k, v in value.items()}
    if "fill_policy" in updates:
        if updates["fill_policy"] not in ("strict", "flexible"):
            bad('Fill policy must be "strict" or "flexible"')
        updates["strict_fill_tolerance"] = updates["fill_policy"] == "strict"
    elif "strict_fill_tolerance" in updates:
        updates["fill_policy"] = "strict" if updates["strict_fill_tolerance"] else "flexible"
    if "resources" in updates:
        try:
            updates["resources"] = res.validate_config(updates["resources"])
            for r in updates["resources"]:
                for u in r["unavailable"]:
                    datetime.fromisoformat(u["start"]), datetime.fromisoformat(u["end"])
        except ValueError as exc:
            bad(str(exc))
    if "material_limits" in updates:
        value = updates["material_limits"] or {}
        try:
            checked = {}
            for shade, v in value.items():
                kg, since = v.get("available_kg"), v.get("available_from")
                if kg is not None and float(kg) < 0:
                    raise ValueError
                if since:
                    datetime.fromisoformat(str(since))
                checked[str(shade).strip().upper()] = {"available_kg": None if kg is None else float(kg),
                                                       "available_from": since or None}
            updates["material_limits"] = checked
        except (TypeError, ValueError, AttributeError):
            bad('Material limits must look like {"NAVY": {"available_kg": 500, "available_from": "2026-12-09T06:00"}}')
    if "default_due_days" in updates:
        try:
            updates["default_due_days"] = int(updates["default_due_days"])
        except (TypeError, ValueError):
            bad("default_due_days must be a number")
        if not 0 <= updates["default_due_days"] <= 365:
            bad("default_due_days must be between 0 and 365")
    for key in ("enforce_material_stock", "reschedule_on_production_events"):
        if key in updates:
            updates[key] = bool(updates[key])
    for key, low, high, kind in (("stable_window_hours", 0, 168, float), ("overrun_allowance_min", 0, 1440, int),
                                 ("rolling_window_batches", 6, 24, int)):
        if key in updates:
            try:
                updates[key] = kind(updates[key])
            except (TypeError, ValueError):
                bad(f"{key} must be a number")
            if not low <= updates[key] <= high:
                bad(f"{key} must be between {low} and {high}")


class ReprocessRequest(BaseModel):
    authorized_by: str
    reason: str


@router.post("/reschedule")
@_atomic
def reschedule_now():
    """Rearrange unstarted batches around the current production situation (local first)."""
    reschedule()
    return {"message": "Schedule rearranged", "report": LAST_SOLVER_REPORT}


@_atomic
def _event_replan():
    reschedule(use_solver=False)  # quick: a START / STOP click must not wait for the solver


def on_production_event() -> None:
    """Called by tracking after START / STOP / RESTART / COMPLETE (off unless configured)."""
    if not current_config.get("reschedule_on_production_events"):
        return
    try:
        _event_replan()
    except Exception as exc:  # the production record is already saved; keep the old plan
        print(f"Vessel planning: could not reschedule after a production event ({exc})")


@router.post("/batch/{uid}/reprocess")
@_atomic
def reprocess_batch(uid: str, payload: ReprocessRequest):
    """Supervisor-authorised quality failure: the finished batch stays as history and its
    quantity is planned again."""
    batch = find_batch_by_uid(uid)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found in the plan")
    if production_status(batch) != "COMPLETED":
        raise HTTPException(status_code=409, detail="Only a completed batch can be sent for reprocessing. "
                                                    "Complete (unload) an interrupted batch first.")
    if batch.get("reprocess"):
        raise HTTPException(status_code=409, detail="This batch is already marked for reprocessing")
    if not payload.authorized_by.strip() or not payload.reason.strip():
        raise HTTPException(status_code=400, detail="Reprocessing needs the supervisor's name and a reason")
    batch["reprocess"] = {"authorized_by": payload.authorized_by.strip(), "reason": payload.reason.strip(),
                          "at": datetime.now().isoformat(timespec="seconds")}
    reschedule()
    return {"message": f"{batch['batch_kg']:g} kg of {batch['order']} planned again", "batch": batch}


class FillApproval(BaseModel):
    approved_by: str


@router.get("/fill-approvals")
def fill_approvals():
    """The filling policy, any plan waiting for approval and the approvals given."""
    request = current_config.get("fill_approval_request")
    return {
        "policy": _fill_policy(),
        "tolerance_pct": current_config.get("max_fill_diff_pct", DEFAULT_MAX_FILL_DIFF_PCT),
        "pending": {k: v for k, v in request.items() if k != "plan"} if request else None,
        "approved": [dict(o["fill_approval"], order=o["order_no"]) for o in current_orders if o.get("fill_approval")],
    }


def _pending_request() -> Dict[str, Any]:
    request = current_config.get("fill_approval_request")
    if not request or _fill_policy() == "strict":
        raise HTTPException(status_code=404, detail="No filling deviation is waiting for approval")
    return request


@router.post("/fill-approvals/approve")
@_atomic
def approve_fill_deviation(payload: FillApproval):
    request = _pending_request()
    if not payload.approved_by.strip():
        raise HTTPException(status_code=400, detail="Approval needs the approver's name")
    orders = {o["order_no"]: o for o in current_orders}
    for item in request["orders"]:
        o = orders.get(item["order"])
        if o is None or abs(o.get("order_qty", 0) - item["order_qty"]) > 0.01:
            raise HTTPException(status_code=409, detail="The orders changed since this was proposed; build again")
    for item in request["orders"]:
        orders[item["order"]]["fill_approval"] = {
            "max_pct": round(item["fill_difference_pct"] + 0.01, 2), "order_qty": item["order_qty"],
            "approved_by": payload.approved_by.strip(), "at": datetime.now().isoformat(timespec="seconds")}
    seed = [{"order": p["order"], "vessel": p["vessel"], "batch_kg": p["batch_kg"],
             "start_minutes": _minutes_from_base(p["start"])} for p in request["plan"]]
    current_config.pop("fill_approval_request", None)
    reschedule(seed=seed)
    return {"message": "Approved and published", "orders": [i["order"] for i in request["orders"]]}


@router.post("/fill-approvals/reject")
@_atomic
def reject_fill_deviation():
    request = _pending_request()
    for o in current_orders:
        if any(i["order"] == o["order_no"] for i in request["orders"]):
            o["fill_declined_qty"] = o.get("order_qty")
    current_config.pop("fill_approval_request", None)
    _commit()
    return {"message": "Rejected; the plan within the fill tolerance stays published"}


@router.get("/evaluation")
def evaluate_schedulers():
    """Read-only comparison of the basic greedy (EDD) scheduler and the hybrid optimiser on the
    same current inputs. Nothing is published or saved."""
    with plan_lock:
        _sync_execution_status()
        snapshot = _snapshot()
        try:
            pinned = [b for b in current_batches if _is_pinned(b)]
            published = [dict(b) for b in current_batches if not _is_pinned(b)]
            problem, _ = _build_problem(pinned, full=True)
        finally:
            _restore(snapshot)  # building the inputs annotates batches and orders
    started = time.perf_counter()
    greedy = _greedy_plan(problem)
    greedy_s = time.perf_counter() - started
    try:
        result, solver = rolling.optimise(
            problem, greedy, time_limit_s=float(current_config.get("solver_time_limit_s", 5.0)),
            workers=int(current_config.get("solver_workers", 8)))
    except Exception as exc:
        result, solver = None, {"status": "ERROR", "error": str(exc)[:200]}
    base = cps.evaluate(problem, greedy)
    hybrid = greedy
    if result is not None and not cps.validate(problem, result):
        found = cps.evaluate(problem, result)
        if cps.score_key(found) < cps.score_key(base) and cps.not_worse_delivery(found, base):
            hybrid = result
    gaps = {k: solver[k].get("gap") for k in ("stage1", "stage2") if isinstance(solver.get(k), dict)}
    return {
        "basic": dict(schedule_evaluation.measure(problem, greedy, published),
                      execution_seconds=round(greedy_s, 3)),
        "hybrid": dict(schedule_evaluation.measure(problem, hybrid, published),
                       execution_seconds=round(time.perf_counter() - started, 3)),
        "solver": {"status": solver.get("status"), "mode": solver.get("mode"), "optimality_gap": gaps or None,
                   "improved_on_basic": hybrid is not greedy},
    }


@router.get("/solver-report")
def solver_report():
    """How the current plan was produced: solver status, gap, time and measured metrics."""
    return LAST_SOLVER_REPORT


@router.post("/build")
@_atomic
def build_schedule(config_updates: Optional[Dict[str, Any]] = None):
    if config_updates:
        # Only accept known settings; don't let arbitrary keys (e.g. fixed_plan_count) be overwritten
        updates = {k: v for k, v in config_updates.items() if k in CONFIG_KEYS}
        if "max_fill_diff_pct" in updates:
            try:
                updates["max_fill_diff_pct"] = float(updates["max_fill_diff_pct"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Fill difference tolerance must be a number")
            if not 0 <= updates["max_fill_diff_pct"] <= 100:
                raise HTTPException(status_code=400, detail="Fill difference tolerance must be 0-100 percentage points")
        if "strict_fill_tolerance" in updates:
            updates["strict_fill_tolerance"] = bool(updates["strict_fill_tolerance"])
        _validate_solver_settings(updates)
        if "vessels_free_from" in updates:
            try:
                start = datetime.fromisoformat(str(updates["vessels_free_from"]).strip())
            except ValueError:
                raise HTTPException(status_code=400, detail="Vessels free from must be a valid date and time")
            updates["vessels_free_from"] = start.strftime("%Y-%m-%dT%H:%M")
            # The Gantt starts at midnight of the day vessels become free
            _set_plan_base(start.replace(hour=0, minute=0, second=0, microsecond=0))
        current_config.update(updates)

    reschedule(full=True)  # an explicit Build re-optimises everything that isn't locked

    return {
        "message": f"Schedule rebuilt: {len(current_batches)} batch(es)",
        "total_batches": len(current_batches)
    }

# ============================================================================
# CALENDAR EXPORT (.ics) — import into Google Calendar, Outlook or Apple Calendar
# ============================================================================
def _ics_escape(text: Any) -> str:
    return (str(text).replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def _ics_fold(line: str) -> List[str]:
    # RFC 5545: lines longer than 75 octets are folded with a leading space
    out = []
    while len(line.encode("utf-8")) > 75:
        cut = 74
        while len(line[:cut].encode("utf-8")) > 74:
            cut -= 1
        out.append(line[:cut])
        line = " " + line[cut:]
    out.append(line)
    return out


@router.get("/calendar.ics")
def export_calendar():
    """Batches as timed events, order due dates as all-day events, plus downtimes.

    Times are written as local 'floating' times, so Google Calendar shows them at the same
    clock time as the Gantt chart, in whatever time zone the calendar uses.
    """
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    fmt = "%Y%m%dT%H%M%S"
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Prime AI//Vessel Planning//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:Vessel Planning",
    ]

    def event(uid, summary, description, start_line, end_line):
        lines.extend([
            "BEGIN:VEVENT", f"UID:{uid}@vessel-planning", f"DTSTAMP:{stamp}",
            start_line, end_line,
            f"SUMMARY:{_ics_escape(summary)}", f"DESCRIPTION:{_ics_escape(description)}",
            "END:VEVENT",
        ])

    for b in sorted(current_batches, key=lambda x: x.get("start_minutes", 0)):
        start = PLAN_BASE_TIME + timedelta(minutes=b.get("start_minutes", 0))
        end = start + timedelta(minutes=b.get("duration_minutes", 0))
        event(
            f"batch-{b['id']}-{start.strftime(fmt)}",
            f"{b['order']} #{b.get('batch_no', '')} on {b['vessel']} ({b.get('batch_kg')} kg)",
            f"Shade: {b.get('shade', '')}\nVessel: {b['vessel']}\nBatch: {b.get('batch_kg')} kg, "
            f"fill {b.get('fill_pct')}%\nPlan: {b.get('plan', '')}",
            f"DTSTART:{start.strftime(fmt)}", f"DTEND:{end.strftime(fmt)}",
        )
    for o in current_orders:
        due = _parse_due(o.get("due_date"))
        if not due:
            continue
        event(
            f"due-{o['id']}-{due.strftime('%Y%m%d')}",
            f"DUE: {o['order_no']} ({o.get('shade', '')})",
            f"Order qty {o.get('order_qty')} kg, to dye {o.get('to_dye_kg')} kg\n"
            f"Priority {o.get('priority')}\nPlanned completion: {o.get('completes', '-')}",
            f"DTSTART;VALUE=DATE:{due.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(due + timedelta(days=1)).strftime('%Y%m%d')}",
        )
    for d in current_breakdowns:
        try:
            s = datetime.fromisoformat(str(d["start_time"]).strip())
            e = datetime.fromisoformat(str(d["end_time"]).strip())
        except (ValueError, TypeError):
            continue
        event(
            f"downtime-{d['id']}", f"DOWNTIME: {d.get('vessel')} - {d.get('reason', '')}",
            f"Vessel: {d.get('vessel')}\nReason: {d.get('reason', '')}",
            f"DTSTART:{s.strftime(fmt)}", f"DTEND:{e.strftime(fmt)}",
        )
    lines.append("END:VCALENDAR")

    body = "\r\n".join(part for line in lines for part in _ics_fold(line)) + "\r\n"
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="vessel-planning.ics"'},
    )


@router.post("/save")
@_atomic
def save_plan():
    for b in current_batches:
        b["plan"] = "Fixed"
        b["is_fixed"] = True
    current_config["fixed_plan_count"] = len(current_batches)
    _commit()
    return {
        "message": "Proposed plan successfully fixed and saved into locked state.",
        "fixed_count": current_config["fixed_plan_count"]
    }

@router.post("/reset")
@_atomic
def reset_schedule():
    """Reset to the sample plan - refused once any batch has started production, because
    that would disconnect the recorded production history from the plan."""
    started = [b for b in current_batches if _is_production_locked(b)]
    recorded = {}
    if _execution_status_provider is not None:
        try:
            recorded = _execution_status_provider() or {}
        except Exception:
            recorded = {}
    if started or recorded:
        raise HTTPException(status_code=409, detail=(
            f"Reset refused: {max(len(started), len(recorded))} batch(es) have production records. "
            f"Resetting would disconnect them from the plan."))
    _reset_state()
    return {"message": "State reset to default"}


def _reset_state() -> None:
    """Unconditional reset (tests and first start only)."""
    global current_vessels, current_orders, current_batches, current_breakdowns, current_config
    current_vessels = deepcopy(VESSELS_DATA)
    current_orders, current_batches = _initial_orders_and_batches()
    current_breakdowns = deepcopy(BREAKDOWNS_AND_HOLIDAYS)
    current_config = _default_config()
    global PLAN_BASE_TIME
    PLAN_BASE_TIME = _parse_start(current_config["vessels_free_from"]).replace(hour=0, minute=0)
    reschedule(full=True)

# ============================================================================
# MANUAL MOVES (Gantt drag and drop)
# ============================================================================
def _movable_batch(batch_id: int, uid: Optional[str] = None) -> Dict[str, Any]:
    batch = next((b for b in current_batches if b["id"] == batch_id), None)
    if not batch or (uid and batch.get("uid") != uid):
        raise HTTPException(status_code=404, detail="Batch not found - the plan changed, reload the page")
    if _is_production_locked(batch):
        raise _lock_error(batch, "moved")
    if batch.get("is_fixed"):
        raise HTTPException(status_code=400, detail="Fixed plan batches cannot be moved")
    return batch


def _tracked_statuses() -> Dict[str, str]:
    """Production locks straight from the tracking database. Unlike the display sync this
    fails closed: if it cannot be read, nothing is moved."""
    if _execution_status_provider is None:
        return {}
    try:
        return _execution_status_provider() or {}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Cannot move: production tracking cannot be read ({exc})")


def _move_context(batch: Dict[str, Any], keep_source: bool = False) -> tuple:
    """Planning inputs as they apply to everything except the batch being moved (a partial
    transfer leaves the source where it is). Works on a copy, because building them annotates
    orders and batches."""
    order = next((o for o in current_orders if o["order_no"] == batch["order"]), None)
    if order is None:
        raise HTTPException(status_code=400, detail=f"{batch['order']} no longer exists")
    snap = _snapshot()
    try:
        pinned = [b for b in current_batches
                  if (keep_source if b.get("uid") == batch.get("uid") else _is_pinned(b))]
        problem, _ = _build_problem(pinned, full=True)
        unknown_restart = _occupancy(pinned)[1]
    finally:
        _restore(snap)
    order = next(o for o in current_orders if o["order_no"] == batch["order"])
    return order, problem, unknown_restart


def _vessel_refusal(order, vessel, kg, problem, unknown_restart) -> Optional[str]:
    """Why this quantity can never go on this vessel, or None (filling is judged separately)."""
    code = vessel["code"]
    if kg > float(vessel["max_cap"]) + 1e-6:
        return f"{kg:g} kg is more than {code} holds ({vessel['max_cap']:g} kg)"
    if kg < float(vessel.get("min_cap", 0) or 0) - 1e-6:
        return f"{kg:g} kg is below {code}'s minimum ({vessel['min_cap']:g} kg)"
    if not rules_.compatible(order, vessel):
        return f"{code} is not compatible with shade {order.get('shade')}"
    if code in unknown_restart:
        return f"{code} is paused with no restart time"
    if not res.fits_at_all(problem.resources, code):
        return f"{code} needs more operators or utilities than are available"
    working = current_config.get("working_hours")
    if working:
        s, e = (int(x.split(":")[0]) * 60 + int(x.split(":")[1]) for x in (working["start"], working["end"]))
        if rules_.batch_duration(order, vessel) > (e - s) % 1440:
            return f"the batch does not fit in one working day on {code}"
    return None


def _fill_tolerance(order) -> float:
    tolerance = float(current_config.get("max_fill_diff_pct", DEFAULT_MAX_FILL_DIFF_PCT) or 0)
    approval = order.get("fill_approval") or {}
    if _fill_policy() != "strict" and abs(approval.get("order_qty", -1) - order.get("order_qty", 0)) < 0.01:
        tolerance = max(tolerance, approval["max_pct"])
    return tolerance


def _fill_check(batch, order, vessel):
    """Returns check(kg moved) -> why the order's filling would be too uneven, or None."""
    caps = {v["code"]: float(v["max_cap"]) for v in current_vessels}
    total, source = float(batch["batch_kg"]), caps.get(batch["vessel"])
    others = [b["batch_kg"] / caps[b["vessel"]] * 100 for b in current_batches
              if b["order"] == batch["order"] and b.get("uid") != batch.get("uid")
              and caps.get(b["vessel"]) and not b.get("reprocess")]
    now = cps.spread_of(others + [total / source * 100]) if source else 0
    allowed = max(_fill_tolerance(order), now)

    def check(kg: float) -> Optional[str]:
        fills = others + [kg / float(vessel["max_cap"]) * 100]
        if total - kg > 0.005 and source:
            fills.append((total - kg) / source * 100)
        spread = cps.spread_of(fills)
        if len(fills) > 1 and spread > allowed + 0.011:
            return (f"{order['order_no']}'s batches would differ in filling by {spread:.1f} points "
                    f"(limit {_fill_tolerance(order):g})")
        return None
    return check


def _transfer_range(batch, order, vessel, problem, unknown_restart) -> Optional[Dict[str, float]]:
    """Whole kilograms that may be transferred to another vessel, or None. Strict filling only
    offers quantities within tolerance; flexible offers any that fits, preferring those."""
    source = _vessel_by_code(batch["vessel"])
    if vessel["code"] == batch["vessel"] or source is None:
        return None
    total = float(batch["batch_kg"])
    low = max(1, math.ceil(float(vessel.get("min_cap", 0) or 0) - 1e-6))
    high = math.floor(min(float(vessel["max_cap"]),
                          total - max(1.0, float(source.get("min_cap", 0) or 0))) + 1e-6)
    if high < low or _vessel_refusal(order, vessel, high, problem, unknown_restart):
        return None
    check = _fill_check(batch, order, vessel)
    even = [kg for kg in range(low, high + 1) if check(kg) is None]
    if _fill_policy() == "strict":
        if not even:
            return None
        low, high = even[0], even[-1]
    out = {"min": low, "max": high, "suggested": even[-1] if even else high}
    if even:
        out["balanced_min"], out["balanced_max"] = even[0], even[-1]
    return out


def _check_move(payload: MoveBatchRequest) -> Dict[str, Any]:
    """Validate a manual move or transfer and work out where it lands. Changes nothing."""
    batch = _movable_batch(payload.batch_id, payload.uid)
    vessel = _vessel_by_code(payload.target_vessel)
    if not vessel:
        raise HTTPException(status_code=404, detail=f"Vessel {payload.target_vessel} not found")
    code, total = vessel["code"], float(batch["batch_kg"])
    kg = total if payload.quantity is None else round(float(payload.quantity), 2)
    if kg <= 0 or kg > total + 0.005:
        raise HTTPException(status_code=400, detail=f"Cannot move: enter between 1 and {total:g} kg")
    partial = total - kg > 0.005
    if partial and code == batch["vessel"]:
        raise HTTPException(status_code=400, detail="Cannot move: part of a batch can only go to another vessel")
    order, problem, unknown_restart = _move_context(batch, keep_source=partial)
    batch = _movable_batch(payload.batch_id, payload.uid)  # the copy-and-restore replaced the objects

    def refuse(reason):
        span = _transfer_range(batch, order, vessel, problem, unknown_restart)
        if span:
            reason += f". {code} can take {span['min']:g} to {span['max']:g} kg (suggested {span['suggested']:g})"
        raise HTTPException(status_code=400, detail=f"Cannot move: {reason}")

    refusal = _vessel_refusal(order, vessel, kg, problem, unknown_restart)
    if refusal:
        refuse(refusal)
    source = _vessel_by_code(batch["vessel"])
    if partial and source and total - kg < float(source.get("min_cap", 0) or 0) - 1e-6:
        refuse(f"{total - kg:g} kg left on {source['code']} is below its minimum ({source['min_cap']:g} kg)")
    warnings = []
    uneven = _fill_check(batch, order, vessel)(kg)
    if uneven:
        if _fill_policy() == "strict":
            refuse(uneven)
        warnings.append(uneven)
    duration = batch["duration_minutes"] if code == batch["vessel"] else rules_.batch_duration(order, vessel)
    orders = {o["order_no"]: o for o in current_orders}

    def wash(first, second):
        return rules_.wash_between(first, second, vessel, problem.rules)

    others = [b for b in current_batches if b["vessel"] == code and b.get("uid") != batch.get("uid")]
    start = payload.target_start_min
    if payload.ref_batch_id is not None:
        ref = next((b for b in others if b["id"] == payload.ref_batch_id), None)
        if ref is None or payload.side not in ("before", "after"):
            raise HTTPException(status_code=404, detail="The plan changed, reload the page")
        start = ref["start_minutes"]
        if payload.side == "after":
            start += ref["duration_minutes"] + wash(orders.get(ref["order"], order), order)
    # movable batches that begin earlier stay ahead: leave room for them and for washing
    anchor = start
    for b in sorted((b for b in others if not _is_pinned(b) and b["start_minutes"] < anchor),
                    key=lambda b: b["start_minutes"]):
        start = max(start, b["start_minutes"] + b["duration_minutes"] + wash(orders.get(b["order"], order), order))

    if start < _now_min() - 1:
        raise HTTPException(status_code=400, detail="Cannot move: a batch cannot be planned in the past")
    end = start + duration
    for f in problem.fixed.get(code, []):  # started, fixed and hand-placed batches never move
        if not (start >= f.end + wash(f.order, order) or f.start >= end + wash(order, f.order)):
            raise HTTPException(status_code=409, detail=(
                f"Cannot move: it would overlap {f.order['order_no']} on {code} (or leave too little washing "
                f"time); that batch is started, fixed or placed by hand"))
    if any(s < end and e > start for s, e in problem.blocked.get(code, [])):
        raise HTTPException(status_code=400, detail=f"Cannot move: {code} is not available then "
                                                    f"(downtime, holiday or outside working hours)")
    short = res.violations(problem.resources, [(start, end, code)])
    if short:
        raise HTTPException(status_code=400, detail=f"Cannot move: {short[0]} at that time")
    limits = {str(k).upper(): v for k, v in (current_config.get("material_limits") or {}).items()}
    ready = (limits.get(str(order.get("shade", "")).upper()) or {}).get("available_from")
    if ready and start < _minutes_from_base(ready):
        raise HTTPException(status_code=400, detail="Cannot move: dye / chemicals are not available yet")

    return {"batch": batch, "order": order, "vessel": vessel, "problem": problem, "kg": kg, "partial": partial,
            "anchor": anchor, "start_minutes": start, "duration_minutes": duration, "warnings": warnings}


def _displaced_by(move: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The unstarted, unlocked batches the new placement actually pushes out of the way."""
    batch, vessel, problem = move["batch"], move["vessel"], move["problem"]
    code, start, end = vessel["code"], move["start_minutes"], move["start_minutes"] + move["duration_minutes"]
    orders = {o["order_no"]: o for o in current_orders}
    movable = sorted((b for b in current_batches if not _is_pinned(b) and b.get("uid") != batch.get("uid")),
                     key=lambda b: b["start_minutes"])
    hit, cursor, previous = [], end, move["order"]
    for b in (b for b in movable if b["vessel"] == code and b["start_minutes"] >= move["anchor"]):
        order = orders.get(b["order"], previous)
        gap = rules_.wash_between(previous, order, vessel, problem.rules)
        if b["start_minutes"] >= cursor + gap:
            break  # everything from here on already has room
        hit.append(b)
        cursor, previous = cursor + gap + b["duration_minutes"], order
    if problem.resources:  # operators / utilities shared with other vessels
        taken = _with_reserved(problem.resources, [(start, end, code)])
        uids = {b["uid"] for b in hit}
        for b in movable:
            if b["uid"] in uids:
                continue
            span = (b["start_minutes"], b["start_minutes"] + b["duration_minutes"], b["vessel"])
            if res.violations(taken, [span]):
                hit.append(b)
            else:
                taken = _with_reserved(taken, [span])
    return hit


def _rearrange(displaced: List[Dict[str, Any]]) -> set:
    """Re-plan only the displaced batches with the hybrid planner; every other batch is held
    exactly where it is. Returns the uids of the batches it changed."""
    global current_batches
    if not displaced:
        return set()
    uids = {b["uid"] for b in displaced}
    splits = {o["order_no"]: o.get("split") for o in current_orders}
    stay = [b for b in current_batches if b["uid"] not in uids]
    problem, _ = _build_problem(stay, full=False)
    caps = {v["code"]: float(v["max_cap"]) for v in current_vessels}
    jobs, wanted = [], {}
    for b in displaced:
        wanted[b["order"]] = round(wanted.get(b["order"], 0) + b["batch_kg"], 2)
    for job in problem.jobs:
        no = job.order["order_no"]
        if no not in wanted:
            continue
        kept = tuple(b["batch_kg"] / caps[b["vessel"]] * 100 for b in stay
                     if b["order"] == no and caps.get(b["vessel"]) and not b.get("reprocess"))
        mine = [b["batch_kg"] / caps[b["vessel"]] * 100 for b in displaced
                if b["order"] == no and caps.get(b["vessel"])]
        limit = max(_fill_tolerance(job.order), cps.spread_of(list(kept) + mine))
        jobs.append(replace(job, remaining=wanted[no], kept_fills=kept, max_spread=limit))
    for o in current_orders:
        o["split"] = splits.get(o["order_no"])
    problem = replace(problem, jobs=jobs, near=frozenset())
    placements = _optimise(problem, displaced, False, True) if jobs else []
    placed: Dict[str, float] = {}
    for p_ in placements:
        placed[p_.order_no] = placed.get(p_.order_no, 0) + p_.kg
    if cps.validate(problem, placements) or any(abs(placed.get(n, 0) - kg) > 0.01 for n, kg in wanted.items()):
        names = ", ".join(f"{b['order']} #{b['batch_no']}" for b in displaced)
        raise HTTPException(status_code=409, detail=f"Cannot move: {names} could not be re-planned around it")

    spare, result, changed = list(displaced), [], set()
    next_id = max(b["id"] for b in current_batches) + 1
    for place in sorted(placements, key=lambda x: (x.start, x.vessel["code"])):
        v = place.vessel
        same = min((b for b in spare if b["order"] == place.order_no and abs(b["batch_kg"] - place.kg) < 0.01),
                   key=lambda b: (b["vessel"] != v["code"], abs(b["start_minutes"] - place.start)), default=None)
        if same is not None:
            spare.remove(same)
            target = same  # keeps its id, uid and batch number
        else:
            like = next(b for b in displaced if b["order"] == place.order_no)
            target = dict(like, id=next_id, uid=uuid.uuid4().hex, batch_no=1 + max(
                b.get("batch_no", 0) for b in current_batches + result if b["order"] == place.order_no))
            next_id += 1
        if (target["vessel"], target["start_minutes"]) != (v["code"], place.start) or same is None:
            changed.add(target["uid"])
        target.update(vessel=v["code"], min_cap=v["min_cap"], max_cap=v["max_cap"], batch_kg=place.kg,
                      fill_pct=min(100, int(round(place.kg / v["max_cap"] * 100))),
                      fill_pct_exact=round(place.kg / v["max_cap"] * 100, 2),
                      start_minutes=place.start, duration_minutes=place.duration)
        _refresh_batch_times(target)
        result.append(target)
    current_batches = stay + result
    return changed | {b["uid"] for b in spare}


def _put_on_vessel(batch, vessel, kg) -> None:
    batch.update(vessel=vessel["code"], min_cap=vessel["min_cap"], max_cap=vessel["max_cap"], batch_kg=kg,
                 moved_by_hand=True)
    if vessel["max_cap"] > 0:
        batch["fill_pct"] = min(100, int(round(kg / vessel["max_cap"] * 100)))
        batch["fill_pct_exact"] = round(kg / vessel["max_cap"] * 100, 2)


def _apply_move(payload: MoveBatchRequest) -> Dict[str, Any]:
    """Carry out a move or transfer in memory (the caller saves it or throws it away)."""
    global current_batches
    move = _check_move(payload)
    batch, vessel, order = move["batch"], move["vessel"], move["order"]
    displaced = _displaced_by(move)
    totals = _order_kg()
    source = {"vessel": batch["vessel"], "max_cap": batch["max_cap"], "kg": batch["batch_kg"],
              "start": batch["start"], "fill_pct": round(batch["batch_kg"] / batch["max_cap"] * 100, 1)}

    if move["partial"]:
        _put_on_vessel(batch, _vessel_by_code(batch["vessel"]), round(batch["batch_kg"] - move["kg"], 2))
        moved = dict(batch, id=max(b["id"] for b in current_batches) + 1, uid=uuid.uuid4().hex,
                     batch_no=1 + max(b.get("batch_no", 0) for b in current_batches if b["order"] == batch["order"]),
                     wash_before="-", is_fixed=False, plan="New")
        moved.pop("reprocess", None)
        current_batches = current_batches + [moved]
    else:
        moved = batch
    _put_on_vessel(moved, vessel, move["kg"])
    moved["start_minutes"] = max(0, move["start_minutes"])
    moved["duration_minutes"] = move["duration_minutes"]
    _refresh_batch_times(moved)

    changed = _rearrange(displaced) | {moved["uid"], batch["uid"]}
    current_batches = sorted(current_batches, key=lambda b: (b["start_minutes"], b["vessel"]))
    orders = {o["order_no"]: o for o in current_orders}
    previous: Dict[str, Dict[str, Any]] = {}
    for b in current_batches:  # washing time shown on the batches that changed place
        before = previous.get(b["vessel"])
        if b["uid"] in changed and before and before["order"] in orders:
            gap = rules_.wash_between(orders[before["order"]], orders[b["order"]],
                                      _vessel_by_code(b["vessel"]), current_config.get("cleaning_rules") or {})
            b["wash_before"] = f"{gap} min"
        previous[b["vessel"]] = b

    after = _order_kg()
    if any(abs(after.get(no, 0) - kg) > 0.01 for no, kg in totals.items()):
        raise HTTPException(status_code=409, detail="Cannot move: an order's total quantity would change")

    names = {b["uid"] for b in displaced}
    left = round(source["kg"] - move["kg"], 2)
    when = PLAN_BASE_TIME + timedelta(minutes=moved["start_minutes"])
    return {
        "batch": moved, "changed": changed, "warnings": move["warnings"],
        "vessel": vessel["code"], "quantity": move["kg"], "remaining": left,
        "start_minutes": moved["start_minutes"], "duration_minutes": moved["duration_minutes"],
        "start": when.strftime("%d-%b %H:%M"),
        "end": (when + timedelta(minutes=moved["duration_minutes"])).strftime("%d-%b %H:%M"),
        "source": dict(source, fill_after_pct=round(left / source["max_cap"] * 100, 1)),
        "destination": {"vessel": vessel["code"], "max_cap": vessel["max_cap"],
                        "fill_pct": round(move["kg"] / vessel["max_cap"] * 100, 1)},
        "rearranged": [f"{b['order']} #{b['batch_no']} to {b['vessel']} {b['start']}"
                       for b in current_batches if b["uid"] in names],
    }


def _order_kg() -> Dict[str, float]:
    out: Dict[str, float] = {}
    for b in current_batches:
        out[b["order"]] = out.get(b["order"], 0) + b.get("batch_kg", 0)
    return out


@router.get("/move-targets/{batch_id}")
def move_targets(batch_id: int):
    """Which vessels take the whole batch ("valid") or only part of it ("partial"). The time
    is checked when it is dropped."""
    with plan_lock:
        _sync_execution_status()
        _tracked_statuses()
        batch = _movable_batch(batch_id)
        order, problem, unknown_restart = _move_context(batch)
        batch = _movable_batch(batch_id)
        valid, partial, refused = [], {}, {}
        for v in current_vessels:
            reason = _vessel_refusal(order, v, batch["batch_kg"], problem, unknown_restart)
            if not reason and _fill_policy() == "strict":
                reason = _fill_check(batch, order, v)(batch["batch_kg"])
            span = _transfer_range(batch, order, v, problem, unknown_restart)
            if span:
                partial[v["code"]] = span
            if not reason:
                valid.append(v["code"])
            elif not span:
                refused[v["code"]] = reason
        return {"valid": valid, "partial": partial, "refused": refused, "policy": _fill_policy()}


_MOVE_RESULT = ("vessel", "quantity", "remaining", "start_minutes", "duration_minutes", "start", "end",
                "source", "destination", "warnings", "rearranged")


@router.post("/move-batch/preview")
def preview_move(payload: MoveBatchRequest):
    global LAST_SOLVER_REPORT
    with plan_lock:
        _sync_execution_status()
        _tracked_statuses()
        snap, report = _snapshot(), LAST_SOLVER_REPORT
        try:
            outcome = _apply_move(payload)
            return {k: outcome[k] for k in _MOVE_RESULT}
        finally:
            _restore(snap)  # a preview changes and saves nothing
            LAST_SOLVER_REPORT = report


@router.post("/move-batch")
@_atomic
def move_batch(payload: MoveBatchRequest):
    _tracked_statuses()
    outcome = _apply_move(payload)
    if outcome["warnings"] and not payload.accept_fill_difference:
        raise HTTPException(status_code=409, detail="Confirm the filling difference first: "
                                                    + "; ".join(outcome["warnings"]))
    # last look before saving: nothing that changed may have been started meanwhile
    if outcome["changed"] & set(_tracked_statuses()):
        raise HTTPException(status_code=409, detail="Cannot move: a batch was started in production; reload the page")
    _commit()
    return {"message": "Batch rescheduled", **{k: outcome[k] for k in _MOVE_RESULT}, "batch": outcome["batch"]}

# ============================================================================
# BATCH CRUD ENDPOINTS
# ============================================================================
@router.put("/batch/{batch_id}")
@router.post("/batch/{batch_id}")
@_atomic
def update_batch(batch_id: int, payload: BatchUpdate):
    batch = next((b for b in current_batches if b["id"] == batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if _is_production_locked(batch):
        changed = _changed_locked_fields(batch, payload)
        if changed:
            raise _lock_error(batch, "changed (" + ", ".join(changed) + ")")
        if payload.wash_before is not None and production_status(batch) != "COMPLETED":
            batch["wash_before"] = payload.wash_before  # the only non-critical field
            _commit()
        return {"message": f"Batch #{batch['batch_no']} of {batch['order']} is in production; "
                           f"production fields were left unchanged", "batch": batch}

    # Validate everything first so a rejected edit changes nothing
    order = None
    if payload.order is not None and payload.order.strip():
        wanted = " ".join(payload.order.split()).upper()
        order = next((o for o in current_orders if str(o["order_no"]).upper() == wanted), None)
        if order is None:
            raise HTTPException(status_code=404, detail=f"Order {payload.order.strip()} not found")
    vessel = None
    if payload.vessel is not None and payload.vessel.strip():
        vessel = _vessel_by_code(payload.vessel)
        if vessel is None:
            raise HTTPException(status_code=404, detail=f"Vessel {payload.vessel.strip().upper()} not found")
    target = vessel or _vessel_by_code(batch.get("vessel")) or {"max_cap": batch.get("max_cap", 0), "min_cap": 0}
    new_kg = float(payload.batch_kg) if payload.batch_kg is not None else batch.get("batch_kg", 0)
    if new_kg <= 0:
        raise HTTPException(status_code=400, detail="Batch weight must be greater than 0 kg")
    if new_kg > target["max_cap"]:
        raise HTTPException(status_code=400, detail=f"{new_kg} kg is more than the vessel holds ({target['max_cap']} kg)")
    if payload.duration_minutes is not None and payload.duration_minutes < 1:
        raise HTTPException(status_code=400, detail="Duration must be at least 1 minute")
    if payload.start_minutes is not None and payload.start_minutes != batch.get("start_minutes") \
            and payload.start_minutes < _now_min() - 1:
        raise HTTPException(status_code=400, detail="A batch cannot be planned in the past")

    if order is not None:
        batch["order"] = order["order_no"]
        if not (payload.shade and payload.shade.strip()):
            batch["shade"] = order["shade"]
    if payload.shade is not None and payload.shade.strip():
        batch["shade"] = payload.shade.strip().upper()
    if vessel is not None:
        batch["vessel"] = vessel["code"]
        batch["min_cap"] = vessel["min_cap"]
        batch["max_cap"] = vessel["max_cap"]
    if payload.batch_no is not None:
        batch["batch_no"] = int(payload.batch_no)
    batch["batch_kg"] = new_kg
    if payload.start_minutes is not None:
        batch["start_minutes"] = max(0, int(payload.start_minutes))
    if payload.duration_minutes is not None:
        batch["duration_minutes"] = int(payload.duration_minutes)
    if payload.wash_before is not None:
        batch["wash_before"] = payload.wash_before
    if payload.is_fixed is not None:
        batch["is_fixed"] = bool(payload.is_fixed)
        batch["plan"] = "Fixed" if batch["is_fixed"] else "New"

    max_cap = batch.get("max_cap", 0)
    if max_cap > 0:
        batch["fill_pct"] = min(100, int(round((batch["batch_kg"] / max_cap) * 100)))
    _refresh_batch_times(batch)

    # A hand-edited batch is kept as edited (like a hand-moved one); everything else
    # that isn't locked is re-planned around it, then the plan is saved.
    if not batch.get("is_fixed"):
        batch["moved_by_hand"] = True
    reschedule()
    return {"message": f"Batch #{batch['batch_no']} of {batch['order']} updated — schedule reorganised", "batch": batch}

@router.delete("/batch/{batch_id}")
@_atomic
def delete_batch(batch_id: int):
    global current_batches
    batch = next((b for b in current_batches if b["id"] == batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    if _is_production_locked(batch):
        raise _lock_error(batch, "deleted")

    current_batches = [b for b in current_batches if b["id"] != batch_id]
    # Saved without re-planning, otherwise the scheduler would immediately recreate the
    # batch for the order's remaining kg. The next rebuild re-plans that kg.
    _commit()
    return {
        "message": f"Batch #{batch['batch_no']} of {batch['order']} deleted. "
                   f"Its {batch.get('batch_kg')} kg is re-planned the next time the schedule is rebuilt."
    }


def _changed_locked_fields(batch: Dict[str, Any], payload: "BatchUpdate") -> List[str]:
    """Production-critical fields the edit would actually change (unchanged values sent by
    the edit window are fine). Un-fixing is refused too; fixing is harmless."""
    def norm(s):
        return " ".join(str(s or "").split()).upper()
    changed = []
    if payload.order is not None and payload.order.strip() and norm(payload.order) != norm(batch.get("order")):
        changed.append("order")
    if payload.shade is not None and payload.shade.strip() and norm(payload.shade) != norm(batch.get("shade")):
        changed.append("shade")
    if payload.vessel is not None and payload.vessel.strip() and norm(payload.vessel) != norm(batch.get("vessel")):
        changed.append("vessel")
    if payload.batch_no is not None and int(payload.batch_no) != int(batch.get("batch_no") or 0):
        changed.append("batch no")
    if payload.batch_kg is not None and abs(float(payload.batch_kg) - float(batch.get("batch_kg") or 0)) > 1e-6:
        changed.append("quantity")
    if payload.start_minutes is not None and int(payload.start_minutes) != int(batch.get("start_minutes") or 0):
        changed.append("start time")
    if payload.duration_minutes is not None and int(payload.duration_minutes) != int(batch.get("duration_minutes") or 0):
        changed.append("duration")
    if payload.is_fixed is False and batch.get("is_fixed"):
        changed.append("lock")
    return changed


@router.get("/validate")
def validate_plan():
    """Read-only check of the current plan: hard-constraint problems and production locks."""
    with plan_lock:
        _sync_execution_status()
        locked = [{"id": b.get("id"), "uid": b.get("uid"), "order": b.get("order"),
                   "batch_no": b.get("batch_no"), "vessel": b.get("vessel"),
                   "status": production_status(b)}
                  for b in current_batches if _is_production_locked(b)]
        problems = list(_schedule_problems(current_batches).values())
        return {"valid": not problems, "problems": problems, "locked_batches": locked}
