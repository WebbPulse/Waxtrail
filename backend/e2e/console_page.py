"""The hosted console as a person uses it: sign in with a key or an account, list events, open one.

API keys, passwords and mailed tokens are secrets in a public log. They are typed and opened only
through `type_secret` and `open_mailed_link`, which report a failure without Playwright's call log,
because that log quotes the text it was typing and the address it was opening.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pytest
from playwright.sync_api import Error as PlaywrightError
from webbpulse.e2e.browser import ReadOnlyRouteGuard

from e2e.isolation_tenants import ORGANIZATION_ID

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from playwright.sync_api import Browser, BrowserContext, Locator, Page, Route, ViewportSize
    from pydantic import SecretStr
    from webbpulse.e2e import E2EEnvironment
    from webbpulse.e2e.gate import GateCookies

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

IDENTITY_PREFIX: Final = f"{API_PREFIX}identity/"
"""What every request about the account itself starts with."""

VIEWPORT: Final[ViewportSize] = {"width": 1440, "height": 900}
"""The desktop viewport every case opens in."""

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


def refuse_writes(context: BrowserContext, *, allow_account: bool = False) -> None:
    """Abort every request the context sends the console's API that could change something.

    Playwright stores its wrapper on the handler it is given, or on the object a method is bound
    to, and `ReadOnlyRouteGuard` is frozen (PLAT-891). Plain functions take the wrapper instead.

    Args:
        context: The browser context, before it opens a page.
        allow_account: Lets the identity routes through, for a case that manages its own account.
    """
    guard = ReadOnlyRouteGuard.for_api(CONSOLE_ORIGIN)

    def is_guarded(url: str) -> bool:
        """Whether a request goes to the console's origin."""
        return guard.matches(url) and not (allow_account and url.startswith(IDENTITY_PREFIX))

    def refuse(route: Route) -> None:
        """Continue a read and abort a write."""
        guard(route)

    context.route(is_guarded, refuse)


@contextmanager
def open_console(
    browser: Browser, target: E2EEnvironment, gate_cookies: GateCookies | None, *, allow_account: bool = False
) -> Iterator[BrowserContext]:
    """Open a fresh browser past the staging gate that keeps no trace and never writes events or keys.

    Args:
        browser: The run's browser.
        target: The environment under test.
        gate_cookies: The staging gate's session cookies.
        allow_account: Lets the identity routes through.

    Yields:
        The context, signed out of the console.
    """
    if gate_cookies is None and not target.is_local:
        pytest.fail("Staging gates the console, but the run has no gate cookies.")
    context = browser.new_context(base_url=CONSOLE_ORIGIN, viewport=VIEWPORT)
    try:
        context.set_default_timeout(target.browser_timeout_ms)
        if gate_cookies is not None:
            context.add_cookies(gate_cookies.as_playwright_cookies())  # pyright: ignore[reportArgumentType]
        refuse_writes(context, allow_account=allow_account)
        yield context
    finally:
        context.close()


def without_call_log(action: Callable[[], object], problem: str) -> None:
    """Run a browser action whose failure would quote a secret, and fail with a plain sentence.

    Args:
        action: The action.
        problem: What to report when it fails.
    """
    failed = False
    try:
        action()
    except PlaywrightError:
        failed = True
    if failed:
        pytest.fail(problem, pytrace=False)


def type_secret(field: Locator, secret: SecretStr, name: str) -> None:
    """Type a secret without letting a failure quote it.

    Args:
        field: The field to fill.
        secret: The text.
        name: What the field holds, for the report.
    """
    field.wait_for(state="visible")
    without_call_log(lambda: field.fill(secret.get_secret_value()), f"The {name} could not be typed.")


def open_mailed_link(page: Page, address: str, token: SecretStr) -> None:
    """Open a mailed link without letting a failure quote its token.

    Args:
        page: The browser tab.
        address: The console page the link opens.
        token: The token in the link.
    """
    without_call_log(
        lambda: page.goto(f"{address}?token={token.get_secret_value()}"), "The mailed link could not be opened."
    )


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

    def sign_in(self, key: SecretStr) -> None:
        """Type a key and submit the form.

        Args:
            key: The API key.
        """
        type_secret(self.key_field, key, "API key")
        self.page.get_by_role("button", name="Open", exact=True).click()

    def wait_for_events(self) -> None:
        """Wait until the list shows at least one event."""
        self.rows.first.wait_for(state="visible")

    def submit_account(self, email: str, password: SecretStr, button: str) -> None:
        """Fill in the email and password of the form on show and submit it.

        Args:
            email: The address.
            password: The password.
            button: The form's button.
        """
        self.page.get_by_label("Email").fill(email)
        type_secret(self.page.get_by_label("Password"), password, "password")
        self.page.get_by_role("button", name=button, exact=True).click()
