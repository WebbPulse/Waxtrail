"""Workload identities and the token exchange, end to end over moto and a mocked STS and issuer."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

import httpx
import jwt
import pytest
from botocore.credentials import Credentials
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from webbpulse.identity.api_keys import DynamoApiKeyStore
from webbpulse.identity.workload import (
    AUDIENCE_HEADER,
    AwsWorkloadVerifier,
    OidcWorkloadVerifier,
    sign_aws_identity,
)
from webbpulse.ratelimit import FAILED_CLOSED_RETRY_SECONDS

from waxtrail.db import repository
from waxtrail.domains.workloads import router as workload_router
from waxtrail.domains.workloads.exchange import STS_REGIONS, aws_verifier, oidc_verifier
from waxtrail.domains.workloads.router import GITHUB_ISSUER, NO_SUCH_IDENTITY, NOT_DIRECT, REFUSED
from waxtrail.domains.workloads.store import TOKEN_LIFETIME, WorkloadStore
from waxtrail.metrics import UNRECORDED_METRIC
from waxtrail.settings import get_settings, reset_settings_cache

from .tenants import TENANT_A, TENANT_B
from .test_api_keys import bearer, create, ingest, key_events, shred_tenant_key

if TYPE_CHECKING:
    import httpx2
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from webbpulse.identity.api_keys import ApiKeyRecord

    from waxtrail.domains.workloads.store import WorkloadIdentity

AUDIENCE: Final = "https://api.waxtrail.test"
ACCOUNT: Final = "123456789012"
ROLE_ARN: Final = f"arn:aws:iam::{ACCOUNT}:role/service/ingest"
ISSUER: Final = "https://issuer.test"
OIDC_AUDIENCE: Final = "waxtrail"
SUBJECT: Final = "service:ingest"
SIGNING_KEY: Final = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CREDENTIALS: Final = Credentials("AKIAIOSFODNN7EXAMPLE", "not-a-real-key", "not-a-real-session")


class FakeSts:
    """Answers replayed `GetCallerIdentity` requests as one assumed role session.

    Attributes:
        role_name: The role the session belongs to.
        status_code: What STS answers with.
        requests: Every request received.
    """

    def __init__(self) -> None:
        """Answer as the registered role."""
        self.role_name = "ingest"
        self.status_code = 200
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The STS response.
        """
        self.requests.append(request)
        arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role_name}/session"
        body = {"GetCallerIdentityResponse": {"GetCallerIdentityResult": {"Arn": arn}}}
        return httpx.Response(self.status_code, json=body)


def issuer_response(request: httpx.Request) -> httpx.Response:
    """Serve the test issuer's discovery document and signing key.

    Args:
        request: The request.

    Returns:
        The response.
    """
    if request.url.path == "/.well-known/openid-configuration":
        return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": f"{ISSUER}/keys"})
    key = json.loads(RSAAlgorithm.to_jwk(SIGNING_KEY.public_key()))
    return httpx.Response(200, json={"keys": [{**key, "kid": "k1", "use": "sig", "alg": "RS256"}]})


