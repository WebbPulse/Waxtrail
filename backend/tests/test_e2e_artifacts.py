"""Where the e2e suite writes browser traces, which must never be the uploaded directory."""

from __future__ import annotations

from pathlib import Path

from e2e.conftest import browser_artifacts_dir as artifacts_fixture

BACKEND = Path(__file__).resolve().parents[1]
"""The directory the workflow runs the suite from and publishes traces under."""

browser_artifacts_dir = artifacts_fixture
"""The e2e suite's fixture, made visible to this module."""


def test_browser_artifacts_stay_out_of_the_published_directory(browser_artifacts_dir: Path) -> None:
    """Traces go to a temporary directory outside the backend."""
    assert browser_artifacts_dir.is_dir()
    assert not browser_artifacts_dir.resolve().is_relative_to(BACKEND)
