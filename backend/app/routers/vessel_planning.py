from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import List, Optional, Dict, Any
from copy import deepcopy
from datetime import datetime, timedelta
import random

from app.db.vessel_planning_data import (
    VESSELS_DATA, INITIAL_ORDERS, GANTT_SCHEDULE_DATA,
    SCHEDULE_EFFECTIVENESS, BREAKDOWNS_AND_HOLIDAYS
)

router = APIRouter(prefix="/api/vessel-planning", tags=["Vessel Planning"])

# In-memory working copy for fast, reactive manipulation
current_vessels = deepcopy(VESSELS_DATA)
current_orders = deepcopy(INITIAL_ORDERS)
current_batches = deepcopy(GANTT_SCHEDULE_DATA)
current_breakdowns = deepcopy(BREAKDOWNS_AND_HOLIDAYS)
current_config = {
    "vessels_free_from": "2026-10-28T00:00",
    "safety_buffer_hrs": 4,
    "overdue_new_due_days": 0,
    "schedule_shown": "Optimised (fewest batches)",
    "fixed_plan_count": 0
}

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

@router.get("/state")
def get_planning_state():
    total_orders = len(current_orders)
    total_batches = len(current_batches)
    total_to_dye = sum(o.get("to_dye_kg", 0.0) for o in current_orders)
    
    # Calculate late orders
    orders_late = sum(1 for o in current_orders if o.get("priority", 2) == 1)
    
    # Calculate average vessel fill
    avg_fill = (
        round(sum(b.get("fill_pct", 0) for b in current_batches) / max(1, total_batches))
        if total_batches > 0 else 82
    )

    kpis = {
        "orders_to_dye": total_orders,
        "batches": total_batches,
        "total_to_dye_kg": f"{int(round(total_to_dye)):,}",
        "orders_late": orders_late,
        "already_overdue": orders_late,
        "avg_vessel_fill": f"{avg_fill}%"
    }

    return {
        "config": current_config,
        "kpis": kpis,
        "orders": current_orders,
        "vessels": current_vessels,
        "batches": current_batches,
        "breakdowns": current_breakdowns,
        "schedule_effectiveness": SCHEDULE_EFFECTIVENESS,
        "proposed_summary": {
            "new_batches": len([b for b in current_batches if not b.get("is_fixed", False)]),
            "total_orders": total_orders,
            "fixed_count": current_config["fixed_plan_count"]
        }
    }

# ============================================================================
# ORDER CRUD ENDPOINTS
# ============================================================================
@router.post("/order")
def add_order(payload: OrderCreate):
    new_id = max([o["id"] for o in current_orders], default=0) + 1
    to_dye = max(0.0, payload.order_qty - payload.stock_qty)
    new_order = {
        "id": new_id,
        "order_no": payload.order_no.strip().upper(),
        "shade": payload.shade.strip().upper(),
        "order_qty": payload.order_qty,
        "stock_qty": payload.stock_qty,
        "mins_per_batch": payload.mins_per_batch,
        "due_date": payload.due_date,
        "priority": payload.priority,
        "wash_mins": payload.wash_mins,
        "already_fixed_kg": 0.0,
        "to_dye_kg": to_dye,
        "batches_count": 1,
        "completes": "28-Oct 23:59"
    }
    current_orders.insert(0, new_order)
    return {"message": "Order added successfully", "order": new_order}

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
        order["order_no"] = payload.order_no.strip().upper()
    if payload.shade is not None and payload.shade.strip():
        order["shade"] = payload.shade.strip().upper()
    if payload.order_qty is not None:
        order["order_qty"] = float(payload.order_qty)
    if payload.stock_qty is not None:
        order["stock_qty"] = float(payload.stock_qty)
    if payload.mins_per_batch is not None:
        order["mins_per_batch"] = int(payload.mins_per_batch)
    if payload.due_date is not None:
        order["due_date"] = payload.due_date
    if payload.priority is not None:
        order["priority"] = int(payload.priority)
    if payload.wash_mins is not None:
        order["wash_mins"] = int(payload.wash_mins)

    order["to_dye_kg"] = max(0.0, order["order_qty"] - order["stock_qty"])

    # Synchronize batches for this order
    for b in current_batches:
        if b.get("order") in [order["order_no"], old_order_no]:
            b["order"] = order["order_no"]
            b["shade"] = order["shade"]

    return {"message": f"Order {order['order_no']} updated successfully", "order": order}

