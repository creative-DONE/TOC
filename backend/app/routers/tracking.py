"""Production execution tracking API.

Two independent systems, both stored in the database:
  1. The overall production clock (main START/STOP)  -> production_clock_sessions
  2. Per-batch execution (START/STOP/RESTART/COMPLETE) -> batch_executions + execution_segments

Neither controls the other, and neither changes the planned schedule. The only link to
the plan is that a batch which has started is kept where it is by the planner (it is
physically running), exactly like fixed or hand-moved batches.
All timestamps come from the server clock (app.services.time_sync, synced with Google),
are stored in UTC, and are sent as ISO strings ending in "Z".
"""
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db.database import get_db, SessionLocal
from app.models.tracking_models import ProductionClockSession, BatchExecution, ExecutionSegment
from app.routers import vessel_planning as vp
from app.services import time_sync

router = APIRouter(prefix="/api/vessel-planning/tracking", tags=["Production Tracking"])

# One lock for all tracking writes: prevents duplicate sessions/segments from double clicks
_write_lock = threading.Lock()
_session_factory = SessionLocal  # replaced by tests with an isolated database


def _execution_statuses() -> Dict[str, str]:
    """{batch_uid: status} for every recorded execution: the planner's lock source of truth."""
    db = _session_factory()
    try:
        return {uid: status for uid, status in db.query(BatchExecution.batch_uid, BatchExecution.status).all()}
    finally:
        db.close()


def _execution_progress() -> Dict[str, Dict[str, float]]:
    """Remaining processing time of unfinished batches, for the planner's vessel occupancy."""
    db = _session_factory()
    try:
        now = time_sync.utc_now()
        out = {}
        for ex in db.query(BatchExecution).filter(BatchExecution.status != "COMPLETED").all():
            m = _execution_metrics(ex, now)
            out[ex.batch_uid] = {"remaining_min": max(0.0, m["planned_min"] - m["running_min"])}
        return out
    finally:
        db.close()


vp.set_execution_status_provider(_execution_statuses)
vp.set_execution_progress_provider(_execution_progress)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z" if dt else None


def _open_session(db: Session) -> Optional[ProductionClockSession]:
    return (db.query(ProductionClockSession)
              .filter(ProductionClockSession.stopped_at.is_(None))
              .order_by(ProductionClockSession.id.desc()).first())


# ----------------------------------------------------------------------------
# Metrics
# ----------------------------------------------------------------------------
def _execution_metrics(ex: BatchExecution, now: datetime) -> Dict[str, Any]:
    running = 0.0
    downtime = 0.0
    for s in ex.segments:
        end = s.stopped_at or now
        running += max(0.0, (end - s.started_at).total_seconds())
        downtime += s.downtime_before_sec or 0.0
    current_pause = 0.0
    if ex.status == "PAUSED" and ex.segments and ex.segments[-1].stopped_at:
        current_pause = max(0.0, (now - ex.segments[-1].stopped_at).total_seconds())
    downtime += current_pause
    interruptions = sum(1 for s in ex.segments if s.stop_reason == "stop")
    planned_sec = (ex.planned_minutes or 0) * 60
    end_time = ex.completed_at or now
    elapsed = max(0.0, (end_time - ex.first_started_at).total_seconds()) if ex.first_started_at else 0.0
    remaining = max(0.0, planned_sec - running)
    est_completion = None
    if ex.status == "RUNNING":
        est_completion = now + timedelta(seconds=remaining)
    return {
        "running_min": round(running / 60, 2),
        "downtime_min": round(downtime / 60, 2),
        "current_pause_min": round(current_pause / 60, 2),
        "interruptions": interruptions,
        "planned_min": round(planned_sec / 60, 2),
        "variance_min": round((running - planned_sec) / 60, 2),   # actual running - planned
        "progress_pct": round(min(100.0, running / planned_sec * 100), 1) if planned_sec else None,
        "elapsed_min": round(elapsed / 60, 2),                     # wall clock since first start
        "utilization_pct": round(running / elapsed * 100, 1) if elapsed else None,
        "estimated_completion_utc": _iso(est_completion),
    }


