"""The sign-in issuer over mocked tables, through the same helpers the staging suite uses."""

from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie
from typing import TYPE_CHECKING, Final

import httpx
import pytest
from fastapi.testclient import TestClient
from webbpulse.e2e.client import E2EClient
from webbpulse.e2e.identity import login, logout, mint, refresh
from webbpulse.identity.local_signer import LocalSigner
from webbpulse.identity.users import DynamoUsersRepository, User

from e2e.sign_in import (
    IDENTITY_PATH,
    LOGIN_PATH,
    LOGOUT_PATH,
    REFRESH_PATH,
    REGISTER_PATH,
    RUN_USERS_PATH,
    SESSIONS_PATH,
    temporary_user,
)
from waxtrail.domains.identity.issuer import (
    LOCAL_AUDIENCE,
    LOCAL_ISSUER,
    LOCAL_SIGNING_KEY_ARN,
    build_identity_settings,
    build_issuer_routers,
)
from waxtrail.identity_purge_job import handler as purge_deleted_users
from waxtrail.settings import get_settings
from waxtrail.wiring import build_app

from .sessions import directory

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource
    from webbpulse.e2e.ephemeral import Credentials

RUN_ID: Final = "unit"
"""The run id the test user's address carries."""

DEPLOYED_ISSUER: Final = {
    "ENVIRONMENT": "production",
    "IDENTITY_ENVIRONMENT": "production",
    "IDENTITY_ISSUER": "https://api.waxtrail.dev/v1/identity",
    "IDENTITY_AUDIENCE": "waxtrail-production-api",
    "IDENTITY_SIGNING_KEY_ARNS": '["arn:aws:kms:us-west-2:123456789012:key/11111111-1111-1111-1111-111111111111"]',
    "IDENTITY_COOKIE_DOMAIN": "waxtrail.dev",
    "IDENTITY_REGISTRATION_ENABLED": "true",
    "IDENTITY_PASSKEYS_ENABLED": "true",
}
"""What a deployed function might be told, including settings the code overrides."""


class InProcess(httpx.BaseTransport):
    """Hands the staging suite's client requests to the app in this process."""

    def __init__(self, client: TestClient) -> None:
        """Keep the client to send through.

        Args:
            client: The test client over the app.
        """
        self._client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Send one request, remembering no cookie between requests.

        Args:
            request: The request.

        Returns:
            The app's answer.
        """
        self._client.cookies.clear()
        answer = self._client.request(
            request.method, str(request.url), content=request.read(), headers=dict(request.headers)
        )
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)


@pytest.fixture
def anon(
    monkeypatch: pytest.MonkeyPatch, aws_credentials: None, table: object, identity_tables: None
) -> Iterator[E2EClient]:
    """Serve the app with the staging suite's user routes on, to a client with no credential.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        table: The event table, created with every other table.
        identity_tables: The issuer's tables.

    Yields:
        The client.
    """
    _ = (aws_credentials, table, identity_tables)
    monkeypatch.setenv("IDENTITY_EPHEMERAL_USERS_ENABLED", "true")
    with TestClient(build_app()) as test_client:
        yield E2EClient(base_url="http://testserver", transport=InProcess(test_client), per_minute=0)


def admin_token(*roles: str) -> str:
    """Sign a token as the staging run does, with the local signer in place of KMS.

    Args:
        *roles: The roles it claims.

    Returns:
        The token.
    """
    identity = build_identity_settings(get_settings())
    return mint(
        kms_client=LocalSigner(seed=identity.local_signer_seed_value, environment=identity.environment),
        key_id=LOCAL_SIGNING_KEY_ARN,
        environment=identity.environment,
        issuer=LOCAL_ISSUER,
        audience=LOCAL_AUDIENCE,
        subject="e2e-unit-admin",
        extra_claims={"roles": list(roles)},
    )


@pytest.fixture
def person(anon: E2EClient) -> Iterator[Credentials]:
    """Create a user who can sign in.

    Args:
        anon: The client with no credential.

    Yields:
        The user's address and password.
    """
    with temporary_user(anon, run_id=RUN_ID, admin_token=admin_token("admin")) as credentials:
        yield credentials


def test_a_person_signs_in_refreshes_and_signs_out(anon: E2EClient, person: Credentials) -> None:
    """Each refresh replaces the cookie, and signing out ends the session."""
    session = login(anon, person.email, person.password, login_path=LOGIN_PATH, refresh_path=REFRESH_PATH)
    first = dict(session.refresh_cookies)

    assert session.client.get(SESSIONS_PATH).status_code == 200
    assert refresh(session).status_code == 200
    assert dict(session.refresh_cookies) != first
    assert logout(session, logout_path=LOGOUT_PATH).status_code == 200
    assert refresh(session).status_code == 401


def test_a_wrong_password_is_refused(anon: E2EClient, person: Credentials) -> None:
    """A wrong password sets no cookie, and reads the same as an address nobody has."""
    wrong = anon.post(LOGIN_PATH, json={"email": person.email, "password": "not-this-persons-password"})
    unknown = anon.post(LOGIN_PATH, json={"email": "nobody@e2e.invalid", "password": person.password})

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error_code"] == unknown.json()["error_code"]
    assert "set-cookie" not in wrong.headers


def test_the_refresh_cookie_goes_only_to_the_issuer_on_this_host(anon: E2EClient, person: Credentials) -> None:
    """The cookie is limited to the issuer's path, names no domain and is hidden from scripts."""
    response = anon.post(LOGIN_PATH, json={"email": person.email, "password": person.password})

    cookies = SimpleCookie(response.headers["set-cookie"])
    (cookie,) = cookies.values()
    assert cookie["path"] == IDENTITY_PATH
    assert not cookie["domain"]
    assert cookie["httponly"]
    assert cookie["secure"]
    assert cookie["samesite"].lower() in {"lax", "strict"}


