"""Cross-tenant isolation over every route, through the shared `webbpulse.e2e.isolation` kit.

Waxtrail's tenant is the caller's, never a path parameter, so the kit's walk sends
every route as tenant B with tenant A's resource ids and checks that B is refused or learns
nothing of A. Both tenants record events under the same organization id and the same
idempotency key, so an organization or idempotency lookup that dropped the tenant would hand
one tenant the other's stream; each stream is also anchored in a checkpoint, so verification
reads the checkpoint store too. Each tenant also anchors a stream of its own in a signed daily
root, whose proof only that tenant may read. The walk runs twice: once with each tenant's admin
API key and once with its owner's session, who may do the same except record events. Sessions
belong to people, so no API key, not even the owner's, ends one.
Every route is probed, apart from the two public status routes.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest
from fastapi.testclient import TestClient
from webbpulse.dynamodb import Repository
from webbpulse.e2e.isolation import (
    DEFAULT_ORG_PARAMS,
    PUBLIC_REASON,
    IsolationCase,
    IsolationOrg,
    IsolationSeeding,
    SeededResource,
    Tenant,
    assert_isolated,
    fastapi_routes,
)
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint
from webbpulse.identity.sessions import SessionService
from webbpulse.identity.storage import REFRESH_TOKENS_TABLE, DynamoRefreshTokenStore
from webbpulse.tenancy.core import Org, new_org_id

from waxtrail.checkpoint_job import Checkpointer
from waxtrail.db import TABLE, repository
from waxtrail.domains.events.proof_router import DailyRoots, daily_roots
from waxtrail.domains.events.query import EventQuery
from waxtrail.domains.events.verify import ChainVerifier, S3Checkpoints
from waxtrail.domains.events.verify_router import chain_verifier
from waxtrail.domains.exports.router import export_dispatcher, export_store, s3_client
from waxtrail.domains.exports.store import ExportStore
from waxtrail.domains.identity.issuer import build_identity_settings
from waxtrail.export_job import Exporter
from waxtrail.root_job import RootJob
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings
from waxtrail.wiring import build_app

from .sessions import directory, session_token
from .test_checkpoint_job import BUCKET, s3
from .test_exports import EXPORT_BUCKET, FixedClock, create_export_bucket
from .test_root_job import kms, signer

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from fastapi import FastAPI
    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_s3 import S3Client
    from webbpulse.e2e.isolation import (
        IsolationReport,
        IsolationSeed,
        JsonValue,
        ProbeResponse,
        Requester,
    )

    from waxtrail.root_job import KmsRootSigner

__all__ = ["kms", "s3", "signer"]

ADMIN_SCOPES: Final = ("org:manage", "events:write", "events:read")
"""The scopes of the key each tenant's principal presents."""

SHARED_ORGANIZATION_ID: Final = "acme"
"""The organization id both tenants record under, so only the tenant tells their streams apart."""

SHARED_IDEMPOTENCY_KEY: Final = "isolation-seed"
"""The idempotency key both tenants' seeded events carry."""

PROOF_PATH: Final = "/v1/streams/{organization_id}/proof"
"""The route that serves a stream's inclusion proof."""

EVENT_PATH: Final = "/v1/events/{seq}"
"""The route that serves one event by its sequence."""

FIRST_ROOT_DAY: Final = date(2026, 12, 9)
"""The day of the first tenant's daily root; each later tenant's root is one day on."""

ORGANIZATION_QUERY: Final = {"organization_id": SHARED_ORGANIZATION_ID}
"""The required query of the event list and verify routes."""

EXPORT_BODY: Final[dict[str, JsonValue]] = {**ORGANIZATION_QUERY, "format": "jsonl"}
"""An export of the organization both tenants share."""

IDENTITY_BODY: Final[dict[str, JsonValue]] = {
    "name": "isolation-workload",
    "scopes": ["events:read"],
    "aws": {"role_arn": "arn:aws:iam::123456789012:role/isolation"},
}
"""A workload identity trusting the same role in every tenant."""

TENANT_PATH_PARAMS: Final = frozenset({*DEFAULT_ORG_PARAMS, "tenant_id"})
"""Path parameter names that would name a tenant, which no Waxtrail route takes."""


