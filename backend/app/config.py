import os
import sys
from pathlib import Path
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent.parent.parent
LIVE_DATA_DIR = (BASE_DIR / "data").resolve()  # live production data: DB, plan state, exports


def running_automated_tests() -> bool:
    """True inside pytest or a test runner (testing_isolation.activate sets PRIME_TEST_MODE)."""
    return os.environ.get("PRIME_TEST_MODE") == "1" or "pytest" in sys.modules


def guard_not_live(path, what: str) -> None:
    """Fail-safe: automated tests must never read or write live production data."""
    if not running_automated_tests():
        return
    p = Path(path).resolve()
    if p == LIVE_DATA_DIR or LIVE_DATA_DIR in p.parents:
        raise RuntimeError(
            f"Refusing to use live production {what} during automated tests: {p}. "
            f"Tests must call testing_isolation.activate() before importing the app.")


# PRIME_DATA_DIR redirects all data (DB, plan state, exports); unset in production
DATA_DIR = Path(os.environ["PRIME_DATA_DIR"]) if os.environ.get("PRIME_DATA_DIR") else BASE_DIR / "data"
guard_not_live(DATA_DIR, "data folder")
DATA_DIR.mkdir(parents=True, exist_ok=True)
EXPORTS_DIR = DATA_DIR / "exports"
EXPORTS_DIR.mkdir(exist_ok=True)

class Settings(BaseModel):
    PROJECT_NAME: str = "TOC Textile Colouring Production Scheduler"
    VERSION: str = "2.0.0"
    DATABASE_URL: str = os.environ.get("PRIME_DATABASE_URL") or f"sqlite:///{DATA_DIR / 'textile_production.db'}"
    
    # 7-Day Advance Planning Rule
    ADVANCE_PLANNING_DAYS: int = 7
    
    # Freeze Windows (Hours from reference time)
    FREEZE_TODAY_HOURS: int = 24        # Locked
    FREEZE_TOMORROW_HOURS: int = 48     # Mostly locked
    FREEZE_LIMITED_HOURS: int = 72      # Limited changes
    FREEZE_MODERATE_HOURS: int = 168    # 7 days: Moderate optimization
    
    # TOC Buffers
    DEFAULT_DRUM_BUFFER_HOURS: float = 4.0      # Safety buffer before bottleneck
    DEFAULT_SHIPPING_BUFFER_HOURS: float = 12.0  # Safety buffer before delivery
    DEFAULT_MATERIAL_BUFFER_DAYS: float = 2.0   # Safety buffer on material arrival
    
    # WIP Limits
    MAX_WIP_KG_PRE_DYEING: float = 1500.0
    MAX_WIP_KG_POST_DYEING: float = 2000.0
    
    # Factory Utility Limits (per hour)
    MAX_WATER_CAPACITY_M3_HR: float = 25.0
    MAX_STEAM_CAPACITY_KG_HR: float = 4000.0
    MAX_ELECTRICITY_KW: float = 650.0
    MAX_EFFLUENT_M3_HR: float = 22.0
    
    # Standard Unit Cost Rates (in INR/Units)
    COST_MACHINE_OPERATING_HR: float = 1200.0
    COST_LABOUR_REGULAR_HR: float = 250.0
    COST_LABOUR_OVERTIME_HR: float = 450.0
    COST_WATER_PER_M3: float = 45.0
    COST_STEAM_PER_KG: float = 3.5
    COST_POWER_PER_KWH: float = 9.0
    COST_CHANGEOVER_WATER_PENALTY: float = 500.0
    COST_LATE_DELIVERY_PENALTY_PER_HR: float = 2000.0

settings = Settings()
