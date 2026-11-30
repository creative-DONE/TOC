import os
import sys
import tempfile
from pathlib import Path
import pytest

# Keep tests away from the real saved plan (data/vessel_planning_state.json)
os.environ.setdefault(
    "VESSEL_PLANNING_STATE_FILE",
    str(Path(tempfile.mkdtemp(prefix="vp-test-")) / "state.json"),
)
# No network calls to Google's clock during tests
os.environ.setdefault("TIME_SYNC_DISABLED", "1")

backend_dir = Path(__file__).resolve().parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from app.db.database import SessionLocal, engine, Base
import app.models  # noqa: F401  (registers all ORM models on Base)


def _bootstrap_database():
    """Create schema and seed data so tests work on a fresh checkout (no .db file yet)."""
    from app.db.seed_data import seed_factory_data
    from app.services.scheduler_service import SchedulerService
    from app.models.schedule_models import ProductionSchedule

    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    try:
        seed_factory_data(session)
        if not session.query(ProductionSchedule).first():
            SchedulerService(session).generate_full_schedule()
    finally:
        session.close()


_bootstrap_database()

@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()