@dataclass(frozen=True)
class SeededTenant:
    """What the seeding hook made in one tenant, for the owner controls after the walk.

    Attributes:
        event: The event body the tenant recorded.
        event_id: The recorded event's id.
        key_id: The id of the target API key minted in the tenant.
        key_secret: The target key's plaintext.
        proved_organization_id: The organization, unique to the tenant, whose stream a daily root covers.
        root_day: The day of that daily root.
    """

    event: dict[str, JsonValue]
    event_id: str
    key_id: str
    key_secret: str
    proved_organization_id: str
    root_day: date


@dataclass(frozen=True)
class KeyRequester:
    """Sends requests to the app with one tenant's API key or session.

    Attributes:
        client: The test client over the app.
        authorization: The `Authorization` header value.
    """

    client: TestClient
    authorization: str

    def request(
        self, method: str, url: str, /, *, json: JsonValue = None, params: Mapping[str, str] | None = None
    ) -> ProbeResponse:
        """Send one request with the tenant's key.

        Args:
            method: The HTTP method.
            url: The path.
            json: The JSON body, or `None` for no body.
            params: The query parameters, if any.

        Returns:
            The response.
        """
        return self.client.request(
            method, url, json=json, params=dict(params or {}), headers={"Authorization": self.authorization}
        )


@dataclass
class SeedLog:
    """The seeded resources by tenant id, filled in by the seeding hook.

    Attributes:
        by_tenant: Each tenant's seeded resources.
    """

    by_tenant: dict[str, SeededTenant] = field(default_factory=dict)


def events_repository() -> Repository:
    """Build a repository over the event table.

    Returns:
        The repository.
    """
    return Repository(TABLE, prefix=get_settings().dynamodb_table_prefix)


def key_store() -> DynamoApiKeyStore:
    """Return the store over the mocked `api-keys` table.

    Returns:
        The API key store.
    """
    return DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))


def admin_requester(client: TestClient, tenant_id: str) -> KeyRequester:
    """Mint an admin key in a tenant and send as it.

    Args:
        client: The test client over the app.
        tenant_id: The tenant.

    Returns:
        The requester.
    """
    minted = mint(
        user_id=f"service:{tenant_id}", tenant_id=tenant_id, scopes=ADMIN_SCOPES, kind="service", store=key_store()
    )
    return KeyRequester(client, f"Bearer {minted.plaintext}")


def _owned_org(index: int) -> IsolationOrg:
    """Create a tenant in the org directory with one person as its owner.

    Args:
        index: Tells the tenants apart.

    Returns:
        The tenant and its owner.
    """
    owner = f"person-{index}-{secrets.token_hex(4)}"
    name = f"Waxtrail tenant {index} {secrets.token_hex(4)}"
    org = asyncio.run(directory().create_org(slug=f"tenant-{secrets.token_hex(4)}", name=name, owner_user_id=owner))
    return IsolationOrg(org=org, owner_user_id=owner, markers=(name,))


def signed_in_owner(tenant: Tenant) -> SeededResource:
    """Start a session for a tenant's owner, which only they may end.

    Args:
        tenant: The tenant.

    Returns:
        The session's id, which no other caller may learn.
    """
    settings = get_settings()
    store = DynamoRefreshTokenStore(repository(settings, REFRESH_TOKENS_TABLE))
    sessions = SessionService(build_identity_settings(settings), store)
    family_id = sessions.start_family(tenant.owner_user_id).family_id
    return SeededResource(path_params={"family_id": family_id})


def event_for(tenant_id: str) -> dict[str, JsonValue]:
    """Build the event a tenant records, carrying text only that tenant may see.

    Args:
        tenant_id: The tenant.

    Returns:
        The event body.
    """
    return {
        "organization_id": SHARED_ORGANIZATION_ID,
        "idempotency_key": SHARED_IDEMPOTENCY_KEY,
        "action": f"document.shared_{tenant_id.lower()}",
        "occurred_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        "actor": {"id": f"usr-{tenant_id.lower()}", "name": f"Actor of {tenant_id}"},
        "target": {"type": f"document_{tenant_id.lower()}", "id": f"doc-{tenant_id.lower()}"},
        "payload": {"marker": f"payload-{secrets.token_hex(8)}"},
        "reason": f"reason-{secrets.token_hex(8)}",
    }


