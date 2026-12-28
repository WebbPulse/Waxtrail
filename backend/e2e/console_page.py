"""The hosted console as a reader uses it: sign in with a key, list events, open one, check the chain.

The API key is a secret in a public log. It is typed only through `type_key`, which reports a
failure without Playwright's call log, because that log quotes the text it was typing.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pytest
from playwright.sync_api import Error as PlaywrightError
from webbpulse.e2e.browser import ReadOnlyRouteGuard

from e2e.isolation_tenants import ORGANIZATION_ID

if TYPE_CHECKING:
    from collections.abc import Mapping

    from playwright.sync_api import BrowserContext, Locator, Page, Route
    from pydantic import SecretStr

STAGING_CONSOLE_ORIGIN: Final = "https://app.staging.waxtrail.dev"
"""Where staging serves the console."""


def console_origin(environment: Mapping[str, str]) -> str:
    """Read where the run's console is, which is also the origin it calls the API on.

    Args:
        environment: The process environment.

    Returns:
        The origin without a trailing slash, staging's when the run names none.
    """
    return environment.get("E2E_WEB_BASE_URL", "").strip().rstrip("/") or STAGING_CONSOLE_ORIGIN


CONSOLE_ORIGIN: Final = console_origin(os.environ)
"""Where the console under test is."""

EVENTS_PATH: Final = f"/organizations/{ORGANIZATION_ID}/events"
"""The event list of the organization both test tenants recorded their seed event under."""

API_PREFIX: Final = f"{CONSOLE_ORIGIN}/v1/"
"""What every API request the console makes starts with."""

STORED_TEXT_SCRIPT: Final = (
    "() => JSON.stringify([{...localStorage}, {...sessionStorage}, document.cookie, location.href])"
)
"""Reads everything the page could have written the key to and could read back."""


def is_console_api_call(method: str, url: str) -> bool:
    """Whether a request is the console reading the API rather than loading its own files.

    Args:
        method: The HTTP method.
        url: The request URL.

    Returns:
        True for an API request that is not a preflight.
    """
    return method != "OPTIONS" and url.startswith(API_PREFIX)


def refuse_writes(context: BrowserContext) -> None:
    """Abort every request the context sends the console's API that could change something.

    Playwright stores its wrapper on the handler it is given, or on the object a method is bound
    to, and `ReadOnlyRouteGuard` is frozen (PLAT-891). Plain functions take the wrapper instead.

    Args:
        context: The browser context, before it opens a page.
    """
    guard = ReadOnlyRouteGuard.for_api(CONSOLE_ORIGIN)

    def is_guarded(url: str) -> bool:
        """Whether a request goes to the console's origin."""
        return guard.matches(url)

    def refuse(route: Route) -> None:
        """Continue a read and abort a write."""
        guard(route)

    context.route(is_guarded, refuse)


@dataclass(frozen=True)
class ConsolePage:
    """One browser tab on the console.

    Attributes:
        page: The Playwright page.
    """

    page: Page

    @property
    def key_field(self) -> Locator:
        """The sign-in form's API key field."""
        return self.page.get_by_label("API key")

    @property
    def rows(self) -> Locator:
        """The buttons that open the listed events."""
        return self.page.locator("[data-seq] button")

    @property
    def open_event(self) -> Locator:
        """The pane showing the open event."""
        return self.page.get_by_role("complementary", name="Open event")

    def type_key(self, key: SecretStr) -> None:
        """Type a key without letting a failure quote it.

        Args:
            key: The API key.
        """
        self.key_field.wait_for(state="visible")
        failed = False
        try:
            self.key_field.fill(key.get_secret_value())
        except PlaywrightError:
            failed = True
        if failed:
            pytest.fail("The API key could not be typed into the sign-in form.", pytrace=False)

    def sign_in(self, key: SecretStr) -> None:
        """Type a key and submit the form.

        Args:
            key: The API key.
        """
        self.type_key(key)
        self.page.get_by_role("button", name="Open", exact=True).click()

    def wait_for_events(self) -> None:
        """Wait until the list shows at least one event."""
        self.rows.first.wait_for(state="visible")
