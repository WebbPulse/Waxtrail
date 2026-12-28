"""The console, driven in a real browser as a dedicated test tenant, on staging or a local stack.

A test tenant signs in with a key created for the run that can only read events, sees its seeded
event, opens it and checks the whole chain. The browser context refuses every write to the API,
keeps no trace and saves no screenshot, so the key reaches neither the events table nor an
artifact. Production has no test tenant and skips these cases.

The console holds the key in memory only, so every cold page load starts at the sign-in form.
The page budget therefore measures what a reader waits for on a shared link: the form, the key
check and the event list. Its LCP is the sign-in form's, because browsers stop reporting LCP at
the first input. The shared workflow reports both numbers and fails on neither.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest
from playwright.sync_api import expect
from pydantic import SecretStr

from e2e.console_page import (
    CONSOLE_ORIGIN,
    EVENTS_PATH,
    STORED_TEXT_SCRIPT,
    ConsolePage,
    is_console_api_call,
    refuse_writes,
)
from e2e.isolation_tenants import TENANT_PARAMETERS, record_own_values_once
from e2e.reader_key import temporary_reader
from e2e.tenant_credentials import tenant_credential

if TYPE_CHECKING:
    from collections.abc import Iterator

    import boto3
    from playwright.sync_api import Browser, BrowserContext, Page, ViewportSize
    from webbpulse.e2e import E2EEnvironment
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.gate import GateCookies
    from webbpulse.e2e.page_budget import PageBudgetHarness, RequestFilter

pytestmark = pytest.mark.xdist_group("console")

VIEWPORT: Final[ViewportSize] = {"width": 1440, "height": 900}
"""The desktop viewport every case opens in."""

UNKNOWN_KEY: Final = SecretStr("not-a-waxtrail-key")
"""A key no tenant holds."""


@pytest.fixture(scope="session")
def reader_key(anon: E2EClient, boto3_session: boto3.session.Session) -> Iterator[SecretStr]:
    """A key for this run that can only read a test tenant's events, or skip in production.

    The tenant's own key creates and revokes it, and goes no further than this fixture. The tenant's
    seed event is recorded first where it is missing, which is only on a fresh local stack.

    Args:
        anon: The plugin's gated client with no identity.
        boto3_session: The plugin's boto3 session, under the e2e role.

    Yields:
        The key.
    """
    tenant = tenant_credential(TENANT_PARAMETERS[0], boto3_session)
    admin = anon.unrecorded(tenant.api_key.get_secret_value())
    record_own_values_once(admin, tenant.tenant_id)
    with temporary_reader(admin) as key:
        yield key


@pytest.fixture
def console_context(
    reader_key: SecretStr, browser: Browser, e2e_env: E2EEnvironment, gate_cookies: GateCookies | None
) -> Iterator[BrowserContext]:
    """A fresh browser past the staging gate that can read the API and never write to it.

    Args:
        reader_key: Requested first, so the case skips before a browser context opens.
        browser: The run's browser.
        e2e_env: The run's environment.
        gate_cookies: The staging gate's session cookies, or None on a local stack, which has no gate.

    Yields:
        The context, signed out of the console.
    """
    _ = reader_key
    if gate_cookies is None and not e2e_env.is_local:
        pytest.fail("Staging gates the console, but the run has no gate cookies.")
    context = browser.new_context(base_url=CONSOLE_ORIGIN, viewport=VIEWPORT)
    context.set_default_timeout(e2e_env.browser_timeout_ms)
    if gate_cookies is not None:
        context.add_cookies(gate_cookies.as_playwright_cookies())  # pyright: ignore[reportArgumentType]
    refuse_writes(context)
    try:
        yield context
    finally:
        context.close()


@pytest.fixture
def console(console_context: BrowserContext) -> ConsolePage:
    """The console's event list address, opened signed out.

    Args:
        console_context: The browser context.

    Returns:
        The page, showing the sign-in form.
    """
    page = console_context.new_page()
    page.goto(EVENTS_PATH)
    return ConsolePage(page)


@pytest.fixture(scope="session")
def page_budget_request_filter() -> RequestFilter:
    """Count only API requests, which the console makes on the origin that also serves its files.

    Returns:
        The request filter.
    """
    return is_console_api_call


def test_a_reader_opens_an_event_and_checks_the_chain(console: ConsolePage, reader_key: SecretStr) -> None:
    """A key opens the event list, an event opens beside it, and the whole chain passes its check."""
    console.sign_in(reader_key)
    console.wait_for_events()

    console.rows.first.click()
    console.open_event.get_by_role("heading", name="Hash chain").wait_for(state="visible")

    console.page.get_by_role("button", name="Verify whole chain").click()
    console.page.get_by_role("status").filter(has_text="Hash check passed.").wait_for(state="visible")


def test_the_key_is_kept_nowhere_and_forgotten_on_reload(console: ConsolePage, reader_key: SecretStr) -> None:
    """After sign-in the key is in no storage, cookie or address, and a reload asks for it again."""
    console.sign_in(reader_key)
    console.wait_for_events()

    stored = str(console.page.evaluate(STORED_TEXT_SCRIPT))
    kept = reader_key.get_secret_value() in stored
    del stored
    if kept:
        pytest.fail("The console wrote the API key somewhere the page can read it back.", pytrace=False)

    console.page.reload()
    console.key_field.wait_for(state="visible")
    expect(console.rows).to_have_count(0)


def test_an_unknown_key_is_refused(console: ConsolePage) -> None:
    """A key the API does not know leaves the visitor on the sign-in form with the reason."""
    console.sign_in(UNKNOWN_KEY)

    console.page.get_by_text("That API key was not accepted").wait_for(state="visible")
    expect(console.rows).to_have_count(0)


def test_the_event_list_load_is_measured(
    console_context: BrowserContext, reader_key: SecretStr, page_budget: PageBudgetHarness
) -> None:
    """Every cold load of a shared event list link, sign-in included, is recorded for the page budget."""

    def signed_in_with_events(page: Page) -> None:
        """Sign in and wait for the list.

        Args:
            page: The page being measured.
        """
        console = ConsolePage(page)
        console.sign_in(reader_key)
        console.wait_for_events()

    page_budget.record(console_context, EVENTS_PATH, signed_in_with_events, name="events_after_sign_in")
