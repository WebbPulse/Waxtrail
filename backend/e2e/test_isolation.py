"""Cross-tenant isolation against the deployed API, as two dedicated test tenants.

Waxtrail has no sign-in: a tenant is whoever holds one of its API keys. Staging keeps two
dedicated test tenants, each with an admin key (`org:manage`, `events:read`, `events:write`)
stored as a SecureString JSON object `{"tenant_id": ..., "api_key": ...}` under
`/waxtrail-staging/e2e-isolation`, and each with at least one event already recorded under the
organization `isolation-e2e`. `scripts/provision_isolation_tenants.py` creates them. On staging
a missing tenant fails the suite; production has no test tenants and skips it.

The probes only read, because the stages run read-only and Waxtrail's events can never be
deleted: each tenant lists, verifies and lists keys with the other tenant's organization and
must get back none of the other's event ids, hashes or key ids. The write routes are probed
against the same code by the unit suite's `tests/test_isolation.py`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, Protocol

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr
from webbpulse.e2e.isolation import IsolationCase, SeededResource, Tenant, assert_isolated, run_isolation
from webbpulse.tenancy.core import Org, parse_org_id

from e2e.isolation_tenants import ORGANIZATION_ID, SHARED_ACTION, STAGING_SSM_PREFIX, TENANT_PARAMETERS

if TYPE_CHECKING:
    from collections.abc import Mapping

    import boto3
    import httpx
    from webbpulse.e2e.client import E2EClient

ORGANIZATION_QUERY: Final = {"organization_id": ORGANIZATION_ID}
"""The required query of the event list and verify routes."""

STAGING_ONLY_REASON: Final = (
    "Only staging has isolation test tenants: production's events can never be deleted, so nothing is seeded there."
)
"""Why the suite skips anywhere but staging."""


class TenantCredential(BaseModel):
    """One test tenant's credential, as stored in SSM.

    Attributes:
        tenant_id: The tenant the key belongs to, a canonical ULID.
        api_key: The tenant's admin API key.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    api_key: SecretStr


class SsmReader(Protocol):
    """The part of a boto3 SSM client the suite reads with."""

    def get_parameter(self, *, Name: str, WithDecryption: bool) -> Mapping[str, Mapping[str, object]]:  # noqa: N803
        """Read one parameter.

        Args:
            Name: The parameter's full name.
            WithDecryption: Whether to decrypt a SecureString.

        Returns:
            The response, whose `Parameter.Value` is the value.
        """
        ...


@dataclass(frozen=True)
class ProbeTenant:
    """One test tenant and the read-only client that acts as it.

    Attributes:
        org: The tenant, as the isolation kit's org.
        client: Sends requests with the tenant's API key and refuses every write.
    """

    org: Org
    client: E2EClient


def ssm_prefix() -> str:
    """Return the SSM path of the test tenants' credentials, or skip outside staging.

    Returns:
        The prefix, without a trailing slash.
    """
    if os.environ.get("E2E_ENVIRONMENT", "").strip().lower() != "staging":
        pytest.skip(STAGING_ONLY_REASON)
    return STAGING_SSM_PREFIX


def read_credential(ssm: SsmReader, name: str) -> TenantCredential:
    """Read and validate one tenant's credential, never printing it.

    Args:
        ssm: A boto3 SSM client.
        name: The parameter's full name.

    Returns:
        The credential.
    """
    response = ssm.get_parameter(Name=name, WithDecryption=True)
    return TenantCredential.model_validate_json(str(response["Parameter"]["Value"]))


def body(response: httpx.Response) -> dict[str, object]:
    """Parse a response body that must be a JSON object, failing on any other status.

    Args:
        response: The HTTP response.

    Returns:
        The object.
    """
    if response.status_code != HTTPStatus.OK:
        pytest.fail(f"{response.request.url.path} answered {response.status_code}")
    value: object = json.loads(response.text)
    if not isinstance(value, dict):
        pytest.fail(f"{response.request.url.path} answered a body that is not a JSON object")
    return {str(key): item for key, item in value.items()}