def oidc_token(**overrides: object) -> str:
    """Sign a token as the test issuer.

    Args:
        **overrides: Claims to add or replace.

    Returns:
        The JWT.
    """
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "iss": ISSUER,
        "aud": OIDC_AUDIENCE,
        "sub": SUBJECT,
        "iat": now,
        "exp": now + timedelta(minutes=5),
        **overrides,
    }
    return jwt.encode(claims, SIGNING_KEY, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def sts(client: TestClient) -> FakeSts:
    """Check proofs against a fake STS and a fake issuer.

    Args:
        client: The test client.

    Returns:
        The fake STS.
    """
    fake = FakeSts()
    aws = AwsWorkloadVerifier(
        audience=AUDIENCE, regions=STS_REGIONS, client=httpx.Client(transport=httpx.MockTransport(fake))
    )
    oidc = OidcWorkloadVerifier(client=httpx.Client(transport=httpx.MockTransport(issuer_response)))
    overrides = _app(client).dependency_overrides
    overrides[aws_verifier] = lambda: aws
    overrides[oidc_verifier] = lambda: oidc
    return fake


@pytest.fixture
def admin(table: Table) -> dict[str, str]:
    """Present an admin key for tenant `TENANT_A`.

    Args:
        table: The event table, created with every other table.

    Returns:
        The Authorization header.
    """
    _ = table
    return bearer(TENANT_A)


def _app(client: TestClient) -> FastAPI:
    """Reach the application behind a test client.

    Args:
        client: The test client.

    Returns:
        The application.
    """
    app: Any = client.app
    return app


def trust(client: TestClient, headers: dict[str, str], **overrides: object) -> httpx2.Response:
    """Register a workload identity, trusting the test role unless told otherwise.

    Args:
        client: The test client.
        headers: The admin's Authorization header.
        **overrides: Body fields to add or replace.

    Returns:
        The response.
    """
    body = {"name": "ingest", "scopes": ["events:write"], "aws": {"role_arn": ROLE_ARN}, **overrides}
    return client.post("/v1/workload-identities", headers=headers, json=body)


def trust_oidc(client: TestClient, headers: dict[str, str], **overrides: object) -> str:
    """Register an identity trusting the test issuer.

    Args:
        client: The test client.
        headers: The admin's Authorization header.
        **overrides: Trust fields to add or replace.

    Returns:
        The identity's id.
    """
    oidc = {"issuer": ISSUER, "audience": OIDC_AUDIENCE, "subject": SUBJECT, **overrides}
    created = client.post(
        "/v1/workload-identities", headers=headers, json={"name": "ci", "scopes": ["events:write"], "oidc": oidc}
    )
    assert created.status_code == 201, created.text
    return str(created.json()["identity_id"])


def aws_exchange(client: TestClient, identity_id: str, audience: str = AUDIENCE) -> httpx2.Response:
    """Exchange a freshly signed STS request.

    Args:
        client: The test client.
        identity_id: The identity to claim.
        audience: The audience to sign for.

    Returns:
        The response.
    """
    headers = sign_aws_identity(audience=audience, region="us-west-2", credentials=CREDENTIALS)
    return client.post("/v1/auth/token", json={"identity_id": identity_id, "aws_sigv4": {"headers": headers}})


def junk_exchange(client: TestClient, identity_id: str) -> httpx2.Response:
    """Exchange headers that were never a signed STS request.

    Args:
        client: The test client.
        identity_id: The identity to claim.

    Returns:
        The response.
    """
    return client.post("/v1/auth/token", json={"identity_id": identity_id, "aws_sigv4": {"headers": {"x": "junk"}}})


def oidc_exchange(client: TestClient, identity_id: str, token: str) -> httpx2.Response:
    """Exchange an OIDC token.

    Args:
        client: The test client.
        identity_id: The identity to claim.
        token: The JWT.

    Returns:
        The response.
    """
    return client.post("/v1/auth/token", json={"identity_id": identity_id, "oidc_jwt": token})


def test_registered_role_gets_a_token_with_only_its_scopes(
    client: TestClient, admin: dict[str, str], sts: FakeSts
) -> None:
    """The registered role's token writes events, and can neither read nor manage."""
    identity_id = trust(client, admin).json()["identity_id"]

    response = aws_exchange(client, identity_id)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert (body["token_type"], body["expires_in"], body["scopes"]) == ("Bearer", 900, ["events:write"])
    assert [request.url.host for request in sts.requests] == ["sts.us-west-2.amazonaws.com"]
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    assert ingest(client, body["access_token"]).status_code == 200
    assert client.get("/v1/events", headers=headers, params={"organization_id": "ws_1"}).status_code == 403
    assert client.get("/v1/workload-identities", headers=headers).status_code == 403
    assert create(client, headers).status_code == 403
    assert client.get("/v1/me", headers=headers).json()["key_id"] == identity_id


def test_refusal_never_tells_whether_an_identity_exists(
    client: TestClient, admin: dict[str, str], sts: FakeSts
) -> None:
    """A junk proof, another role, an unknown identity and the wrong kind of proof all get one answer."""
    identity_id = trust(client, admin).json()["identity_id"]
    unknown = f"wid_{TENANT_A}_{'0' * 32}"
    sts.role_name = "someone-else"

    responses = [
        aws_exchange(client, identity_id),
        aws_exchange(client, unknown),
        aws_exchange(client, "nonsense"),
        oidc_exchange(client, identity_id, oidc_token()),
        aws_exchange(client, trust_oidc(client, admin)),
        *(junk_exchange(client, claimed) for claimed in (identity_id, unknown)),
        *(oidc_exchange(client, claimed, "junk") for claimed in (trust_oidc(client, admin), unknown)),
    ]

    assert {(response.status_code, response.json()["message"]) for response in responses} == {(401, REFUSED)}
    assert len({frozenset(response.json()) for response in responses}) == 1


def test_aws_proof_must_be_signed_for_this_service(
    client: TestClient, admin: dict[str, str], sts: FakeSts, caplog: pytest.LogCaptureFixture
) -> None:
    """A proof for another audience, another host or without the signed audience never reaches STS."""
    identity_id = trust(client, admin).json()["identity_id"]
    signed = sign_aws_identity(audience=AUDIENCE, region="us-west-2", credentials=CREDENTIALS)
    unsigned_audience = {
        **signed,
        "authorization": signed["authorization"].replace(f";{AUDIENCE_HEADER}", ""),
    }

    responses = [aws_exchange(client, identity_id, audience="https://api.other.test")]
    responses += [
        client.post("/v1/auth/token", json={"identity_id": identity_id, "aws_sigv4": {"headers": headers}})
        for headers in ({**signed, "host": "sts.attacker.test"}, unsigned_audience)
    ]

    assert {(response.status_code, response.json()["message"]) for response in responses} == {(401, REFUSED)}
    refusals = [record for record in caplog.records if record.message == "Refused a workload proof."]
    assert [record.__dict__["reason"] for record in refusals] == ["audience", "sts_host", "headers"]
    assert sts.requests == []


def test_aws_proof_without_a_configured_audience_is_unavailable(client: TestClient, admin: dict[str, str]) -> None:
    """A deployment that names no audience refuses every AWS proof."""
    identity_id = trust(client, admin).json()["identity_id"]

    response = aws_exchange(client, identity_id)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_configured_audience_builds_the_aws_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audience comes from the environment."""
    monkeypatch.setenv("WORKLOAD_AUDIENCE", AUDIENCE)
    reset_settings_cache()

    assert isinstance(aws_verifier(), AwsWorkloadVerifier)


def test_sts_failure_can_be_retried(client: TestClient, admin: dict[str, str], sts: FakeSts) -> None:
    """An STS outage is a 503, not a refusal."""
    identity_id = trust(client, admin).json()["identity_id"]
    sts.status_code = 500

    assert aws_exchange(client, identity_id).status_code == 503


@pytest.mark.usefixtures("sts")
def test_oidc_subject_gets_a_token(client: TestClient, admin: dict[str, str]) -> None:
    """A token from the registered issuer, audience and subject is exchanged."""
    response = oidc_exchange(client, trust_oidc(client, admin), oidc_token())

    assert response.status_code == 200, response.text
    assert ingest(client, response.json()["access_token"]).status_code == 200


@pytest.mark.usefixtures("sts")
@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-service"},
        {"sub": "service:other"},
        {"iss": "https://other.test"},
        {"exp": datetime(2026, 1, 1, tzinfo=UTC)},
    ],
)
def test_oidc_token_for_someone_else_is_refused(
    client: TestClient, admin: dict[str, str], claims: dict[str, object]
) -> None:
    """The wrong audience, subject or issuer, or an expired token, is a 401."""
    response = oidc_exchange(client, trust_oidc(client, admin), oidc_token(**claims))

    assert (response.status_code, response.json()["message"]) == (401, REFUSED)


@pytest.mark.usefixtures("sts")
def test_required_claims_must_match(client: TestClient, admin: dict[str, str]) -> None:
    """A token that lacks or differs in a required claim is refused."""
    identity_id = trust_oidc(client, admin, claims={"repository_id": "42"})

    assert oidc_exchange(client, identity_id, oidc_token()).status_code == 401
    assert oidc_exchange(client, identity_id, oidc_token(repository_id="43")).status_code == 401
    assert oidc_exchange(client, identity_id, oidc_token(repository_id="42")).status_code == 200


def test_github_trust_must_pin_a_permanent_id(client: TestClient, admin: dict[str, str]) -> None:
    """A repository's name can be taken over, so a GitHub trust also names its id."""
    github = {"issuer": GITHUB_ISSUER, "audience": "waxtrail", "subject": "repo:acme/app:ref:refs/heads/main"}

    assert trust(client, admin, aws=None, oidc=github).status_code == 422
    assert trust(client, admin, aws=None, oidc={**github, "claims": {"repository_id": "42"}}).status_code == 201


@pytest.mark.usefixtures("sts")
def test_token_stops_working_after_its_lifetime(client: TestClient, admin: dict[str, str]) -> None:
    """Expiry is checked on use, whether or not DynamoDB has deleted the item."""
    identity_id = trust(client, admin).json()["identity_id"]
    store = WorkloadStore(repository(get_settings()))
    identity = store.find(identity_id)
    assert identity is not None
    now = datetime.now(UTC)

    expired = store.issue(identity, now - TOKEN_LIFETIME)
    live = store.issue(identity, now - TOKEN_LIFETIME + timedelta(minutes=1))

    assert ingest(client, expired.plaintext).status_code == 401
    assert ingest(client, live.plaintext).status_code == 200
    assert ingest(client, "wxt_unknown").status_code == 401


def test_token_is_stored_only_as_a_hash(client: TestClient, admin: dict[str, str], sts: FakeSts, table: Table) -> None:
    """No stored item holds the token's text."""
    _ = sts
    token = aws_exchange(client, trust(client, admin).json()["identity_id"]).json()["access_token"]

    assert token not in str(table.scan()["Items"])


@pytest.mark.usefixtures("sts")
def test_removing_an_identity_ends_its_tokens(client: TestClient, admin: dict[str, str], table: Table) -> None:
    """Removal is immediate, is recorded, and cannot be repeated."""
    identity_id = trust(client, admin).json()["identity_id"]
    token = aws_exchange(client, identity_id).json()["access_token"]
    path = f"/v1/workload-identities/{identity_id}"

    assert client.delete(path, headers=admin).status_code == 204

    assert ingest(client, token).status_code == 401
    assert aws_exchange(client, identity_id).status_code == 401
    assert client.get("/v1/workload-identities", headers=admin).json() == {"items": []}
    assert client.delete(path, headers=admin).status_code == 404
    events = key_events(table, TENANT_A)
    assert [event["action"] for event in events] == [
        "waxtrail.workload_identity.created",
        "waxtrail.workload_identity.removed",
    ]
    assert {event["target"]["id"] for event in events} == {identity_id}


@pytest.mark.usefixtures("sts")
def test_tenants_trusting_the_same_role_stay_separate(client: TestClient, admin: dict[str, str]) -> None:
    """Each identity's token reads and writes only its own tenant, though one role proves both."""
    scopes = ["events:read", "events:write"]
    tenants = {TENANT_A: admin, TENANT_B: bearer(TENANT_B)}
    identities = {
        tenant_id: trust(client, headers, scopes=scopes).json()["identity_id"] for tenant_id, headers in tenants.items()
    }
    tokens = {
        tenant_id: aws_exchange(client, identity_id).json()["access_token"]
        for tenant_id, identity_id in identities.items()
    }

    recorded = {tenant_id: ingest(client, token).json()["results"][0]["id"] for tenant_id, token in tokens.items()}

    assert recorded[TENANT_A] != recorded[TENANT_B]
    for tenant_id, token in tokens.items():
        headers = {"Authorization": f"Bearer {token}"}
        listed = client.get("/v1/events", headers=headers, params={"organization_id": "ws_1"}).json()["events"]
        assert [event["id"] for event in listed] == [recorded[tenant_id]]
        assert client.get("/v1/me", headers=headers).json()["key_id"] == identities[tenant_id]


def test_another_tenants_identity_is_invisible(client: TestClient, admin: dict[str, str]) -> None:
    """Tenant B can neither list nor remove tenant A's identity."""
    created = trust(client, admin).json()
    other = bearer(TENANT_B)

    response = client.delete(f"/v1/workload-identities/{created['identity_id']}", headers=other)

    assert (response.status_code, response.json()["message"]) == (404, NO_SUCH_IDENTITY)
    assert client.get("/v1/workload-identities", headers=other).json() == {"items": []}
    assert client.get("/v1/workload-identities", headers=admin).json() == {"items": [created]}


def test_identity_cannot_exceed_its_creator(client: TestClient, admin: dict[str, str]) -> None:
    """Managing needs `org:manage`, no identity may carry it, and no unheld scope can be granted."""
    assert trust(client, bearer(TENANT_A, ("events:write",))).status_code == 403
    assert trust(client, bearer(TENANT_A, ("org:manage",))).status_code == 403
    assert trust(client, admin, scopes=["org:manage"]).status_code == 422


@pytest.mark.parametrize(
    "fields",
    [
        {"aws": None},
        {"oidc": {"issuer": ISSUER, "audience": "a", "subject": "s"}},
        {"aws": {"role_arn": f"arn:aws:iam::{ACCOUNT}:user/someone"}},
        {"aws": {"role_arn": f"arn:aws:iam::{ACCOUNT}:role/*"}},
        {"aws": None, "oidc": {"issuer": "http://issuer.test", "audience": "a", "subject": "s"}},
        {"aws": None, "oidc": {"issuer": ISSUER, "audience": "a", "subject": "*"}},
    ],
)
def test_unusable_trust_is_refused(client: TestClient, admin: dict[str, str], fields: dict[str, object]) -> None:
    """A trust names exactly one of a role and an `https` issuer with a literal subject prefix."""
    assert trust(client, admin, **fields).status_code == 422


def test_identities_are_limited_per_tenant(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tenant at its limit gets a 409 until it removes one."""
    monkeypatch.setattr(workload_router, "MAX_IDENTITIES", 1)
    first = trust(client, admin).json()["identity_id"]

    assert trust(client, admin).status_code == 409
    client.delete(f"/v1/workload-identities/{first}", headers=admin)
    assert trust(client, admin).status_code == 201


@pytest.mark.usefixtures("sts")
def test_revoking_a_key_removes_the_identities_it_and_its_descendants_registered(
    client: TestClient, admin: dict[str, str]
) -> None:
    """A leaked admin key leaves no identity behind, and other keys' identities stay."""
    kept = trust(client, admin).json()["identity_id"]
    leaked = create(client, admin, scopes=("org:manage", "events:write")).json()
    leaked_headers = {"Authorization": f"Bearer {leaked['secret']}"}
    child = create(client, leaked_headers, scopes=("org:manage", "events:write")).json()
    direct = trust(client, leaked_headers).json()["identity_id"]
    trust(client, {"Authorization": f"Bearer {child['secret']}"})
    token = aws_exchange(client, direct).json()["access_token"]

    assert client.delete(f"/v1/api-keys/{leaked['key_id']}", headers=admin).status_code < 300

    items = client.get("/v1/workload-identities", headers=admin).json()["items"]
    assert [item["identity_id"] for item in items] == [kept]
    assert ingest(client, token).status_code == 401


def leak(client: TestClient, admin: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Mint an admin key that is about to be revoked.

    Args:
        client: The test client.
        admin: The Authorization header of the key minting it.

    Returns:
        The key's id and its Authorization header.
    """
    created = create(client, admin, scopes=("org:manage", "events:write")).json()
    return created["key_id"], {"Authorization": f"Bearer {created['secret']}"}


def test_key_being_revoked_cannot_register_an_identity(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An identity asked for after the sweep and before the key is revoked is refused."""
    key_id, leaked = leak(client, admin)
    revoke = DynamoApiKeyStore.revoke
    raced: list[int] = []

    def register_then_revoke(
        store: DynamoApiKeyStore, key_hash: str, *, revoked_at: str | None = None
    ) -> ApiKeyRecord | None:
        """Register with the leaked key just before it is revoked."""
        raced.append(trust(client, leaked).status_code)
        return revoke(store, key_hash, revoked_at=revoked_at)

    monkeypatch.setattr(DynamoApiKeyStore, "revoke", register_then_revoke)

    assert client.delete(f"/v1/api-keys/{key_id}", headers=admin).status_code == 204

    assert raced == [401]
    assert client.get("/v1/workload-identities", headers=admin).json() == {"items": []}


def test_registration_overtaken_by_its_keys_revocation_stores_nothing(
    client: TestClient, table: Table, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registration already past its checks when the key is revoked is refused, and its stream says so."""
    key_id, leaked = leak(client, admin)
    add = WorkloadStore.add

    def revoke_then_add(store: WorkloadStore, identity: WorkloadIdentity) -> None:
        """Revoke the leaked key just before the identity is stored."""
        assert client.delete(f"/v1/api-keys/{key_id}", headers=admin).status_code == 204
        add(store, identity)

    monkeypatch.setattr(WorkloadStore, "add", revoke_then_add)

    assert trust(client, leaked).status_code == 401

    assert client.get("/v1/workload-identities", headers=admin).json() == {"items": []}
    actions = [event["action"] for event in key_events(table, TENANT_A) if "workload" in event["action"]]
    assert actions == ["waxtrail.workload_identity.created", "waxtrail.workload_identity.removed"]


def test_revocation_looks_again_for_keys_its_first_look_missed(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A descendant the key index had not caught up with is revoked with its identity."""
    key_id, leaked = leak(client, admin)
    child_id, child = leak(client, leaked)
    trust(client, child)
    listed = DynamoApiKeyStore.list_for_tenant

    def lagging(store: DynamoApiKeyStore, tenant_id: str) -> list[ApiKeyRecord]:
        """Leave the child out of every listing made before the leaked key is revoked."""
        records = listed(store, tenant_id)
        caught_up = any(record.revoke_handle == key_id and record.is_revoked for record in records)
        return [record for record in records if caught_up or record.revoke_handle != child_id]

    monkeypatch.setattr(DynamoApiKeyStore, "list_for_tenant", lagging)

    assert client.delete(f"/v1/api-keys/{key_id}", headers=admin).status_code == 204

    assert client.get("/v1/workload-identities", headers=admin).json() == {"items": []}
    assert client.get("/v1/workload-identities", headers=child).status_code == 401


def test_key_minted_while_its_minter_is_revoked_does_not_work(
    client: TestClient, admin: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key stored after its minter's revocation is revoked too, so it cannot register anything."""
    key_id, leaked = leak(client, admin)
    put = DynamoApiKeyStore.put

    def revoke_then_put(store: DynamoApiKeyStore, record: ApiKeyRecord) -> None:
        """Revoke the minter just before the new key is stored."""
        assert client.delete(f"/v1/api-keys/{key_id}", headers=admin).status_code == 204
        put(store, record)

    monkeypatch.setattr(DynamoApiKeyStore, "put", revoke_then_put)
    _, late = leak(client, leaked)

    assert trust(client, late).status_code == 401


def test_identity_can_be_removed_after_the_tenant_was_shredded(
    client: TestClient, admin: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Removal goes ahead unrecorded and is counted, while registering is refused."""
    identity_id = trust(client, admin).json()["identity_id"]
    shred_tenant_key(TENANT_A)

    assert trust(client, admin).status_code == 403
    assert client.delete(f"/v1/workload-identities/{identity_id}", headers=admin).status_code == 204
    assert client.get("/v1/workload-identities", headers=admin).json() == {"items": []}
    assert UNRECORDED_METRIC in capsys.readouterr().out


@pytest.mark.usefixtures("table", "sts")
def test_exchanges_are_rate_limited_per_address(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit counts refused attempts too."""
    monkeypatch.setenv("TOKEN_RATE_LIMIT", "2")
    reset_settings_cache()

    responses = [aws_exchange(client, "nonsense") for _ in range(3)]

    assert [response.status_code for response in responses] == [401, 401, 429]
    assert int(responses[-1].headers["retry-after"]) >= 1


@pytest.mark.usefixtures("table", "sts", "unreachable_rate_limits")
def test_an_exchange_is_refused_when_the_rate_limit_cannot_be_counted(client: TestClient) -> None:
    """Guessing stays limited while the counter is out of reach."""
    refused = aws_exchange(client, "nonsense")

    assert refused.status_code == 429
    assert 0 < int(refused.headers["retry-after"]) <= FAILED_CLOSED_RETRY_SECONDS


@pytest.mark.usefixtures("table", "sts")
def test_an_exchange_through_cloudfront_is_refused_and_never_counted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Callers who share an edge's address cannot use up the limit there."""
    monkeypatch.setenv("TOKEN_RATE_LIMIT", "1")
    reset_settings_cache()
    body = {"identity_id": "nonsense", "oidc_jwt": "proof-text"}

    forwarded = [client.post("/v1/auth/token", json=body, headers={"X-Amz-Cf-Id": "edge"}) for _ in range(2)]

    assert [response.status_code for response in forwarded] == [403, 403]
    assert forwarded[0].json()["message"] == NOT_DIRECT
    assert aws_exchange(client, "nonsense").status_code == 401


@pytest.mark.usefixtures("table", "sts")
@pytest.mark.parametrize("proof", [{"oidc_jwt": "proof-text", "aws_sigv4": {"headers": {"a": "proof-text"}}}, {}])
def test_malformed_exchange_never_echoes_the_proof(client: TestClient, proof: dict[str, object]) -> None:
    """A body with both proofs or none is a 422 that repeats nothing of it."""
    response = client.post("/v1/auth/token", json={"identity_id": "x", **proof})

    assert response.status_code == 422
    assert "proof-text" not in response.text


def test_refused_proof_is_never_logged(
    client: TestClient, admin: dict[str, str], sts: FakeSts, caplog: pytest.LogCaptureFixture
) -> None:
    """The log says why a proof was refused, without the proof."""
    sts.status_code = 403
    identity_id = trust(client, admin).json()["identity_id"]

    with caplog.at_level(logging.INFO):
        assert aws_exchange(client, identity_id).status_code == 401

    refused = next(record for record in caplog.records if record.message == "Refused a workload proof.")
    assert refused.__dict__["reason"] == "signature"
    assert all("AWS4-HMAC-SHA256" not in str(record.__dict__) for record in caplog.records)
