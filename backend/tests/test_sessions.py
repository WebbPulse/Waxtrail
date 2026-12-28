"""What a signed-in person may do with the API, by role, and when that access ends."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint

from waxtrail.db import DIRECTORY_TABLE, repository
from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID
from waxtrail.domains.identity.membership import NO_TENANT, SEVERAL_TENANTS
from waxtrail.settings import get_settings

from .sessions import directory, session_token

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from webbpulse.tenancy.core import OrgId, OrgRole, OrgStatus

OWNER: Final = "11111111-1111-4111-8111-111111111111"
"""The person who owns the tenant."""

PERSON: Final = "22222222-2222-4222-8222-222222222222"
"""The person whose role each test sets."""

READ_PATHS: Final = (
    "/v1/events?organization_id=acme",
    "/v1/facets?organization_id=acme",
    "/v1/verify?organization_id=acme",
    "/v1/verify-runs?organization_id=acme",
)
"""Routes that need `events:read`."""

MANAGE_PATHS: Final = ("/v1/api-keys", "/v1/workload-identities")
"""Routes that need `org:manage`."""

INGEST_BODY: Final = {
    "events": [
        {
            "organization_id": "acme",
            "idempotency_key": "from-a-person",
            "action": "document.shared",
            "occurred_at": "2026-12-27T00:00:00+00:00",
            "actor": {"id": "usr-1"},
        }
    ]
}
"""An event a person tries to record."""

pytestmark = pytest.mark.usefixtures("table")


def bearer(user_id: str = PERSON, **claims: str) -> dict[str, str]:
    """Sign a person in.

    Args:
        user_id: The person.
        **claims: Claims beyond the standard ones.

    Returns:
        The authorization header.
    """
    return {"Authorization": f"Bearer {session_token(user_id, extra_claims=claims)}"}


def tenant(slug: str = "acme-inc", *, owner: str = OWNER, role: OrgRole | None = None) -> OrgId:
    """Create a tenant, with `PERSON` in it when a role is given.

    Args:
        slug: The tenant's slug.
        owner: The person who owns it.
        role: The role of `PERSON`.

    Returns:
        The tenant id.
    """
    org = asyncio.run(directory().create_org(slug=slug, name="Acme", owner_user_id=owner))
    if role is not None:
        asyncio.run(directory().set_role(org.org_id, PERSON, role))
    return org.org_id


def statuses(client: TestClient, paths: tuple[str, ...], headers: dict[str, str]) -> set[int]:
    """Read several routes.

    Args:
        client: The test client.
        paths: The paths.
        headers: The caller's headers.

    Returns:
        The distinct statuses.
    """
    return {client.get(path, headers=headers).status_code for path in paths}


def recorded_actors(client: TestClient) -> list[tuple[str, str]]:
    """List who made the changes Waxtrail recorded in the owner's tenant.

    Args:
        client: The test client.

    Returns:
        Each actor's id and kind, newest first.
    """
    listed = client.get(f"/v1/events?organization_id={SYSTEM_ORGANIZATION_ID}", headers=bearer(OWNER))
    assert listed.status_code == 200, listed.text
    return [(event["actor"]["id"], event["actor"]["kind"]) for event in listed.json()["events"]]


@pytest.mark.parametrize(
    ("role", "read", "manage"),
    [
        ("owner", 200, 200),
        ("admin", 200, 200),
        ("member", 200, 403),
        ("viewer", 200, 403),
        ("billing", 403, 403),
    ],
)
def test_a_role_decides_what_a_session_may_do(client: TestClient, role: OrgRole, read: int, manage: int) -> None:
    """Only owners and admins manage, the billing role reads nothing and nobody records events."""
    tenant(role=role)

    assert statuses(client, READ_PATHS, bearer()) == {read}
    assert statuses(client, MANAGE_PATHS, bearer()) == {manage}
    assert client.post("/v1/events", json=INGEST_BODY, headers=bearer()).status_code == 403


def test_removing_a_member_ends_access_on_the_next_request(client: TestClient) -> None:
    """The same unexpired token stops working once the membership is gone."""
    tenant_id = tenant(role="admin")
    headers = bearer()
    assert client.get("/v1/me", headers=headers).status_code == 200

    asyncio.run(directory().remove_member(tenant_id, PERSON))

    refused = client.get("/v1/me", headers=headers)
    assert refused.status_code == 403
    assert refused.json()["message"] == NO_TENANT


def test_a_stale_listing_does_not_keep_a_removed_member_in(client: TestClient) -> None:
    """The list of a person's tenants may lag, so the membership itself decides."""
    tenant_id = tenant(role="admin")
    listing = repository(get_settings(), DIRECTORY_TABLE)
    key = {"pk": f"USER#{PERSON}", "sk": f"ORG#{tenant_id}"}
    stale = listing.get(key)
    assert stale is not None
    asyncio.run(directory().remove_member(tenant_id, PERSON))
    listing.put(stale)

    assert client.get("/v1/me", headers=bearer()).status_code == 403


def test_the_key_list_names_the_person_who_created_or_rotated_a_key(client: TestClient) -> None:
    """A key a person made, and one they rotated, both lead back to that person."""
    tenant(role="admin")
    created = client.post("/v1/api-keys", headers=bearer(), json={"name": "ci", "scopes": ["events:write"]}).json()
    rotated = client.post(f"/v1/api-keys/{created['key_id']}/rotate", headers=bearer()).json()

    listed = {key["key_id"]: key["created_by"] for key in client.get("/v1/api-keys", headers=bearer()).json()["items"]}

    assert created["created_by"] == rotated["created_by"] == f"user:{PERSON}"
    assert listed == {created["key_id"]: f"user:{PERSON}", rotated["key_id"]: f"user:{PERSON}"}


