"""The console's own origin, where CloudFront serves the app and proxies `/v1/*` to the API.

CloudFront passes `/v1/*` through without a check of its own, so on staging the API's access
gate is what must refuse a visitor who has not signed in. These cases ask as such a visitor:
no gate header, no session cookie and no API key. They only read.
"""

from __future__ import annotations

import os
from http import HTTPStatus
from typing import Final

import httpx
import pytest

CONSOLE_ORIGINS: Final = {
    "staging": "https://app.staging.waxtrail.dev",
    "production": "https://app.waxtrail.dev",
}
"""Where each deployed environment serves the console."""

GATED_READS: Final = ("/v1/events", "/v1/verify", "/v1/api-keys")
"""API reads the console makes on its own origin."""

EVENT_QUERY: Final = {"organization_id": "isolation-e2e"}
"""A query the event routes accept, so a missing gate cannot be mistaken for a validation error."""

TIMEOUT_SECONDS: Final = 30.0
"""How long one request may take."""


def deployed_environment() -> str:
    """Return the environment under test, or skip where no console is hosted.

    Returns:
        `staging` or `production`.
    """
    environment = os.environ.get("E2E_ENVIRONMENT", "").strip().lower()
    if environment not in CONSOLE_ORIGINS:
        pytest.skip("Only staging and production host the console.")
    return environment


def anonymous_get(origin: str, path: str, params: dict[str, str] | None = None) -> httpx.Response:
    """Request a path as a visitor with no credential of any kind.

    Args:
        origin: The console's origin.
        path: The path to read.
        params: The query, if any.

    Returns:
        The response, with redirects left unfollowed.
    """
    return httpx.get(f"{origin}{path}", params=params, follow_redirects=False, timeout=TIMEOUT_SECONDS)


@pytest.mark.parametrize("path", GATED_READS)
def test_an_anonymous_api_call_through_the_console_is_refused(path: str) -> None:
    """The staging gate refuses the call, and production's API asks for a key."""
    environment = deployed_environment()
    response = anonymous_get(CONSOLE_ORIGINS[environment], path, EVENT_QUERY)
    expected = HTTPStatus.FORBIDDEN if environment == "staging" else HTTPStatus.UNAUTHORIZED
    if response.status_code != expected:
        pytest.fail(f"{path} answered {response.status_code}, not {expected}")


def test_the_staging_console_sends_an_anonymous_visitor_to_sign_in() -> None:
    """No page of the staging console is served without a staging session."""
    environment = deployed_environment()
    if environment != "staging":
        pytest.skip("Only staging sits behind the access gate.")
    response = anonymous_get(CONSOLE_ORIGINS[environment], "/")
    location = response.headers.get("location", "")
    if response.status_code != HTTPStatus.FOUND or not location.startswith("/_auth/login"):
        pytest.fail(f"/ answered {response.status_code} instead of a redirect to sign in")