@router.delete("/order/{order_id}")
def delete_order(order_id: int):
    global current_orders
    order = next((o for o in current_orders if o["id"] == order_id), None)
    if not order:
        order = next((o for o in current_orders if str(o["order_no"]).upper() == str(order_id).upper()), None)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    current_orders = [o for o in current_orders if o["id"] != order["id"]]
    return {"message": f"Order {order['order_no']} deleted successfully"}

# ============================================================================
# VESSEL CRUD ENDPOINTS
# ============================================================================
@router.post("/vessel")
def add_vessel(payload: VesselCreate):
    new_id = max([v["id"] for v in current_vessels], default=0) + 1
    code = payload.code.strip().upper()
    new_vessel = {
        "id": new_id,
        "code": code,
        "min_cap": payload.min_cap,
        "max_cap": payload.max_cap,
        "fill_pct": 70
    }
    current_vessels.append(new_vessel)
    return {"message": "Vessel added successfully", "vessel": new_vessel}

@router.put("/vessel/{vessel_id}")
@router.post("/vessel/{vessel_id}")
def update_vessel(vessel_id: int, payload: VesselUpdate):
    vessel = next((v for v in current_vessels if v["id"] == vessel_id), None)
    if not vessel:
        vessel = next((v for v in current_vessels if str(v["code"]).upper() == str(vessel_id).upper()), None)
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")

    old_code = vessel["code"]
    if payload.code is not None and payload.code.strip():
        vessel["code"] = payload.code.strip().upper()
    if payload.min_cap is not None:
        vessel["min_cap"] = float(payload.min_cap)
    if payload.max_cap is not None:
        vessel["max_cap"] = float(payload.max_cap)

    # Synchronize batches for this vessel so min_cap, max_cap, and fill_pct are updated
    for b in current_batches:
        if b.get("vessel") in [vessel["code"], old_code]:
            b["vessel"] = vessel["code"]
            b["min_cap"] = vessel["min_cap"]
            b["max_cap"] = vessel["max_cap"]
            if vessel["max_cap"] > 0:
                b["fill_pct"] = min(100, int(round((b.get("batch_kg", 0) / vessel["max_cap"]) * 100)))

    return {"message": f"Vessel {vessel['code']} updated successfully", "vessel": vessel}

@router.delete("/vessel/{vessel_id}")
def delete_vessel(vessel_id: int):
    global current_vessels
    vessel = next((v for v in current_vessels if v["id"] == vessel_id), None)
    if not vessel:
        vessel = next((v for v in current_vessels if str(v["code"]).upper() == str(vessel_id).upper()), None)
    if not vessel:
        raise HTTPException(status_code=404, detail="Vessel not found")

    current_vessels = [v for v in current_vessels if v["id"] != vessel["id"]]
    return {"message": f"Vessel {vessel['code']} deleted successfully"}

# ============================================================================
# DOWNTIME CRUD ENDPOINTS
# ============================================================================
@router.post("/downtime")
def add_downtime(payload: DowntimeCreate):
    new_id = len(current_breakdowns) + 1
    dt_entry = {
        "id": new_id,
        "vessel": payload.vessel.strip().upper() if payload.vessel else "ALL VESSELS",
        "start_time": payload.start_time,
        "end_time": payload.end_time,
        "reason": payload.reason
    }
    current_breakdowns.append(dt_entry)
    return {"message": "Downtime entered successfully", "downtime": dt_entry}

@router.delete("/downtime/{downtime_id}")
def delete_downtime(downtime_id: int):
    global current_breakdowns
    current_breakdowns = [d for d in current_breakdowns if d["id"] != downtime_id]
    return {"message": "Downtime removed successfully"}

# ============================================================================
# SCHEDULE PLANNING ENDPOINTS
# ============================================================================
@router.post("/build")
def build_schedule(config_updates: Optional[Dict[str, Any]] = None):
    if config_updates:
        current_config.update(config_updates)
    
    # Recalculate schedule timings
    base_time = datetime(2026, 10, 28, 0, 0)
    for b in current_batches:
        start_dt = base_time + timedelta(minutes=b["start_minutes"])
        end_dt = start_dt + timedelta(minutes=b["duration_minutes"])
        b["start"] = start_dt.strftime("28-Oct %H:%M")
        b["end"] = end_dt.strftime("28-Oct %H:%M")
    
    return {
        "message": "Production schedule built and optimised successfully",
        "total_batches": len(current_batches)
    }

