"""Fixtures the `webbpulse.e2e` plugin cannot know about Waxtrail.

The OpenAPI document is built from the same factory the deployed function uses, so it
describes exactly the commit under test. The shared cases that sign in, mint a token or write
expect a standing user, which Waxtrail does not keep, so they are skipped in every environment.
`test_sign_in.py` and `test_registration.py` cover the issuer with users made for the run.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from webbpulse.e2e import E2EEnvironment

pytest_plugins = ["webbpulse.e2e", "webbpulse.e2e.page_budget"]

DOCUMENT_ENVIRONMENT: Final = {
    "TESTING": "1",
    "AWS_DEFAULT_REGION": "us-west-2",
    "DYNAMODB_TABLE_PREFIX": "waxtrail-e2e-document",
    "ENVIRONMENT": "test",
    "LOG_LEVEL": "WARNING",
}
"""Settings that let the app factory build without AWS."""

NO_SIGN_IN_REASON: Final = "Waxtrail keeps no standing user; test_sign_in.py and test_registration.py cover the issuer."

SIGN_IN_FIXTURES: Final = frozenset(
    {"api", "user_session", "stepped_up_session", "credentials", "ephemeral_user", "admin_mint_token", "minted_subject"}
)
"""Plugin fixtures that sign in or mint."""

NO_SIGN_IN_GROUPS: Final = frozenset({"TestIdentity"})
"""Plugin groups that call the API as a signed-in person, or read the issuer past the staging gate."""

SCHEMA_ONLY_PATHS: Final = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
"""Paths FastAPI adds for its own documentation, which the gateway does not route."""


def e2e_openapi_document() -> dict[str, object]:
    """Build the deployed commit's OpenAPI document, read at collection time.

    Returns:
        The document, without FastAPI's own documentation paths.
    """
    for name, value in DOCUMENT_ENVIRONMENT.items():
        os.environ.setdefault(name, value)

    from waxtrail.wiring import build_app  # noqa: PLC0415

    document = build_app().openapi()
    paths = {path: item for path, item in document.get("paths", {}).items() if path not in SCHEMA_ONLY_PATHS}
    return {"openapi": "3.1.0", "info": dict(document.get("info", {})), "paths": paths}


@pytest.fixture(scope="session")
def openapi_document() -> Mapping[str, object]:
    """Return the deployed commit's OpenAPI document.

    Returns:
        The document.
    """
    return e2e_openapi_document()


@pytest.fixture(scope="session")
def cors_request_headers() -> tuple[str, ...]:
    """Return the header names `@webbpulse/api-client` sends on a cross-origin request.

    Returns:
        The lower-case header names.
    """
    return ("authorization", "content-type", "x-request-id", "x-retry-attempt")


@pytest.fixture(scope="session")
def browser_artifacts_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Where browser traces and screenshots go: a temporary directory that is never uploaded.

    Overrides the `webbpulse.e2e.browser` fixture for SEC-88. A trace can hold the staging gate
    cookies and a session's secrets, and the shared workflow publishes
    `backend/e2e-browser-artifacts`. `E2E_BROWSER_ARTIFACTS_DIR` is ignored for the same reason.
    The override stays until Waxtrail is on the webbpulse release that closes PLAT-991.

    Args:
        tmp_path_factory: pytest's session temporary directory factory.

    Returns:
        A fresh directory under pytest's base temporary directory.
    """
    return tmp_path_factory.mktemp("e2e-browser-artifacts")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip every plugin case that signs in, mints or writes.

    Args:
        config: The pytest configuration, unused.
        items: The collected cases.
    """
    _ = config
    skip = pytest.mark.skip(reason=NO_SIGN_IN_REASON)
    for item in items:
        group = getattr(getattr(item, "cls", None), "__name__", "")
        fixtures = set(getattr(item, "fixturenames", ()))
        if group in NO_SIGN_IN_GROUPS or fixtures & SIGN_IN_FIXTURES or item.get_closest_marker("e2e_writes"):
            item.add_marker(skip)


def pytest_e2e_cleanup(env: E2EEnvironment, phase: str, created: Sequence[object]) -> None:
    """Clean up nothing, because no case writes and `reader_key` revokes the key it creates.

    Args:
        env: The environment under test, unused.
        phase: The cleanup phase, unused.
        created: What the run created, always empty.
    """
    _ = (env, phase, created)
