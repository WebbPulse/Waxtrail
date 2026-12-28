"""Removes a deleted person from every tenant they belonged to."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from boto3.dynamodb.conditions import Key as KeyCondition
from webbpulse.pagination import iter_all
from webbpulse.tenancy.core import parse_org_id, partition_key
from webbpulse.tenancy.store import MEMBER_ENTITY

from waxtrail.db import DIRECTORY_TABLE, MEMBERS_TABLE, repository

if TYPE_CHECKING:
    from webbpulse.identity import IdentityFlows

    from waxtrail.settings import Settings

logger = logging.getLogger(__name__)


def leave_every_tenant(settings: Settings, user_id: str) -> None:
    """Delete a person's membership of each tenant, and the listing it was found through.

    The listing row goes last, so a run that fails part way finds the same tenant again. A
    tenant's only owner is removed too: the tenant, its events and its API keys stay as they
    are, without an owner. The package's own removal refuses that, which is right for a person
    leaving by choice and wrong for an account that no longer exists.

    Args:
        settings: The settings naming the table prefix and endpoint.
        user_id: The deleted person.
    """
    listings = repository(settings, DIRECTORY_TABLE)
    members = repository(settings, MEMBERS_TABLE)
    theirs = KeyCondition("pk").eq(f"USER#{user_id}") & KeyCondition("sk").begins_with("ORG#")
    for listing in iter_all(listings.query_pages(theirs, consistent=True), reason="completeness-check"):
        org_id = parse_org_id(str(listing["org_id"]))
        members.delete({"pk": partition_key(org_id, MEMBER_ENTITY), "sk": user_id})
        listings.delete({"pk": listing["pk"], "sk": listing["sk"]})
        logger.info("Removed a deleted person from a tenant", extra={"org_id": org_id, "role": str(listing["role"])})


class AccountRemoval:
    """Removes everything held about a deleted person: their tenants, then their sign-in rows."""

    def __init__(self, settings: Settings, flows: IdentityFlows) -> None:
        """Bind the removal to one deployment.

        Args:
            settings: The settings naming the table prefix and endpoint.
            flows: The issuer, which deletes its own rows.
        """
        self._settings = settings
        self._flows = flows

    def purge_user(self, user_id: str, /) -> None:
        """Remove one person. Safe to repeat.

        Args:
            user_id: The deleted person.
        """
        leave_every_tenant(self._settings, user_id)
        self._flows.purge_user(user_id)
