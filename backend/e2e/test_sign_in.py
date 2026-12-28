"""Signing in, refreshing and signing out on the deployed issuer, as a user made for the run."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from webbpulse.e2e.identity import login, logout, refresh

from e2e.sign_in import (
    LOGIN_PATH,
    LOGOUT_PATH,
    REFRESH_PATH,
    SESSIONS_PATH,
    expect,
    require_staging,
    sign_admin_token,
    temporary_user,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from webbpulse.e2e import E2EEnvironment
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.ephemeral import Credentials


@pytest.fixture(scope="module")
def person(e2e_env: E2EEnvironment, anon: E2EClient, request: pytest.FixtureRequest) -> Iterator[Credentials]:
    """Create the user these cases sign in as.

    Args:
        e2e_env: The environment under test.
        anon: The client with no credential.
        request: Finds the AWS session, only once the run is known to need it.

    Yields:
        The user's address and password.
    """
    require_staging(e2e_env)
    kms = request.getfixturevalue("boto3_session").client("kms")
    with temporary_user(
        anon, run_id=f"{e2e_env.run_id}-sign-in", admin_token=sign_admin_token(e2e_env, kms)
    ) as credentials:
        yield credentials


def test_a_person_signs_in_refreshes_and_signs_out(anon: E2EClient, person: Credentials) -> None:
    """The refresh cookie is replaced on each refresh and stops working at sign-out."""
    session = login(
        anon, person.email, person.password, login_path=LOGIN_PATH, refresh_path=REFRESH_PATH, ephemeral=True
    )
    first = dict(session.refresh_cookies)
    listed = session.client.get(SESSIONS_PATH)

    refreshed = refresh(session)
    rotated = dict(session.refresh_cookies) != first
    ended = logout(session, logout_path=LOGOUT_PATH)
    after = refresh(session)

    if not first:
        pytest.fail("Signing in set no refresh cookie.", pytrace=False)
    if not rotated:
        pytest.fail("Refreshing did not replace the refresh cookie.", pytrace=False)
    expect("Listing the sessions", listed, HTTPStatus.OK)
    expect("Refreshing", refreshed, HTTPStatus.OK)
    expect("Signing out", ended, HTTPStatus.OK)
    expect("Refreshing after signing out", after, HTTPStatus.UNAUTHORIZED)


def test_a_wrong_password_is_refused(anon: E2EClient, person: Credentials) -> None:
    """A wrong password gets no session."""
    response = anon.post(LOGIN_PATH, json={"email": person.email, "password": "not-this-persons-password"})

    expect("The wrong password", response, HTTPStatus.UNAUTHORIZED)
    if "set-cookie" in response.headers:
        pytest.fail("A refused sign-in set a cookie.", pytrace=False)
