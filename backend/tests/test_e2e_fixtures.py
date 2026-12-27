"""Every staging e2e case can find its fixtures, checked before the suite reaches staging."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Final

BACKEND: Final = Path(__file__).resolve().parents[1]
"""The directory the workflow runs the suite from."""


def test_every_e2e_case_finds_its_fixtures() -> None:
    """Pytest plans the setup of Waxtrail's own staging cases without running a fixture or a case.

    The shared cases in `test_shared.py` are left out: they read the live environment to be collected.
    """
    environment = {name: value for name, value in os.environ.items() if not name.startswith(("PYTEST_", "COV_"))}
    plan = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--setup-plan",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "--ignore=e2e/test_shared.py",
            "e2e",
        ],
        cwd=BACKEND,
        env={**environment, "E2E_ENVIRONMENT": "staging"},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert plan.returncode == 0, plan.stdout[-4000:] + plan.stderr[-2000:]
    assert "test_the_event_list_load_is_measured" in plan.stdout
