from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from typing import List, Optional, Dict, Any
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
import json
import os
import uuid

from app.config import DATA_DIR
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
CONFIG_KEYS = {"vessels_free_from", "safety_buffer_hrs", "overdue_new_due_days", "schedule_shown"}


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
        "fixed_plan_count": 0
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
    due_date: str = "28/10/2026"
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
    b = find_batch_by_uid(uid)
    if b is not None and not b.get("execution_started"):
        b["execution_started"] = True
        _save_state()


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


def reschedule() -> None:
    """Re-plan, then save to disk so the change survives refreshes and server restarts."""
    _replan()
    _save_state()


def _replan() -> None:
    """Re-plan every order into vessels.

    Locked batches (fixed plan, or moved by hand) stay where they are and count toward
    their order's quantity; all other batches are rebuilt from scratch, so adding, editing
    or deleting an order (or changing vessels / downtimes) reorganises the Gantt chart.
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
        if _is_pinned(b)
        and b.get("order") in order_nos and b.get("vessel") in vessel_codes
    ]
    wash_by_order = {o["order_no"]: int(o.get("wash_mins", 0) or 0) for o in current_orders}
    start_min = _minutes_from_base(current_config.get("vessels_free_from"))

    busy: Dict[str, List[tuple]] = {v["code"]: _downtime_intervals(v["code"]) for v in current_vessels}
    last_on_vessel: Dict[str, Dict[str, Any]] = {}
    for b in pinned:
        end = b["start_minutes"] + b["duration_minutes"]
        busy[b["vessel"]].append((b["start_minutes"], end + wash_by_order.get(b["order"], 0)))
        prev = last_on_vessel.get(b["vessel"])
        if prev is None or b["start_minutes"] > prev["start_minutes"]:
            last_on_vessel[b["vessel"]] = b

    next_id = max([b["id"] for b in current_batches], default=0) + 1
    biggest = max(v["max_cap"] for v in current_vessels)
    new_batches: List[Dict[str, Any]] = []

    for o in sorted(current_orders, key=_order_sort_key):
        own_pinned = [b for b in pinned if b["order"] == o["order_no"]]
        remaining = round(o.get("to_dye_kg", 0) - sum(b.get("batch_kg", 0) for b in own_pinned), 2)
        if remaining <= 0:
            continue
        n = max(1, -(-remaining // biggest))  # fewest batches that fit the largest vessel
        n = int(n)
        batch_kg = round(remaining / n, 2)
        duration = max(1, int(o.get("mins_per_batch", 60) or 60))
        fits = [v for v in current_vessels if v["min_cap"] <= batch_kg <= v["max_cap"]]
        if not fits:  # below every vessel minimum: use any vessel big enough (shown dashed)
            fits = [v for v in current_vessels if batch_kg <= v["max_cap"]]
        batch_no = max([b.get("batch_no", 0) for b in own_pinned], default=0)

        for _ in range(n):
            best = None
            for v in fits:
                start = _earliest_slot(busy[v["code"]], start_min, duration)
                key = (start + duration, v["max_cap"])  # earliest finish, then best fill
                if best is None or key < best[0]:
                    best = (key, v, start)
            _, v, start = best
            prev = last_on_vessel.get(v["code"])
            wash_before = f"{wash_by_order.get(prev['order'], 0)} min" if prev else "-"
            batch_no += 1
            b = {
                "id": next_id,
                "uid": uuid.uuid4().hex,  # permanent identity (ids are reused after re-planning)
                "order": o["order_no"],
                "shade": o["shade"],
                "batch_no": batch_no,
                "plan": "New",
                "vessel": v["code"],
                "min_cap": v["min_cap"],
                "max_cap": v["max_cap"],
                "batch_kg": batch_kg,
                "fill_pct": min(100, int(round(batch_kg / v["max_cap"] * 100))) if v["max_cap"] else 0,
                "wash_before": wash_before,
                "start_minutes": start,
                "duration_minutes": duration,
                "is_fixed": False,
            }
            _refresh_batch_times(b)
            next_id += 1
            new_batches.append(b)
            busy[v["code"]].append((start, start + duration + wash_by_order.get(o["order_no"], 0)))
            if prev is None or start > prev["start_minutes"]:
                last_on_vessel[v["code"]] = b

    current_batches = sorted(pinned + new_batches, key=lambda b: (b["start_minutes"], b["vessel"]))
    _ensure_batch_uids()


# Restore the last saved plan; only build a fresh one when nothing was saved yet
if not _load_state():
    reschedule()


class StockUpdate(BaseModel):
    material_stock_kg: float


@router.put("/stock")
@router.post("/stock")
def update_stock(payload: StockUpdate):
    if payload.material_stock_kg < 0:
        raise HTTPException(status_code=400, detail="Available stock cannot be negative")
    current_config["material_stock_kg"] = round(float(payload.material_stock_kg), 2)
    _allocate_stock()
    _save_state()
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
def add_order(payload: OrderCreate):
    order_no = " ".join(payload.order_no.split()).upper()  # normalised form, used only for the duplicate check
    if not order_no or not payload.shade.strip():
        raise HTTPException(status_code=400, detail="Order no and shade are required")
    if payload.order_qty <= 0 or payload.stock_qty < 0:
        raise HTTPException(status_code=400, detail="Order qty must be > 0 and stock cannot be negative")
    if any(str(o["order_no"]).upper() == order_no for o in current_orders):
        raise HTTPException(status_code=409, detail=f"Order {order_no} already exists")
    due_date = _normalise_due(payload.due_date)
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
def delete_order(order_id: int):
    global current_orders, current_batches
    order = next((o for o in current_orders if o["id"] == order_id), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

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
def delete_vessel(vessel_id: int):
    global current_vessels
    vessel = next((v for v in current_vessels if v["id"] == vessel_id), None)
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")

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
def delete_downtime(downtime_id: int):
    global current_breakdowns
    current_breakdowns = [d for d in current_breakdowns if d["id"] != downtime_id]
    reschedule()
    return {"message": "Downtime removed and schedule reorganised"}

# ============================================================================
# SCHEDULE PLANNING ENDPOINTS
# ============================================================================
@router.post("/build")
def build_schedule(config_updates: Optional[Dict[str, Any]] = None):
    if config_updates:
        # Only accept known settings; don't let arbitrary keys (e.g. fixed_plan_count) be overwritten
        updates = {k: v for k, v in config_updates.items() if k in CONFIG_KEYS}
        if "vessels_free_from" in updates:
            try:
                start = datetime.fromisoformat(str(updates["vessels_free_from"]).strip())
            except ValueError:
                raise HTTPException(status_code=400, detail="Vessels free from must be a valid date and time")
            updates["vessels_free_from"] = start.strftime("%Y-%m-%dT%H:%M")
            # The Gantt starts at midnight of the day vessels become free
            _set_plan_base(start.replace(hour=0, minute=0, second=0, microsecond=0))
        current_config.update(updates)

    reschedule()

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
def save_plan():
    for b in current_batches:
        b["plan"] = "Fixed"
        b["is_fixed"] = True
    current_config["fixed_plan_count"] = len(current_batches)
    _save_state()
    return {
        "message": "Proposed plan successfully fixed and saved into locked state.",
        "fixed_count": current_config["fixed_plan_count"]
    }

@router.post("/reset")
def reset_schedule():
    global current_vessels, current_orders, current_batches, current_breakdowns, current_config
    current_vessels = deepcopy(VESSELS_DATA)
    current_orders, current_batches = _initial_orders_and_batches()
    current_breakdowns = deepcopy(BREAKDOWNS_AND_HOLIDAYS)
    current_config = _default_config()
    global PLAN_BASE_TIME
    PLAN_BASE_TIME = _parse_start(current_config["vessels_free_from"]).replace(hour=0, minute=0)
    reschedule()
    return {"message": "State reset to default"}

@router.post("/move-batch")
def move_batch(payload: MoveBatchRequest):
    batch = next((b for b in current_batches if b["id"] == payload.batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    
    if batch.get("is_fixed"):
        raise HTTPException(status_code=400, detail="Fixed plan batches cannot be moved")
    
    vessel = _vessel_by_code(payload.target_vessel)
    if not vessel:
        raise HTTPException(status_code=404, detail=f"Vessel {payload.target_vessel} not found")
    if batch.get("batch_kg", 0) > vessel["max_cap"]:
        raise HTTPException(
            status_code=400,
            detail=f"Batch is {batch.get('batch_kg')} kg but vessel {vessel['code']} holds at most {vessel['max_cap']} kg"
        )

    batch["vessel"] = vessel["code"]
    batch["min_cap"] = vessel["min_cap"]
    batch["max_cap"] = vessel["max_cap"]
    if vessel["max_cap"] > 0:
        batch["fill_pct"] = min(100, int(round((batch.get("batch_kg", 0) / vessel["max_cap"]) * 100)))
    batch["start_minutes"] = max(0, payload.target_start_min)
    _refresh_batch_times(batch)
    batch["moved_by_hand"] = True
    reschedule()  # everything that isn't locked is re-planned around the moved batch

    return {"message": "Batch rescheduled", "batch": batch}

# ============================================================================
# BATCH CRUD ENDPOINTS
# ============================================================================
@router.put("/batch/{batch_id}")
@router.post("/batch/{batch_id}")
def update_batch(batch_id: int, payload: BatchUpdate):
    batch = next((b for b in current_batches if b["id"] == batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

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
def delete_batch(batch_id: int):
    global current_batches
    batch = next((b for b in current_batches if b["id"] == batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    current_batches = [b for b in current_batches if b["id"] != batch_id]
    # Saved without re-planning, otherwise the scheduler would immediately recreate the
    # batch for the order's remaining kg. The next rebuild re-plans that kg.
    _save_state()
    return {
        "message": f"Batch #{batch['batch_no']} of {batch['order']} deleted. "
                   f"Its {batch.get('batch_kg')} kg is re-planned the next time the schedule is rebuilt."
    }
