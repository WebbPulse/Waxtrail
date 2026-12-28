"""Registering, confirming an address and resetting a password, with the mail kept in memory."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from webbpulse.identity.email import RecordingEmailSender
from webbpulse.identity.users import DynamoUsersRepository, User
from webbpulse.tenancy.store import DynamoOrgDirectory

from waxtrail.domains.identity import issuer
from waxtrail.domains.identity.hooks import NEW_TENANT_NAME
from waxtrail.domains.identity.issuer import build_identity_settings, registration_open
from waxtrail.settings import get_settings
from waxtrail.wiring import build_app

from .sessions import directory
from .test_issuer import DEPLOYED_ISSUER

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from httpx2 import Response
    from webbpulse.tenancy.core import Membership

ADDRESS: Final = "new-person@example.com"
"""The address each test registers."""

PASSWORD: Final = "Correct-horse-battery-1"  # noqa: S105
"""The password it registers with."""

NEW_PASSWORD: Final = "Another-long-password-2"  # noqa: S105
"""The password a reset sets."""

SENDER: Final = "Waxtrail <no-reply@staging.waxtrail.dev>"
"""The address the mail is sent from."""


@pytest.fixture
def mail(monkeypatch: pytest.MonkeyPatch) -> RecordingEmailSender:
    """Give the issuer a sender that keeps its mail in memory.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Returns:
        The sender.
    """
    sender = RecordingEmailSender()
    monkeypatch.setenv("IDENTITY_EMAIL_FROM", SENDER)
    monkeypatch.setattr(issuer, "build_email_sender", lambda _settings: sender)
    return sender


@pytest.fixture
def web(mail: RecordingEmailSender, table: object, identity_tables: None) -> Iterator[TestClient]:
    """Serve the app with registration open.

    Args:
        mail: The sender the issuer uses.
        table: The event table, created with every other table.
        identity_tables: The issuer's tables.

    Yields:
        The client.
    """
    _ = (mail, table, identity_tables)
    with TestClient(build_app()) as client:
        yield client


def register(web: TestClient, email: str = ADDRESS) -> Response:
    """Ask for an account.

    Args:
        web: The client.
        email: The address.

    Returns:
        The answer.
    """
    return web.post("/v1/identity/register", json={"email": email, "password": PASSWORD})


def sign_in(web: TestClient, password: str = PASSWORD) -> Response:
    """Sign in as the registered person.

    Args:
        web: The client.
        password: The password to try.

    Returns:
        The answer.
    """
    return web.post("/v1/identity/login", json={"email": ADDRESS, "password": password})


def link_token(mail: RecordingEmailSender, path: str) -> str:
    """Take the token out of the last link mailed to the registered person.

    Args:
        mail: The sender that kept the mail.
        path: The console page the link must open.

    Returns:
        The token.
    """
    message = mail.last_for(ADDRESS)
    assert message is not None
    (link,) = {word for word in message.text.split() if f"{path}?" in word}
    (token,) = parse_qs(urlsplit(link).query)["token"]
    return token


def confirm(web: TestClient, mail: RecordingEmailSender) -> Response:
    """Follow the last confirmation link.

    Args:
        web: The client.
        mail: The sender that kept the mail.

    Returns:
        The answer.
    """
    return web.post("/v1/identity/verify-email/confirm", json={"token": link_token(mail, "/verify-email")})


def reset(web: TestClient, mail: RecordingEmailSender) -> Response:
    """Ask for a reset link and set the new password with it.

    Args:
        web: The client.
        mail: The sender that kept the mail.

    Returns:
        The answer.
    """
    assert web.post("/v1/identity/reset", json={"email": ADDRESS}).status_code == 200
    body = {"token": link_token(mail, "/reset-password"), "new_password": NEW_PASSWORD}
    return web.post("/v1/identity/reset/confirm", json=body)


def tenants() -> Sequence[Membership]:
    """List the registered person's tenants.

    Returns:
        Their memberships.
    """
    user = DynamoUsersRepository[User](prefix=get_settings().dynamodb_table_prefix).get_by_email(ADDRESS)
    assert user is not None
    return asyncio.run(directory().orgs_for_user(user.id))


def test_a_person_registers_confirms_and_owns_a_tenant_of_their_own(
    web: TestClient, mail: RecordingEmailSender
) -> None:
    """Nothing is open to them before they confirm; afterwards they manage their own new tenant."""
    assert register(web).json()["error_code"] == "EMAIL_VERIFICATION_REQUIRED"
    assert sign_in(web).status_code == 401
    assert not tenants()

    assert confirm(web, mail).status_code == 200
    session = sign_in(web)

    assert session.status_code == 200
    headers = {"Authorization": f"Bearer {session.json()['access_token']}"}
    (membership,) = tenants()
    assert membership.role == "owner"
    me = web.get("/v1/me", headers=headers).json()
    assert me["key_id"] == f"user:{membership.user_id}"
    assert "org:manage" in me["scopes"]
    assert web.get("/v1/api-keys", headers=headers).json()["items"] == []
    org = asyncio.run(directory().get_org(membership.org_id))
    assert org is not None
    assert org.name == NEW_TENANT_NAME


def test_registering_a_taken_address_reads_the_same(web: TestClient, mail: RecordingEmailSender) -> None:
    """The answer never says whether an address has an account."""
    first = register(web)
    confirm(web, mail)
    taken = register(web)

    def told(answer: Response) -> dict[str, object]:
        """Drop the one field that differs on every request.

        Args:
            answer: The answer.

        Returns:
            Everything else the caller can see.
        """
        return {name: value for name, value in answer.json().items() if name != "request_id"}

    assert first.status_code == taken.status_code == 403
    assert told(first) == told(taken)


def test_asking_for_a_link_reads_the_same_for_an_unknown_address(web: TestClient, mail: RecordingEmailSender) -> None:
    """A confirmation or reset request answers alike whoever asks, and mails only a real account."""
    register(web)
    confirm(web, mail)
    mail.clear()

    for path in ("/v1/identity/verify-email", "/v1/identity/reset"):
        known = web.post(path, json={"email": ADDRESS})
        unknown = web.post(path, json={"email": "nobody@example.com"})
        assert known.status_code == unknown.status_code == 200, path
        assert known.json() == unknown.json(), path
    assert mail.last_for("nobody@example.com") is None


def test_a_reset_replaces_the_password_and_opens_no_second_tenant(web: TestClient, mail: RecordingEmailSender) -> None:
    """The old password stops working, and the package's second confirmation changes nothing."""
    register(web)
    confirm(web, mail)
    before = tenants()

    assert reset(web, mail).status_code == 200

    assert sign_in(web).status_code == 401
    assert sign_in(web, NEW_PASSWORD).status_code == 200
    assert tenants() == before


