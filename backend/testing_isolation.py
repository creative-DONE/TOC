"""Isolation for every automated test run: pytest (from any folder), test_e2e.py, run_tests.py.

Call activate() BEFORE importing anything from `app`. It points the whole app at a
throw-away data folder (database, vessel-planning state, Excel/PDF exports), so tests can
never touch data/textile_production.db, data/vessel_planning_state.json or data/exports.
app.config additionally refuses live paths while tests run (fail-safe guard).
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
LIVE_DATA_DIR = (BACKEND_DIR.parent / "data").resolve()
_bootstrapped = False


def _is_live(path: Path) -> bool:
    p = Path(path).resolve()
    return p == LIVE_DATA_DIR or LIVE_DATA_DIR in p.parents


def activate() -> Path:
    """Redirect all app data to a temporary folder (idempotent within one process)."""
    if os.environ.get("PRIME_TEST_MODE") == "1" and os.environ.get("PRIME_DATA_DIR"):
        data = Path(os.environ["PRIME_DATA_DIR"])
    else:
        if "app.config" in sys.modules:
            raise RuntimeError("testing_isolation.activate() must run before the app is imported")
        root = Path(tempfile.mkdtemp(prefix="prime-test-"))
        atexit.register(shutil.rmtree, root, True)
        data = root / "data"
        (data / "exports").mkdir(parents=True)
    if _is_live(data):
        raise RuntimeError(f"Test data folder must not be the live data folder: {data}")
    os.environ["PRIME_TEST_MODE"] = "1"
    os.environ["PRIME_DATA_DIR"] = str(data)
    os.environ["PRIME_DATABASE_URL"] = f"sqlite:///{(data / 'textile_production.db').as_posix()}"
    os.environ["VESSEL_PLANNING_STATE_FILE"] = str(data / "vessel_planning_state.json")
    os.environ["TIME_SYNC_DISABLED"] = "1"  # no network calls to Google's clock
    # earlier-phase tests run the deterministic greedy planner; CP-SAT tests opt in
    os.environ.setdefault("VP_OPTIMIZER_DEFAULT", "greedy")
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    return data


def assert_isolated() -> None:
    """Verify the imported app really uses the temporary data (raises otherwise)."""
    from app import config
    from app.db import database
    db_path = database.engine.url.database
    checks = {"database": db_path, "exports": config.EXPORTS_DIR,
              "state": os.environ.get("VESSEL_PLANNING_STATE_FILE", "")}
    for what, p in checks.items():
        if not p or _is_live(Path(p)):
            raise RuntimeError(f"Test isolation failed: {what} points at live data ({p})")


def bootstrap_database() -> None:
    """Create the schema and seed sample factory data in the temporary database (once)."""
    global _bootstrapped
    if _bootstrapped:
        return
    assert_isolated()
    from app.db.database import SessionLocal, engine, Base
    import app.models  # noqa: F401  (registers all ORM models on Base)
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
    _bootstrapped = True


# ---- shared pytest fixtures (imported by both conftest.py files) --------------------------
try:
    import pytest
except ImportError:  # plain-script runners don't need fixtures
    pytest = None

if pytest is not None:
    @pytest.fixture(autouse=True)
    def _no_live_execution_records(monkeypatch):
        """Planner locking reads no execution records unless a test binds its own database."""
        from app.routers import vessel_planning as vp
        monkeypatch.setattr(vp, "_execution_status_provider", lambda: {})
        monkeypatch.setattr(vp, "_execution_progress_provider", lambda: {})

    @pytest.fixture
    def db():
        from app.db.database import SessionLocal
        session = SessionLocal()
        yield session
        session.close()
