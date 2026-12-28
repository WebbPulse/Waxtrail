"""Gives a new account a tenant of its own when its address is confirmed."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Final

from webbpulse.identity import DynamoUsersHooks
from webbpulse.identity.users import User
from webbpulse.tenancy.core import SlugUnavailable

from waxtrail.domains.identity.directory import org_directory

logger = logging.getLogger(__name__)

NEW_TENANT_NAME: Final = "My organization"
"""What a new tenant is called, which says nothing about the person who opened it."""


def tenant_slug(user_id: str) -> str:
    """Name the one tenant a person's registration may open.

    A slug can be claimed only once, so confirming an address twice at the same moment, or
    again after a failure, never opens a second tenant. A slug outlives the person's account,
    so it holds a digest of their id and not the id itself.

    Args:
        user_id: The person, whose id is a UUID.

    Returns:
        The slug.
    """
    return f"t-{hashlib.sha256(user_id.encode()).hexdigest()[:32]}"


class WaxtrailIdentityHooks(DynamoUsersHooks[User]):
    """The package's hooks over the users table, which also open a tenant for a new account."""

    def mark_email_verified(self, user_id: str) -> None:
        """Open the person's tenant, then record that their address is confirmed.

        The tenant comes first: if opening it fails, the address stays unconfirmed and a new
        link tries again. The package also calls this after every password reset, so an
        account that is already confirmed is left as it is.

        Args:
            user_id: The person whose link was followed.
        """
        user = self.users.get(user_id)
        if user is not None and not user.email_verified:
            asyncio.run(open_tenant(user_id))
        super().mark_email_verified(user_id)


async def open_tenant(user_id: str) -> None:
    """Create a tenant owned by a person who belongs to none.

    Args:
        user_id: The person, who becomes its owner.
    """
    directory = org_directory()
    if await directory.orgs_for_user(user_id):
        return
    try:
        org = await directory.create_org(slug=tenant_slug(user_id), name=NEW_TENANT_NAME, owner_user_id=user_id)
    except SlugUnavailable:
        logger.info("This person's tenant was already opened", extra={"user_id": user_id})
        return
    logger.info("Opened a tenant for a new account", extra={"user_id": user_id, "org_id": org.org_id})
