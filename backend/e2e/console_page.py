"""The hosted console as a reader uses it: sign in with a key, list events, open one, check the chain.

The API key is a secret in a public log. It is typed only through `type_key`, which reports a
failure without Playwright's call log, because that log quotes the text it was typing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pytest
from playwright.sync_api import Error as PlaywrightError

from e2e.isolation_tenants import ORGANIZATION_ID

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page
    from pydantic import SecretStr

CONSOLE_ORIGIN: Final = "https://app.staging.waxtrail.dev"
"""Where staging serves the console and, on the same origin, the API it reads."""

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