def test_a_role_change_applies_to_the_next_request(client: TestClient) -> None:
    """A demoted admin keeps reading and stops managing, with the same token."""
    tenant_id = tenant(role="admin")
    headers = bearer()
    assert client.get("/v1/api-keys", headers=headers).status_code == 200

    asyncio.run(directory().set_role(tenant_id, PERSON, "viewer"))

    assert client.get("/v1/api-keys", headers=headers).status_code == 403
    assert client.get("/v1/me", headers=headers).json()["scopes"] == ["events:read"]


@pytest.mark.parametrize(("status", "read", "manage"), [("suspended", 200, 403), ("deleting", 403, 403)])
def test_a_tenants_status_limits_its_people(client: TestClient, status: OrgStatus, read: int, manage: int) -> None:
    """A suspended tenant is read-only, and one being deleted is closed."""
    tenant_id = tenant()
    asyncio.run(directory().set_status(tenant_id, status))

    assert statuses(client, READ_PATHS, bearer(OWNER)) == {read}
    assert statuses(client, MANAGE_PATHS, bearer(OWNER)) == {manage}


def test_a_person_in_two_tenants_is_refused_rather_than_guessed_at(client: TestClient) -> None:
    """No tenant is picked for them."""
    tenant(owner=PERSON)
    tenant("other-inc", owner=PERSON)

    refused = client.get("/v1/me", headers=bearer())

    assert refused.status_code == 403
    assert refused.json()["message"] == SEVERAL_TENANTS


def test_me_describes_a_person_without_an_email(client: TestClient) -> None:
    """The caller learns their id and what they may do."""
    tenant()

    me = client.get("/v1/me", headers=bearer(OWNER)).json()

    assert (me["key_id"], me["name"], me["scopes"]) == (f"user:{OWNER}", "", ["events:read", "org:manage"])


def test_a_person_mints_a_key_that_records_events_and_outlives_them(client: TestClient) -> None:
    """The key belongs to the tenant; the event that records it names the person by id alone."""
    tenant_id = tenant(role="admin")
    made = client.post("/v1/api-keys", json={"name": "ingest", "scopes": ["events:write"]}, headers=bearer())
    assert made.status_code == 201, made.text
    asyncio.run(directory().remove_member(tenant_id, PERSON))

    key = {"Authorization": f"Bearer {made.json()['secret']}"}

    assert client.post("/v1/events", json=INGEST_BODY, headers=key).status_code == 200
    assert recorded_actors(client) == [(PERSON, "user")]


def test_a_person_revokes_a_key_and_everything_it_made(client: TestClient) -> None:
    """Revoking a leaked admin key through the console leaves none of its keys working."""
    tenant_id = tenant()
    leaked = mint(
        user_id=f"service:{tenant_id}",
        tenant_id=tenant_id,
        scopes=("org:manage", "events:read"),
        kind="service",
        store=DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE)),
    )
    admin = {"Authorization": f"Bearer {leaked.plaintext}"}
    child = client.post("/v1/api-keys", json={"name": "child", "scopes": ["events:read"]}, headers=admin).json()
    made = client.post("/v1/api-keys", json={"name": "mine", "scopes": ["events:read"]}, headers=bearer(OWNER)).json()

    revoked = client.delete(f"/v1/api-keys/{leaked.record.revoke_handle}", headers=bearer(OWNER))

    assert revoked.status_code == 204, revoked.text
    assert client.get("/v1/me", headers=admin).status_code == 401
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {child['secret']}"}).status_code == 401
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {made['secret']}"}).status_code == 200


def test_a_person_trusts_a_workload_to_record_events(client: TestClient) -> None:
    """An owner may grant a scope they do not hold, and still never `org:manage` to a workload."""
    tenant()
    body = {"name": "ci", "aws": {"role_arn": "arn:aws:iam::123456789012:role/ci"}}

    trusted = client.post("/v1/workload-identities", json={**body, "scopes": ["events:write"]}, headers=bearer(OWNER))
    managing = client.post("/v1/workload-identities", json={**body, "scopes": ["org:manage"]}, headers=bearer(OWNER))

    assert trusted.status_code == 201, trusted.text
    assert trusted.json()["created_by"] == f"user:{OWNER}"
    assert managing.status_code == 422
    assert recorded_actors(client) == [(OWNER, "user")]


def test_a_forged_or_misdirected_token_is_refused(client: TestClient) -> None:
    """Another signer, audience or issuer, a client's grant and nonsense all read as no credential."""
    tenant(owner=PERSON)
    tokens = (
        session_token(PERSON, seed="another-signers-seed-that-is-long-enough"),
        session_token(PERSON, audience="another-api"),
        session_token(PERSON, issuer="https://issuer.example/v1/identity"),
        session_token(PERSON, extra_claims={"client_id": "some-client"}),
        session_token(PERSON, extra_claims={"grant": "device"}),
        "not.a.token",
    )

    for token in tokens:
        assert client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.get("/v1/me", headers=bearer()).status_code == 200


def test_a_deployed_api_without_an_issuer_accepts_no_session(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deployed function never trusts the local signer's tokens."""
    tenant(owner=PERSON)
    headers = bearer()
    monkeypatch.setenv("ENVIRONMENT", "staging")
    get_settings.cache_clear()

    assert client.get("/v1/me", headers=headers).status_code == 401
