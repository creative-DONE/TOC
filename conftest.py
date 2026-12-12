"""pytest from the project root. Isolation (temporary DB, plan state and exports) is set up
by backend/testing_isolation.py before the app is imported; see that module."""
import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

import testing_isolation  # noqa: E402

testing_isolation.activate()
testing_isolation.bootstrap_database()  # also verifies nothing points at live data

from testing_isolation import _no_live_execution_records, db  # noqa: E402,F401  (fixtures)
