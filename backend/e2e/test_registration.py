"""Getting an account the way a person does, over the API and again in the console.

The account's address is on the e2e mailbox, which staging mails and stores for a day. The
issuer deletes only the users its e2e route makes, so each case leaves one small account and its
empty tenant on staging. The browser keeps no trace, screenshot or video.
"""

from __future__ import annotations

import secrets
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import pytest
from pydantic import SecretStr
from webbpulse.e2e.identity import login

from e2e.console_page import (
    CONSOLE_ORIGIN,
    STORED_TEXT_SCRIPT,
    ConsolePage,
    open_console,
    open_mailed_link,
    type_secret,
)
from e2e.inbound_mail import Inbox, inbound_bucket, run_address
from e2e.sign_in import (
    LOGIN_PATH,
    REFRESH_PATH,
    REGISTER_PATH,
    RESET_CONFIRM_PATH,
    RESET_PATH,
    VERIFY_PATH,
    expect,
    require_staging,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Browser
    from webbpulse.e2e import E2EEnvironment
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.gate import GateCookies

VERIFY_PAGE: Final = f"{CONSOLE_ORIGIN}/verify-email"
"""The console page a confirmation link opens."""

RESET_PAGE: Final = f"{CONSOLE_ORIGIN}/reset-password"
"""The console page a reset link opens."""


@pytest.fixture
def inbox(e2e_env: E2EEnvironment, request: pytest.FixtureRequest) -> Inbox:
    """Watch the mail sent to this run's own address.

    Args:
        e2e_env: The environment under test.
        request: Finds the AWS session, only once the run is known to need it.

    Returns:
        The inbox.
    """
    require_staging(e2e_env)
    session = request.getfixturevalue("boto3_session")
    account = session.client("sts").get_caller_identity()["Account"]
    address = run_address(f"{e2e_env.run_id}-{secrets.token_hex(4)}")
    return Inbox(session.client("s3"), inbound_bucket(account), address)


@pytest.fixture
def account_console(
    inbox: Inbox, browser: Browser, e2e_env: E2EEnvironment, gate_cookies: GateCookies | None
) -> Iterator[ConsolePage]:
    """Open the console to manage an account in.

    Args:
        inbox: Requested first, so the case skips outside staging before a browser context opens.
        browser: The run's browser.
        e2e_env: The run's environment.
        gate_cookies: The staging gate's session cookies.

    Yields:
        The console, showing the sign-in form.
    """
    _ = inbox
    with open_console(browser, e2e_env, gate_cookies, allow_account=True) as context:
        page = context.new_page()
        page.goto("/")
        yield ConsolePage(page)


def test_a_person_registers_owns_a_tenant_and_resets_the_password(anon: E2EClient, inbox: Inbox) -> None:
    """Nothing opens before the address is confirmed; afterwards the person manages their own tenant."""
    first, second = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    credentials = {"email": inbox.address, "password": first}

    registered = anon.post(REGISTER_PATH, json=credentials)
    expect("Registering", registered, HTTPStatus.FORBIDDEN)
    if registered.json().get("error_code") != "EMAIL_VERIFICATION_REQUIRED":
        pytest.fail("Registering did not ask for the address to be confirmed.", pytrace=False)
    expect("Signing in unconfirmed", anon.post(LOGIN_PATH, json=credentials), HTTPStatus.UNAUTHORIZED)

    token = inbox.wait_for_link(VERIFY_PAGE).get_secret_value()
    expect("Confirming the address", anon.post(VERIFY_PATH, json={"token": token}), HTTPStatus.OK)
    expect("Confirming it twice", anon.post(VERIFY_PATH, json={"token": token}), HTTPStatus.BAD_REQUEST)

    session = login(anon, inbox.address, first, login_path=LOGIN_PATH, refresh_path=REFRESH_PATH, ephemeral=True)
    expect("Reading their own tenant", session.client.get("/v1/me"), HTTPStatus.OK)
    keys = session.client.get("/v1/api-keys")
    expect("Listing its keys as the owner", keys, HTTPStatus.OK)
    if keys.json().get("items") != []:
        pytest.fail("A new tenant already had an API key.", pytrace=False)

    expect("Asking for a reset", anon.post(RESET_PATH, json={"email": inbox.address}), HTTPStatus.OK)
    reset = {"token": inbox.wait_for_link(RESET_PAGE).get_secret_value(), "new_password": second}
    expect("Resetting the password", anon.post(RESET_CONFIRM_PATH, json=reset), HTTPStatus.OK)
    expect("The old password", anon.post(LOGIN_PATH, json=credentials), HTTPStatus.UNAUTHORIZED)
    login(anon, inbox.address, second, login_path=LOGIN_PATH, refresh_path=REFRESH_PATH, ephemeral=True)


def test_a_person_gets_an_account_and_resets_the_password_in_the_console(
    account_console: ConsolePage, inbox: Inbox
) -> None:
    """Sign-up, the mailed links, sign-in, a reload, sign-out and a reset all work in the browser."""
    first, second = SecretStr(secrets.token_urlsafe(24)), SecretStr(secrets.token_urlsafe(24))
    page = account_console.page
    account_menu = page.get_by_role("button", name=inbox.address)

    page.get_by_role("link", name="Create an account").click()
    account_console.submit_account(inbox.address, first, "Create account")
    page.get_by_role("heading", name="Check your email").wait_for(state="visible")

    open_mailed_link(page, VERIFY_PAGE, inbox.wait_for_link(VERIFY_PAGE))
    page.get_by_text("Your address is confirmed").wait_for(state="visible")
    account_console.submit_account(inbox.address, first, "Sign in")
    account_menu.wait_for(state="visible")

    stored = str(page.evaluate(STORED_TEXT_SCRIPT))
    kept = first.get_secret_value() in stored or "token" in stored
    del stored
    if kept:
        pytest.fail("The console kept the password or a token where the page can read it back.", pytrace=False)

    page.reload()
    page.get_by_role("button", name="Your account").click()
    page.get_by_role("menuitem", name="Sign out").click()

    page.get_by_role("link", name="Forgot your password?").click()
    page.get_by_label("Email").fill(inbox.address)
    page.get_by_role("button", name="Send a reset link").click()
    page.get_by_role("status").filter(has_text="If that address has").wait_for(state="visible")

    open_mailed_link(page, RESET_PAGE, inbox.wait_for_link(RESET_PAGE))
    type_secret(page.get_by_label("New password"), second, "new password")
    type_secret(page.get_by_label("Repeat the password"), second, "repeated password")
    page.get_by_role("button", name="Save password").click()
    page.get_by_text("Your new password is saved").wait_for(state="visible")

    account_console.submit_account(inbox.address, first, "Sign in")
    page.get_by_role("alert").filter(has_text="Sign-in failed").wait_for(state="visible")
    account_console.submit_account(inbox.address, second, "Sign in")
    account_menu.wait_for(state="visible")