def text_markers(event: Mapping[str, JsonValue]) -> tuple[str, ...]:
    """Every string in an event apart from its time and the values both tenants share.

    Args:
        event: The event body.

    Returns:
        The strings only the recording tenant may see.
    """
    found: list[str] = []
    pending: list[JsonValue] = [value for name, value in event.items() if name != "occurred_at"]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            pending.extend(value.values())
    shared = {SHARED_ORGANIZATION_ID, SHARED_IDEMPOTENCY_KEY}
    return tuple(marker for marker in found if marker not in shared)


@pytest.fixture
def waxtrail_app(aws_credentials: None, table: Table, identity_tables: None, s3: S3Client) -> FastAPI:
    """Build the whole app over mocked AWS, verifying against the test checkpoint bucket.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        table: The event table, created with every other table.
        identity_tables: The issuer's tables.
        s3: The S3 client over the checkpoint bucket.

    Returns:
        The app.
    """
    _ = (aws_credentials, table, identity_tables)
    app = build_app()
    keyring = get_keyring()
    verifier = ChainVerifier(events_repository(), keyring, S3Checkpoints(s3, BUCKET, keyring))
    app.dependency_overrides[chain_verifier] = lambda: verifier
    app.dependency_overrides[daily_roots] = lambda: DailyRoots(s3, BUCKET)
    create_export_bucket()
    exports = ExportStore(s3_client(), EXPORT_BUCKET)
    exporter = Exporter(EventQuery(events_repository(), keyring), exports)

    def run_now(tenant_id: str, export_id: str) -> None:
        """Run an export in place of the asynchronous worker.

        Args:
            tenant_id: The tenant.
            export_id: The export.
        """
        exporter.run(tenant_id, export_id, FixedClock())

    app.dependency_overrides[export_store] = lambda: exports
    app.dependency_overrides[export_dispatcher] = lambda: run_now
    return app


@pytest.fixture
def isolation_client(waxtrail_app: FastAPI) -> Iterator[TestClient]:
    """Serve the app for every tenant's requester.

    Args:
        waxtrail_app: The app.

    Yields:
        One test client, shared by both tenants.
    """
    with TestClient(waxtrail_app) as test_client:
        yield test_client


@pytest.fixture
def isolation_app(waxtrail_app: FastAPI) -> FastAPI:
    """Walk the whole app.

    Args:
        waxtrail_app: The app.

    Returns:
        The app.
    """
    return waxtrail_app


@pytest.fixture(params=["api_key", "session"])
def by_session(request: pytest.FixtureRequest) -> bool:
    """Walk the routes once with API keys and once with people's sessions.

    Args:
        request: The parametrized request.

    Returns:
        True for the walk with sessions.
    """
    return request.param == "session"


@pytest.fixture
def isolation_orgs(waxtrail_app: FastAPI, by_session: bool) -> tuple[IsolationOrg, ...]:  # noqa: FBT001
    """Two tenants, named as Waxtrail names them: by the tenant id their keys carry.

    Args:
        waxtrail_app: The app, whose tables exist once it is built.
        by_session: Whether each tenant is called by its owner, who then needs a membership.

    Returns:
        The tenants, as the kit's orgs.
    """
    _ = waxtrail_app
    if by_session:
        return tuple(_owned_org(index) for index in range(2))
    created: list[IsolationOrg] = []
    for index in range(2):
        org_id = new_org_id()
        org = Org(
            org_id=org_id,
            slug=f"tenant-{org_id.lower()}",
            name=f"Waxtrail tenant {index} {secrets.token_hex(4)}",
            status="active",
            created_at=datetime.now(UTC),
        )
        created.append(IsolationOrg(org=org, owner_user_id=f"service:{org_id}", markers=(org.name,)))
    return tuple(created)


@pytest.fixture
def isolation_requester(
    isolation_client: TestClient,
    by_session: bool,  # noqa: FBT001
) -> Callable[[IsolationOrg], Requester]:
    """Present the owner's session, or an admin key minted by hand as an operator bootstraps one.

    Args:
        isolation_client: The test client over the app.
        by_session: Whether to present sessions.

    Returns:
        The factory of per-tenant requesters.
    """

    def requester(org: IsolationOrg) -> Requester:
        """Sign the tenant's owner in, or mint its admin key.

        Args:
            org: The tenant.

        Returns:
            The requester.
        """
        if by_session:
            return KeyRequester(isolation_client, f"Bearer {session_token(org.owner_user_id)}")
        return admin_requester(isolation_client, org.org.org_id)

    return requester