def test_nobody_can_register(anon: E2EClient) -> None:
    """Registration answers that it is not available."""
    response = anon.post(REGISTER_PATH, json={"email": "nobody@e2e.invalid", "password": "Not-registered-1234"})

    assert response.status_code == 403
    assert response.json()["error_code"] == "REGISTRATION_DISABLED"


def test_a_signed_in_person_uses_the_audit_api_only_with_a_tenant(anon: E2EClient, person: Credentials) -> None:
    """A real sign-in is refused until the person belongs to a tenant, and then acts as its owner."""
    session = login(anon, person.email, person.password, login_path=LOGIN_PATH, refresh_path=REFRESH_PATH)
    paths = ("/v1/me", "/v1/events?organization_id=org-1", "/v1/api-keys")
    for path in paths:
        assert session.client.get(path).status_code == 403, path

    user = DynamoUsersRepository[User](prefix=get_settings().dynamodb_table_prefix).get_by_email(person.email)
    assert user is not None
    asyncio.run(directory().create_org(slug="acme-unit", name="Acme", owner_user_id=user.id))

    for path in paths:
        assert session.client.get(path).status_code == 200, path


def test_only_an_admin_token_creates_a_user(anon: E2EClient) -> None:
    """No token and a token without the admin role are both refused."""
    body = {"email": "e2e-unit@e2e.invalid", "password": "Not-created-123456"}

    assert anon.post(RUN_USERS_PATH, json=body).status_code == 401
    assert anon.with_token(admin_token()).post(RUN_USERS_PATH, json=body).status_code == 403


def test_the_user_routes_are_off_unless_asked_for(client: TestClient) -> None:
    """Without the staging-only setting no route creates a user."""
    assert client.post(RUN_USERS_PATH, json={}).status_code == 404


def test_deleting_a_person_who_signed_in_leaves_no_password_or_session(
    anon: E2EClient, dynamodb_resource: DynamoDBServiceResource
) -> None:
    """Deleting the user removes one row; the purge worker removes what signing in left."""
    prefix = get_settings().dynamodb_table_prefix
    credentials = dynamodb_resource.Table(f"{prefix}-credentials")
    sessions = dynamodb_resource.Table(f"{prefix}-refresh-tokens")
    with temporary_user(anon, run_id=RUN_ID, admin_token=admin_token("admin")) as created:
        login(anon, created.email, created.password, login_path=LOGIN_PATH, refresh_path=REFRESH_PATH)
        (credential,) = credentials.scan()["Items"]
    assert credentials.scan()["Count"] == sessions.scan()["Count"] == 1

    record = {"eventID": "1", "eventName": "REMOVE", "dynamodb": {"Keys": {"id": {"S": credential["user_id"]}}}}
    purge_deleted_users({"Records": [record]}, None)

    assert credentials.scan()["Count"] == sessions.scan()["Count"] == 0


def test_the_purge_route_is_not_served(client: TestClient) -> None:
    """The package's purge route takes no credential, and the purge worker does its job."""
    assert client.post("/events", json={"Records": []}).status_code == 404


def test_a_deployed_api_without_an_issuer_serves_no_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployed function never falls back to the local signer."""
    monkeypatch.setenv("ENVIRONMENT", "staging")

    assert build_issuer_routers(get_settings()) == []


def test_a_deployed_issuer_keeps_password_sign_in_the_only_way_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment cannot open registration, passkeys or a wider cookie."""
    for name, value in DEPLOYED_ISSUER.items():
        monkeypatch.setenv(name, value)

    identity = build_identity_settings(get_settings())

    assert identity.signer == "kms"
    assert identity.issuer == DEPLOYED_ISSUER["IDENTITY_ISSUER"]
    assert identity.cookie_domain == ""
    assert not identity.registration_enabled
    assert not identity.passkeys_enabled
    assert not identity.totp_enabled
    assert not identity.ephemeral_users_enabled
