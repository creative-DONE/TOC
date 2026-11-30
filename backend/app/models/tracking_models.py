"""Production execution tracking (an additional layer over the vessel plan).

All timestamps are stored as naive UTC datetimes; the API adds the "Z" suffix and the
frontend displays them in Asia/Kolkata. Nothing here changes the planned schedule.
"""
from datetime import datetime
from sqlalchemy import Column, Integer, String, Float, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import relationship
from app.db.database import Base


class ProductionClockSession(Base):
    """One START .. STOP period of the overall production clock (the main red line)."""
    __tablename__ = "production_clock_sessions"

    id = Column(Integer, primary_key=True, index=True)
    started_at = Column(DateTime, nullable=False)          # UTC
    stopped_at = Column(DateTime, nullable=True)           # UTC; NULL while running
    time_source = Column(String(20), default="server")     # "google" or "server"


class BatchExecution(Base):
    """Actual shop-floor execution of one planned batch (independent of the main clock)."""
    __tablename__ = "batch_executions"

    id = Column(Integer, primary_key=True, index=True)
    batch_uid = Column(String(40), nullable=False, unique=True, index=True)
    batch_id = Column(Integer, nullable=True)              # plan id when started (ids can be reused)
    vessel = Column(String(20), nullable=False)
    order_no = Column(String(50), nullable=False)
    shade = Column(String(100), nullable=True)
    batch_no = Column(Integer, nullable=True)
    batch_kg = Column(Float, nullable=True)
    planned_start = Column(DateTime, nullable=True)        # plan (factory local time), snapshot
    planned_minutes = Column(Float, nullable=True)
    status = Column(String(20), nullable=False, default="RUNNING")  # RUNNING / PAUSED / COMPLETED
    first_started_at = Column(DateTime, nullable=True)     # UTC
    completed_at = Column(DateTime, nullable=True)         # UTC
    updated_at = Column(DateTime, default=datetime.utcnow)

    segments = relationship(
        "ExecutionSegment", back_populates="execution",
        order_by="ExecutionSegment.started_at", cascade="all, delete-orphan",
    )


class ExecutionSegment(Base):
    """One continuous running period of a batch. Gaps between segments are downtime."""
    __tablename__ = "execution_segments"

    id = Column(Integer, primary_key=True, index=True)
    execution_id = Column(Integer, ForeignKey("batch_executions.id"), nullable=False, index=True)
    started_at = Column(DateTime, nullable=False)          # UTC (start or restart)
    stopped_at = Column(DateTime, nullable=True)           # UTC; NULL while running
    is_restart = Column(Boolean, default=False)
    downtime_before_sec = Column(Float, default=0.0)       # pause length before this restart
    stop_reason = Column(String(100), nullable=True)       # "stop" or "complete"

    execution = relationship("BatchExecution", back_populates="segments")