@router.post("/save")
def save_plan():
    for b in current_batches:
        b["plan"] = "Fixed"
        b["is_fixed"] = True
    current_config["fixed_plan_count"] = len(current_batches)
    return {
        "message": "Proposed plan successfully fixed and saved into locked state.",
        "fixed_count": current_config["fixed_plan_count"]
    }

@router.post("/reset")
def reset_schedule():
    global current_vessels, current_orders, current_batches, current_breakdowns, current_config
    current_vessels = deepcopy(VESSELS_DATA)
    current_orders = deepcopy(INITIAL_ORDERS)
    current_batches = deepcopy(GANTT_SCHEDULE_DATA)
    current_breakdowns = deepcopy(BREAKDOWNS_AND_HOLIDAYS)
    current_config = {
        "vessels_free_from": "2026-10-28T00:00",
        "safety_buffer_hrs": 4,
        "overdue_new_due_days": 0,
        "schedule_shown": "Optimised (fewest batches)",
        "fixed_plan_count": 0
    }
    return {"message": "State reset to default"}

@router.post("/move-batch")
def move_batch(payload: MoveBatchRequest):
    batch = next((b for b in current_batches if b["id"] == payload.batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    
    if batch.get("is_fixed"):
        raise HTTPException(status_code=400, detail="Fixed plan batches cannot be moved")
    
    batch["vessel"] = payload.target_vessel
    batch["start_minutes"] = max(0, payload.target_start_min)
    base_time = datetime(2026, 10, 28, 0, 0)
    start_dt = base_time + timedelta(minutes=batch["start_minutes"])
    end_dt = start_dt + timedelta(minutes=batch["duration_minutes"])
    batch["start"] = start_dt.strftime("28-Oct %H:%M")
    batch["end"] = end_dt.strftime("28-Oct %H:%M")
    batch["moved_by_hand"] = True
    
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

    if payload.order is not None and payload.order.strip():
        batch["order"] = payload.order.strip()
    if payload.shade is not None and payload.shade.strip():
        batch["shade"] = payload.shade.strip().upper()
    if payload.vessel is not None and payload.vessel.strip():
        v_code = payload.vessel.strip().upper()
        v_info = next((v for v in current_vessels if v["code"] == v_code), None)
        if v_info:
            batch["vessel"] = v_code
            batch["min_cap"] = v_info["min_cap"]
            batch["max_cap"] = v_info["max_cap"]
    if payload.batch_no is not None:
        batch["batch_no"] = int(payload.batch_no)
    if payload.batch_kg is not None:
        batch["batch_kg"] = float(payload.batch_kg)
    if payload.start_minutes is not None:
        batch["start_minutes"] = max(0, int(payload.start_minutes))
    if payload.duration_minutes is not None:
        batch["duration_minutes"] = max(15, int(payload.duration_minutes))
    if payload.wash_before is not None:
        batch["wash_before"] = payload.wash_before
    if payload.is_fixed is not None:
        batch["is_fixed"] = bool(payload.is_fixed)
        batch["plan"] = "Fixed" if batch["is_fixed"] else "New"

    # Recalculate fill percentage
    max_cap = batch.get("max_cap", 100.0)
    if max_cap > 0:
        batch["fill_pct"] = min(100, int(round((batch["batch_kg"] / max_cap) * 100)))

    # Recalculate start and end times
    base_time = datetime(2026, 10, 28, 0, 0)
    start_dt = base_time + timedelta(minutes=batch["start_minutes"])
    end_dt = start_dt + timedelta(minutes=batch["duration_minutes"])
    batch["start"] = start_dt.strftime("28-Oct %H:%M")
    batch["end"] = end_dt.strftime("28-Oct %H:%M")

    return {"message": f"Batch #{batch['batch_no']} updated successfully", "batch": batch}

@router.delete("/batch/{batch_id}")
def delete_batch(batch_id: int):
    global current_batches
    batch = next((b for b in current_batches if b["id"] == batch_id), None)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")

    current_batches = [b for b in current_batches if b["id"] != batch_id]
    return {"message": f"Batch #{batch['batch_no']} deleted successfully"}
