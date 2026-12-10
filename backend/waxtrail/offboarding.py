"""Offboarding a tenant: shredding its keys and dropping what can no longer be processed."""

from __future__ import annotations

from typing import TYPE_CHECKING

from waxtrail.domains.events.store import clear_dirty_marks

if TYPE_CHECKING:
    from webbpulse.dynamodb import Repository

    from waxtrail.keyring import ShredReceipt, TenantKeyring


def shred_tenant(keyring: TenantKeyring, events: Repository, tenant_id: str) -> ShredReceipt:
    """Shred a tenant and delete its streams' dirty marks, which can never be anchored again.

    Args:
        keyring: The keyring holding the tenant's KEK.
        events: The repository over the event table.
        tenant_id: The tenant.

    Returns:
        The shred receipt.
    """
    receipt = keyring.shred(tenant_id)
    clear_dirty_marks(events, tenant_id)
    return receipt
