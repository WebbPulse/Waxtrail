"""Test tenants for a run against a local stack, minted into its own empty DynamoDB Local.

A deployed run reads its tenants' keys from SSM. A local stack starts with no tenant and is
thrown away with its tables, so each run mints its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from pydantic import SecretStr
from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint
from webbpulse.tenancy.core import new_org_id

from waxtrail.db import repository
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from webbpulse.identity.api_keys import ApiKeyStore

ADMIN_SCOPES: Final = ("org:manage", "events:read", "events:write")
"""What a test tenant's own key may do: every scope the suite's reads and the seed event need."""

LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "::1"})
"""The hosts DynamoDB Local answers on."""


def local_key_store() -> DynamoApiKeyStore:
    """Open the local stack's API key table.

    Returns:
        The store.

    Raises:
        RuntimeError: When the settings do not name a DynamoDB on this machine, so a key can
            never be minted into a real account.
    """
    settings = get_settings()
    host = urlsplit(settings.dynamodb_endpoint_url or "").hostname
    if host not in LOOPBACK_HOSTS:
        message = "A local test tenant needs DYNAMODB_ENDPOINT_URL to name a DynamoDB on this machine."
        raise RuntimeError(message)
    return DynamoApiKeyStore(repository(settings, API_KEYS_TABLE))


def mint_tenant(store: ApiKeyStore) -> tuple[str, SecretStr]:
    """Create a tenant by minting its admin key.

    Args:
        store: The API key store.

    Returns:
        The tenant's id and its key.
    """
    tenant_id = str(new_org_id())
    minted = mint(
        user_id=f"svc-{tenant_id}",
        tenant_id=tenant_id,
        name="isolation-e2e",
        scopes=ADMIN_SCOPES,
        kind="service",
        store=store,
    )
    return tenant_id, SecretStr(minted.plaintext)