def strings_at(items: object, *names: str) -> list[str]:
    """Collect the named string fields of every object in a list.

    Args:
        items: A JSON list of objects.
        *names: The field names.

    Returns:
        Every such field that is a non-empty string.
    """
    if not isinstance(items, list):
        pytest.fail("Expected a JSON list")
    return [
        value
        for item in items
        if isinstance(item, dict)
        for name in names
        if isinstance(value := item.get(name), str) and value
    ]


def tenant_markers(tenant: ProbeTenant) -> tuple[str, ...]:
    """Read what a tenant holds through its own key.

    Args:
        tenant: The tenant.

    Returns:
        Its event ids and hashes, its stream head hash, its key ids and prefixes, and the
        actions and target types only it recorded.
    """
    client = tenant.client
    events = strings_at(body(client.get("/v1/events", params=ORGANIZATION_QUERY))["events"], "id", "hash")
    if not events:
        pytest.fail(
            f"Test tenant {tenant.org.org_id} has no event under organization {ORGANIZATION_ID!r}; seed one (AUDIT-46)."
        )
    head = body(client.get("/v1/verify", params=ORGANIZATION_QUERY))["head"]
    head_hash = head.get("hash") if isinstance(head, dict) else None
    keys = strings_at(body(client.get("/v1/api-keys"))["items"], "key_id", "prefix")
    facets = body(client.get("/v1/facets", params=ORGANIZATION_QUERY))
    recorded = [
        value
        for name in ("actions", "target_types")
        if isinstance(values := facets[name], list)
        for value in values
        if isinstance(value, str) and value != SHARED_ACTION
    ]
    return (*events, *keys, *recorded, *([head_hash] if isinstance(head_hash, str) else []))


@pytest.fixture(scope="module")
def probe_tenants(anon: E2EClient, boto3_session: boto3.session.Session) -> tuple[ProbeTenant, ...]:
    """The two test tenants, each with a read-only client carrying its key.

    Args:
        anon: The plugin's gated client with no identity.
        boto3_session: The plugin's boto3 session, under the e2e role.

    Returns:
        The tenants.
    """
    prefix = ssm_prefix()
    ssm: SsmReader = boto3_session.client("ssm")
    tenants: list[ProbeTenant] = []
    for parameter in TENANT_PARAMETERS:
        credential = read_credential(ssm, f"{prefix}/{parameter}")
        org = Org(
            org_id=parse_org_id(credential.tenant_id),
            slug=f"tenant-{credential.tenant_id.lower()}",
            name=f"Waxtrail isolation {parameter}",
            status="active",
            created_at=datetime.now(UTC),
        )
        tenants.append(
            ProbeTenant(org=org, client=anon.with_token(credential.api_key.get_secret_value()).as_read_only())
        )
    return tuple(tenants)


def test_tenants_read_nothing_of_each_other(probe_tenants: tuple[ProbeTenant, ...]) -> None:
    """Each tenant's reads of the shared organization and of keys carry none of the other's ids."""
    held = {tenant.org.org_id: tenant_markers(tenant) for tenant in probe_tenants}

    def owned(tenant: Tenant) -> SeededResource:
        """Name what the owner holds, so a foreign answer carrying any of it is a leak.

        Args:
            tenant: The owner.

        Returns:
            Its markers.
        """
        return SeededResource(markers=held[tenant.org.org_id])

    cases = (
        IsolationCase(method="GET", path="/v1/events", seed=owned, query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/events/1", seed=owned, query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/facets", seed=owned, query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/verify", seed=owned, query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/verify-runs", seed=owned, query=lambda _: ORGANIZATION_QUERY),
        IsolationCase(method="GET", path="/v1/api-keys", seed=owned),
        IsolationCase(method="GET", path="/v1/me", seed=owned),
        IsolationCase(method="GET", path="/v1/workload-identities", seed=owned),
    )
    tenants = [
        Tenant(org=tenant.org, owner_user_id=f"service:{tenant.org.org_id}", requester=tenant.client)
        for tenant in probe_tenants
    ]

    assert_isolated(run_isolation(cases, tenants))