def _execution_dict(ex: BatchExecution, now: datetime) -> Dict[str, Any]:
    return {
        "id": ex.id,
        "batch_uid": ex.batch_uid,
        "batch_id": ex.batch_id,
        "in_plan": vp.find_batch_by_uid(ex.batch_uid) is not None,
        "vessel": ex.vessel,
        "order_no": ex.order_no,
        "shade": ex.shade,
        "batch_no": ex.batch_no,
        "batch_kg": ex.batch_kg,
        "planned_start_local": ex.planned_start.strftime("%Y-%m-%dT%H:%M") if ex.planned_start else None,
        "status": ex.status,
        "first_started_at": _iso(ex.first_started_at),
        "completed_at": _iso(ex.completed_at),
        "segments": [
            {
                "started_at": _iso(s.started_at),
                "stopped_at": _iso(s.stopped_at),
                "is_restart": bool(s.is_restart),
                "downtime_before_min": round((s.downtime_before_sec or 0) / 60, 2),
                "stop_reason": s.stop_reason,
            }
            for s in ex.segments
        ],
        "metrics": _execution_metrics(ex, now),
    }


def _vessel_metrics(executions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_vessel: Dict[str, Dict[str, Any]] = {}
    for ex in executions:
        v = by_vessel.setdefault(ex["vessel"], {
            "vessel": ex["vessel"], "batches": 0, "running": 0, "paused": 0, "completed": 0,
            "running_min": 0.0, "downtime_min": 0.0, "interruptions": 0,
            "planned_min": 0.0, "elapsed_min": 0.0, "last_completed_at": None,
        })
        m = ex["metrics"]
        v["batches"] += 1
        v[{"RUNNING": "running", "PAUSED": "paused", "COMPLETED": "completed"}[ex["status"]]] += 1
        v["running_min"] += m["running_min"]
        v["downtime_min"] += m["downtime_min"]
        v["interruptions"] += m["interruptions"]
        v["planned_min"] += m["planned_min"]
        v["elapsed_min"] += m["elapsed_min"]
        if ex["completed_at"] and (v["last_completed_at"] is None or ex["completed_at"] > v["last_completed_at"]):
            v["last_completed_at"] = ex["completed_at"]
    out = []
    for v in sorted(by_vessel.values(), key=lambda x: x["vessel"]):
        v["running_min"] = round(v["running_min"], 2)
        v["downtime_min"] = round(v["downtime_min"], 2)
        v["planned_min"] = round(v["planned_min"], 2)
        v["variance_min"] = round(v["running_min"] - v["planned_min"], 2)
        # Machine running time over the wall-clock time its batches were in progress
        v["utilization_pct"] = round(v["running_min"] / v["elapsed_min"] * 100, 1) if v["elapsed_min"] else None
        out.append(v)
    return out


def _payload(db: Session) -> Dict[str, Any]:
    now = time_sync.utc_now()
    open_s = _open_session(db)
    last_s = db.query(ProductionClockSession).order_by(ProductionClockSession.id.desc()).first()
    sessions = db.query(ProductionClockSession).order_by(ProductionClockSession.id.desc()).limit(20).all()
    executions = [_execution_dict(ex, now) for ex in db.query(BatchExecution).order_by(BatchExecution.id).all()]
    return {
        "server_now_utc": _iso(now),
        "time": time_sync.status(),
        "display_timezone": "Asia/Kolkata",
        "clock": {
            "status": "RUNNING" if open_s else "STOPPED",
            "session_id": last_s.id if last_s else None,
            "started_at": _iso(last_s.started_at) if last_s else None,
            "stopped_at": _iso(last_s.stopped_at) if last_s else None,
            "sessions": [
                {"id": s.id, "started_at": _iso(s.started_at), "stopped_at": _iso(s.stopped_at),
                 "time_source": s.time_source}
                for s in sessions
            ],
        },
        "executions": executions,
        "vessel_metrics": _vessel_metrics(executions),
    }


# ----------------------------------------------------------------------------
# Endpoints
# ----------------------------------------------------------------------------
@router.get("")
def get_tracking(db: Session = Depends(get_db)):
    return _payload(db)


@router.post("/clock/start")
def start_clock(db: Session = Depends(get_db)):
    with _write_lock:
        if _open_session(db):
            raise HTTPException(status_code=409, detail="The production clock is already running")
        db.add(ProductionClockSession(started_at=time_sync.utc_now(), time_source=time_sync.status()["source"]))
        db.commit()
    return _payload(db)


@router.post("/clock/stop")
def stop_clock(db: Session = Depends(get_db)):
    with _write_lock:
        s = _open_session(db)
        if not s:
            raise HTTPException(status_code=409, detail="The production clock is already stopped")
        s.stopped_at = time_sync.utc_now()
        db.commit()
    return _payload(db)


def _get_execution(db: Session, uid: str) -> Optional[BatchExecution]:
    return db.query(BatchExecution).filter(BatchExecution.batch_uid == uid).first()


@router.post("/batch/{uid}/start")
def start_batch(uid: str, db: Session = Depends(get_db)):
    """START the first time, RESTART after a STOP (downtime is recorded)."""
    with _write_lock:
        now = time_sync.utc_now()
        ex = _get_execution(db, uid)
        if ex is None:
            # Under the plan lock, so a re-plan can't replace this batch between the lookup
            # and the lock being recorded (which would orphan the execution record)
            with vp.plan_lock:
                batch = vp.find_batch_by_uid(uid)
                if batch is None:
                    raise HTTPException(status_code=404, detail="Batch not found in the plan")
                planned_start = vp.PLAN_BASE_TIME + timedelta(minutes=batch.get("start_minutes", 0))
                ex = BatchExecution(
                    batch_uid=uid, batch_id=batch.get("id"), vessel=batch["vessel"], order_no=batch["order"],
                    shade=batch.get("shade"), batch_no=batch.get("batch_no"), batch_kg=batch.get("batch_kg"),
                    planned_start=planned_start, planned_minutes=batch.get("duration_minutes"),
                    status="RUNNING", first_started_at=now, updated_at=now,
                )
                ex.segments.append(ExecutionSegment(started_at=now, is_restart=False, downtime_before_sec=0.0))
                db.add(ex)
                db.commit()
                vp.set_execution_status(uid, "RUNNING")  # locks the batch in the plan
        elif ex.status == "RUNNING":
            raise HTTPException(status_code=409, detail=f"{ex.order_no} on {ex.vessel} is already running")
        elif ex.status == "COMPLETED":
            raise HTTPException(status_code=409, detail=f"{ex.order_no} on {ex.vessel} is already completed")
        else:  # PAUSED -> RESTART
            last_stop = ex.segments[-1].stopped_at if ex.segments else now
            ex.segments.append(ExecutionSegment(
                started_at=now, is_restart=True,
                downtime_before_sec=max(0.0, (now - last_stop).total_seconds()),
            ))
            ex.status = "RUNNING"
            ex.updated_at = now
            db.commit()
            vp.set_execution_status(uid, "RUNNING")
    vp.on_production_event()
    return _payload(db)


@router.post("/batch/{uid}/stop")
def stop_batch(uid: str, db: Session = Depends(get_db)):
    with _write_lock:
        ex = _get_execution(db, uid)
        if ex is None:
            raise HTTPException(status_code=409, detail="This batch has not been started")
        if ex.status != "RUNNING":
            raise HTTPException(status_code=409, detail=f"{ex.order_no} on {ex.vessel} is not running ({ex.status.lower()})")
        now = time_sync.utc_now()
        ex.segments[-1].stopped_at = now
        ex.segments[-1].stop_reason = "stop"
        ex.status = "PAUSED"
        ex.updated_at = now
        db.commit()
        vp.set_execution_status(uid, "PAUSED")
    vp.on_production_event()
    return _payload(db)


@router.post("/batch/{uid}/complete")
def complete_batch(uid: str, db: Session = Depends(get_db)):
    with _write_lock:
        ex = _get_execution(db, uid)
        if ex is None:
            raise HTTPException(status_code=409, detail="This batch has not been started")
        if ex.status == "COMPLETED":
            raise HTTPException(status_code=409, detail=f"{ex.order_no} on {ex.vessel} is already completed")
        now = time_sync.utc_now()
        if ex.status == "RUNNING":
            ex.segments[-1].stopped_at = now
            ex.segments[-1].stop_reason = "complete"
        ex.status = "COMPLETED"
        ex.completed_at = now
        ex.updated_at = now
        db.commit()
        vp.set_execution_status(uid, "COMPLETED")
    vp.on_production_event()
    return _payload(db)