@pytest.fixture
def seed_log() -> SeedLog:
    """Collect what the seeding hook made.

    Returns:
        An empty log.
    """
    return SeedLog()


@pytest.fixture
def isolation_seed(
    seed_log: SeedLog, s3: S3Client, signer: KmsRootSigner, isolation_client: TestClient
) -> IsolationSeed:
    """Record events in a shared and an own organization, anchor them in a daily root and mint a target key.

    Args:
        seed_log: Where each tenant's resources are kept for the owner controls.
        s3: The S3 client over the checkpoint bucket.
        signer: The daily root signer.
        isolation_client: The test client over the app, which records events with a key.

    Returns:
        The seeding hook.
    """

    def seed(tenant: Tenant) -> IsolationSeeding:
        """Seed one tenant.

        Args:
            tenant: The tenant.

        Returns:
            Its ids and markers, and the bodies of the routes that need a valid one.
        """
        event = event_for(tenant.org.org_id)
        proved_organization_id = f"own-{secrets.token_hex(8)}"
        proved = {**event_for(tenant.org.org_id), "organization_id": proved_organization_id}
        recorder = admin_requester(isolation_client, tenant.org.org_id)
        ingested = recorder.request("POST", "/v1/events", json={"events": [event, proved]})
        assert ingested.status_code == 200, ingested.text
        result = _first_result(ingested.text)
        assert result["status"] == "created", result
        anchored = Checkpointer(events_repository(), get_keyring(), s3, bucket=BUCKET).run()
        assert anchored.anchored >= 1, anchored
        assert anchored.failed == 0, anchored
        root_day = FIRST_ROOT_DAY + timedelta(days=len(seed_log.by_tenant))
        RootJob(get_keyring(), s3, signer, bucket=BUCKET).run(root_day)
        minted = tenant.requester.request(
            "POST", "/v1/api-keys", json={"name": "isolation-target", "scopes": ["events:read"]}
        )
        assert minted.status_code == 201, minted.text
        key = _json_object(minted.text)
        trusted = tenant.requester.request("POST", "/v1/workload-identities", json=IDENTITY_BODY)
        assert trusted.status_code == 201, trusted.text
        exported = tenant.requester.request("POST", "/v1/exports", json=EXPORT_BODY)
        assert exported.status_code == 202, exported.text
        seeded = SeededTenant(
            event=event,
            event_id=str(result["id"]),
            key_id=str(key["key_id"]),
            key_secret=str(key["secret"]),
            proved_organization_id=proved_organization_id,
            root_day=root_day,
        )
        seed_log.by_tenant[tenant.org.org_id] = seeded
        markers = dict(enumerate(text_markers(event)))
        return IsolationSeeding(
            params={
                "organization_id": proved_organization_id,
                "key_id": seeded.key_id,
                "key_secret": seeded.key_secret,
                "identity_id": str(_json_object(trusted.text)["identity_id"]),
                "event_id": seeded.event_id,
                "export_id": str(_json_object(exported.text)["export_id"]),
                "event_hash": str(result["hash"]),
                **{f"event_text_{index}": marker for index, marker in markers.items()},
            },
            bodies={
                ("POST", "/v1/events"): {"events": [event]},
                ("POST", "/v1/exports"): EXPORT_BODY,
                ("POST", "/v1/verify-runs"): {**ORGANIZATION_QUERY},
                ("POST", "/v1/workload-identities"): IDENTITY_BODY,
                ("POST", "/v1/api-keys"): {"name": "intruder", "scopes": ["events:read"]},
            },
        )

    return seed


