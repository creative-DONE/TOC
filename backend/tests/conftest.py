"""pytest from backend/ or backend/tests/ (the project-root conftest is not loaded there).
Same isolation as the root conftest: temporary DB, plan state and exports."""
import sys
from pathlib import Path

backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

import testing_isolation  # noqa: E402

testing_isolation.activate()  # no-op if the root conftest already did it
testing_isolation.bootstrap_database()

from testing_isolation import _no_live_execution_records, db  # noqa: E402,F401  (fixtures)
