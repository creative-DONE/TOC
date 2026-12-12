"""Fail-safe guard: a test process pointed at live data must refuse to start.

Each case runs in a fresh subprocess deliberately configured to use a live path; the guard
must raise before any database, plan-state file or export folder is opened.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
LIVE = BACKEND.parent / "data"


def _run(env_extra, code):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("PRIME_") and k != "VESSEL_PLANNING_STATE_FILE"}
    env.update({"PRIME_TEST_MODE": "1", "TIME_SYNC_DISABLED": "1", **env_extra})
    return subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND), env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("env_extra, code", [
    ({}, "import app.config"),  # no isolation: default data folder is the live one
    ({"PRIME_DATA_DIR": str(LIVE)}, "import app.config"),
    ({"PRIME_DATA_DIR": "{tmp}", "PRIME_DATABASE_URL": f"sqlite:///{(LIVE / 'textile_production.db').as_posix()}"},
     "import app.db.database"),
    ({"PRIME_DATA_DIR": "{tmp}", "VESSEL_PLANNING_STATE_FILE": str(LIVE / "vessel_planning_state.json")},
     "import app.routers.vessel_planning"),
])
def test_live_paths_are_refused(tmp_path, env_extra, code):
    env_extra = {k: v.replace("{tmp}", str(tmp_path)) for k, v in env_extra.items()}
    r = _run(env_extra, code)
    assert r.returncode != 0
    assert "Refusing to use live production" in r.stderr


def test_current_process_is_isolated():
    import testing_isolation
    from app import config
    from app.db import database
    from app.routers import vessel_planning as vp
    testing_isolation.assert_isolated()
    live = LIVE.resolve()
    for p in (Path(database.engine.url.database), config.EXPORTS_DIR, Path(vp.STATE_FILE)):
        assert live not in p.resolve().parents and p.resolve() != live
