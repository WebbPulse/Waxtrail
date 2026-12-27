"""Provision the two staging test tenants the deployed isolation suite probes as.

Each tenant gets an admin API key, one event recorded through the API under the organization
the suite reads, and a SecureString parameter holding its id and key. A tenant whose parameter
already exists is left alone, so the script is safe to rerun. No key is ever printed. It
only targets staging: production has no test tenants, because its events can never be deleted.

With `--reader-tenant-id` it also gives that tenant a second key, which can only read events,
for the browser cases to sign in with.
"""

from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

import boto3
import httpx
from webbpulse.dynamodb import Repository
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint
from webbpulse.tenancy.core import new_org_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from e2e.isolation_tenants import READER_PARAMETER, STAGING_SSM_PREFIX, TENANT_PARAMETERS, seed_event

if TYPE_CHECKING:
    from webbpulse.identity.api_keys import ApiKeyStore

TABLE_PREFIX: Final = "waxtrail-staging"
"""The staging tables' name prefix."""

ADMIN_SCOPES: Final = ("org:manage", "events:read", "events:write")
"""The scopes of a test tenant's key: every scope the suite's reads and the seed event need."""

READER_SCOPES: Final = ("events:read",)
"""The only scope of the key the browser cases sign in with."""


class Parameters(Protocol):
    """The parameter store the script writes the credentials to."""

    def exists(self, name: str) -> bool:
        """Say whether a parameter exists, without reading its value.

        Args:
            name: The parameter's full name.

        Returns:
            True when it does.
        """
        ...

    def create(self, name: str, value: str) -> None:
        """Create a SecureString, refusing to overwrite one.

        Args:
            name: The parameter's full name.
            value: The secret value.
        """
        ...


class SsmParameters:
    """SSM Parameter Store."""

    def __init__(self, session: boto3.session.Session) -> None:
        """Open the client.

        Args:
            session: The session to sign with.
        """
        self._client = session.client("ssm")

    def exists(self, name: str) -> bool:
        """Say whether a parameter exists, without reading its value.

        Args:
            name: The parameter's full name.

        Returns:
            True when it does.
        """
        filters = [{"Key": "Name", "Option": "Equals", "Values": [name]}]
        return bool(self._client.describe_parameters(ParameterFilters=filters)["Parameters"])

    def create(self, name: str, value: str) -> None:
        """Create a SecureString, refusing to overwrite one.

        Args:
            name: The parameter's full name.
            value: The secret value.
        """
        self._client.put_parameter(
            Name=name,
            Value=value,
            Description="API key of a Waxtrail isolation test tenant, read by the staging e2e run.",
            Type="SecureString",
            Overwrite=False,
        )


def record_seed_event(api: httpx.Client, tenant_id: str, api_key: str) -> None:
    """Record the one event the suite reads back as the tenant's own.

    Its action and target type name the tenant, so another tenant's facets carrying either is a leak.

    Args:
        api: A client whose base URL is the API's.
        tenant_id: The tenant.
        api_key: The tenant's key.

    Raises:
        RuntimeError: When the API did not store the event.
    """
    response = api.post(
        "/v1/events", headers={"Authorization": f"Bearer {api_key}"}, json={"events": [seed_event(tenant_id)]}
    )
    if response.status_code != HTTPStatus.OK or response.json()["results"][0]["status"] != "created":
        message = f"The seed event was not stored: the API answered {response.status_code}"
        raise RuntimeError(message)


def provision(name: str, parameters: Parameters, store: ApiKeyStore, api: httpx.Client) -> str | None:
    """Provision one tenant, unless its parameter already exists.

    The key is revoked again when any later step fails, so a failed run leaves no live key.

    Args:
        name: The tenant's full parameter name.
        parameters: The parameter store.
        store: The API key store.
        api: A client whose base URL is the API's.

    Returns:
        The new tenant's id, or None when it was already provisioned.
    """
    if parameters.exists(name):
        return None
    tenant_id = str(new_org_id())
    minted = mint(
        user_id=f"svc-{tenant_id}",
        tenant_id=tenant_id,
        name="isolation-e2e",
        scopes=ADMIN_SCOPES,
        kind="service",
        store=store,
    )
    try:
        record_seed_event(api, tenant_id, minted.plaintext)
        parameters.create(name, json.dumps({"tenant_id": tenant_id, "api_key": minted.plaintext}))
    except BaseException:
        store.revoke(minted.record.key_hash)
        raise
    return tenant_id


def provision_reader(name: str, tenant_id: str, parameters: Parameters, store: ApiKeyStore) -> bool:
    """Give an existing test tenant a key that can only read events, unless its parameter exists.

    The key is revoked again when it cannot be stored, so a failed run leaves no live key.

    Args:
        name: The key's full parameter name.
        tenant_id: The tenant, which must already hold a live key.
        parameters: The parameter store.
        store: The API key store.

    Returns:
        True when the key was created now.

    Raises:
        ValueError: When the tenant holds no live key, so the id is not a provisioned tenant's.
    """
    if parameters.exists(name):
        return False
    if all(record.is_revoked for record in store.list_for_tenant(tenant_id)):
        message = f"Tenant {tenant_id} holds no live key, so it is not a provisioned test tenant"
        raise ValueError(message)
    minted = mint(
        user_id=f"svc-{tenant_id}",
        tenant_id=tenant_id,
        name="console-e2e-reader",
        scopes=READER_SCOPES,
        kind="service",
        store=store,
    )
    try:
        parameters.create(name, json.dumps({"tenant_id": tenant_id, "api_key": minted.plaintext}))
    except BaseException:
        store.revoke(minted.record.key_hash)
        raise
    return True


def main() -> None:
    """Provision every missing test tenant in staging and report each one's id."""
    parser = argparse.ArgumentParser(description="Provision the staging isolation test tenants")
    parser.add_argument("--api-url", required=True, help="The staging API's base URL")
    parser.add_argument("--region", default="us-west-2")
    parser.add_argument("--reader-tenant-id", help="The tenant to give a read-only key for the browser cases")
    arguments = parser.parse_args()
    parameters = SsmParameters(boto3.session.Session(region_name=arguments.region))
    store = DynamoApiKeyStore(Repository(API_KEYS_TABLE, prefix=TABLE_PREFIX, region_name=arguments.region))
    with httpx.Client(base_url=arguments.api_url, timeout=30) as api:
        for parameter in TENANT_PARAMETERS:
            name = f"{STAGING_SSM_PREFIX}/{parameter}"
            tenant_id = provision(name, parameters, store, api)
            sys.stdout.write(f"{name}: {f'created tenant {tenant_id}' if tenant_id else 'already provisioned'}\n")
    if arguments.reader_tenant_id:
        name = f"{STAGING_SSM_PREFIX}/{READER_PARAMETER}"
        created = provision_reader(name, arguments.reader_tenant_id, parameters, store)
        sys.stdout.write(f"{name}: {'created' if created else 'already provisioned'}\n")


if __name__ == "__main__":
    main()