@pytest.fixture
def isolation_overrides(
    seed_log: SeedLog,
    by_session: bool,  # noqa: FBT001
) -> tuple[IsolationCase, ...]:
    """Send the routes that require one an organization, an event sequence or a root day.

    Args:
        seed_log: Each tenant's seeded resources, which name its root day.
        by_session: Whether the callers are people, who may not record events.

    Returns:
        The cases for the event list, single event, facets, verify and proof routes.
    """

    def root_day(seeded: SeededResource) -> Mapping[str, str]:
        """Name the day of the root that covers the owner's own stream.

        Args:
            seeded: The owner's seeded resource.

        Returns:
            The proof route's query.
        """
        organization_id = seeded.path_params["organization_id"]
        owner = next(made for made in seed_log.by_tenant.values() if made.proved_organization_id == organization_id)
        return {"date": owner.root_day.isoformat()}

    refused = frozenset({403})
    return (
        IsolationCase(method="GET", path=PROOF_PATH, query=root_day, owner_statuses=frozenset({200})),
        IsolationCase(
            method="GET",
            path=EVENT_PATH,
            seed=lambda _: SeededResource(path_params={"seq": "1"}),
            query=lambda seeded: {"organization_id": seeded.path_params["organization_id"]},
            denied=frozenset({404}),
            owner_statuses=frozenset({200}),
        ),
        IsolationCase(method="GET", path="/v1/events", query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/facets", query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/verify", query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/verify-runs", query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(
            method="DELETE",
            path="/v1/identity/sessions/{family_id}",
            seed=signed_in_owner,
            denied=frozenset({404}) if by_session else frozenset({401}),
            owner_statuses=frozenset({200}) if by_session else frozenset({401}),
        ),
        *(
            (IsolationCase(method="POST", path="/v1/events", denied=refused, owner_statuses=refused),)
            if by_session
            else ()
        ),
    )


def _json_object(text: str) -> dict[str, JsonValue]:
    """Parse a response body that must be a JSON object.

    Args:
        text: The body.

    Returns:
        The object.
    """
    value: object = json.loads(text)
    assert isinstance(value, dict)
    return {str(key): item for key, item in value.items()}


def _first_result(text: str) -> dict[str, JsonValue]:
    """Return the first per-event result of an ingest response.

    Args:
        text: The ingest response body.

    Returns:
        The result.
    """
    results = _json_object(text)["results"]
    assert isinstance(results, list)
    first = results[0]
    assert isinstance(first, dict)
    return first


def test_no_route_names_a_tenant_in_its_path(waxtrail_app: FastAPI) -> None:
    """The tenant comes from the API key alone, so the kit's default tenant parameters stand."""
    named = {
        path for _, path in fastapi_routes(waxtrail_app) if any(f"{{{name}}}" in path for name in TENANT_PATH_PARAMS)
    }

    assert named == set()


def test_tenants_cannot_reach_each_others_data(
    isolation_report: IsolationReport,
    isolation_tenants: tuple[Tenant, ...],
    isolation_client: TestClient,
    seed_log: SeedLog,
) -> None:
    """Every route refuses the other tenant or answers without its data, and nothing of the owner's moves."""
    assert_isolated(isolation_report)
    assert {(exemption.method, exemption.path, exemption.reason) for exemption in isolation_report.exemptions} == {
        ("GET", "/", PUBLIC_REASON),
        ("GET", "/health", PUBLIC_REASON),
    }
    for tenant in isolation_tenants:
        seeded = seed_log.by_tenant[tenant.org.org_id]
        listed = _json_object(tenant.requester.request("GET", "/v1/events", params=ORGANIZATION_QUERY).text)
        events = listed["events"]
        assert isinstance(events, list)
        assert [event["id"] for event in events if isinstance(event, dict)] == [seeded.event_id]
        verified = _json_object(tenant.requester.request("GET", "/v1/verify", params=ORGANIZATION_QUERY).text)
        checkpoint = verified["checkpoint"]
        assert verified["ok"] is True
        assert isinstance(checkpoint, dict)
        assert (checkpoint["seq"], checkpoint["matches"]) == (1, True)
        keys = _json_object(tenant.requester.request("GET", "/v1/api-keys").text)["items"]
        assert isinstance(keys, list)
        target = next(key for key in keys if isinstance(key, dict) and key["key_id"] == seeded.key_id)
        assert not target.get("revoked_at")
        still_live = KeyRequester(isolation_client, f"Bearer {seeded.key_secret}")
        assert still_live.request("GET", "/v1/events", params=ORGANIZATION_QUERY).status_code == 200