def test_a_link_works_once(web: TestClient, mail: RecordingEmailSender) -> None:
    """Following a confirmation link again is refused."""
    register(web)

    assert confirm(web, mail).status_code == 200
    assert confirm(web, mail).status_code == 400


def test_a_failed_tenant_leaves_the_address_unconfirmed_until_a_new_link(
    web: TestClient, mail: RecordingEmailSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody ends up confirmed without a tenant; a new link finishes the job."""
    register(web)

    async def unavailable(*_: object, **__: object) -> None:
        """Fail as a throttled table does.

        Raises:
            RuntimeError: Always.
        """
        message = "throttled"
        raise RuntimeError(message)

    with monkeypatch.context() as patch, TestClient(web.app, raise_server_exceptions=False) as failing:
        patch.setattr(DynamoOrgDirectory, "create_org", unavailable)
        assert confirm(failing, mail).status_code == 500
    assert sign_in(web).status_code == 401
    assert not tenants()

    web.post("/v1/identity/verify-email", json={"email": ADDRESS})
    assert confirm(web, mail).status_code == 200
    assert len(tenants()) == 1


@pytest.mark.parametrize(
    ("environment", "sender", "is_open"),
    [("production", SENDER, False), ("staging", SENDER, True), ("staging", "", False), ("local", "", False)],
)
def test_registration_needs_a_sender_and_never_opens_in_production(
    monkeypatch: pytest.MonkeyPatch, environment: str, sender: str, *, is_open: bool
) -> None:
    """Production stays closed whatever its environment says, and nowhere opens without mail."""
    deployed = DEPLOYED_ISSUER if environment != "local" else {"IDENTITY_REGISTRATION_ENABLED": "true"}
    for name, value in deployed.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ENVIRONMENT", environment)
    monkeypatch.setenv("IDENTITY_ENVIRONMENT", environment)
    monkeypatch.setenv("IDENTITY_EMAIL_FROM", sender)
    settings = get_settings()

    assert registration_open(settings) is is_open
    assert build_identity_settings(settings).registration_enabled is is_open
