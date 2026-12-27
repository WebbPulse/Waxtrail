"""Which organizations a tenant has events for.

A tenant names its organizations only by writing events to them, so the first write to a
stream also puts one listing item, `T#<tenant>` / `O#<organization>`, in the same
transaction as the stream's head. Every listing item of a tenant shares its partition, so
listing them is one query that cannot reach another tenant.

The head remembers that its organization is listed. A stream older than the listing has a
head without that mark, and is listed by the next event written to it.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Key

if TYPE_CHECKING:
    from webbpulse.dynamodb import Item, Repository

TENANT_PREFIX: Final = "T#"
"""The partition-key prefix of a tenant's organization listing."""

ORGANIZATION_PREFIX: Final = "O#"
"""The sort-key prefix of one listed organization."""


class InvalidOrganizationCursorError(ValueError):
    """A cursor that does not name a place in an organization listing."""


@dataclass(frozen=True, slots=True)
class OrganizationPage:
    """One page of a tenant's organizations.

    Attributes:
        organization_ids: The organization ids, in key order.
        cursor: Where the next page starts, or None when there are no more.
    """

    organization_ids: list[str]
    cursor: str | None = None


def organization_item(tenant_id: str, organization_id: str) -> Item:
    """Build the item that lists an organization under its tenant.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        The item, the same however often the organization is listed.
    """
    return {
        "PK": f"{TENANT_PREFIX}{tenant_id}",
        "SK": f"{ORGANIZATION_PREFIX}{organization_id}",
        "tenant_id": tenant_id,
        "organization_id": organization_id,
    }


class OrganizationListing:
    """Lists the organizations a tenant has events for."""

    def __init__(self, repository: Repository) -> None:
        """Bind the listing to the event table.

        Args:
            repository: The repository over the event table.
        """
        self._repo = repository

    def page(self, tenant_id: str, *, limit: int, cursor: str | None = None) -> OrganizationPage:
        """Read one page of a tenant's organizations.

        The cursor only says which organization to continue after. The partition always comes
        from `tenant_id`, so no cursor can move the listing to another tenant.

        Args:
            tenant_id: The tenant, taken from the caller's key.
            limit: The most organizations on the page.
            cursor: The previous page's cursor.

        Returns:
            The page and, when more may follow, the cursor to the next one.

        Raises:
            InvalidOrganizationCursorError: When the cursor is not one this listing issued.
        """
        partition = f"{TENANT_PREFIX}{tenant_id}"
        page = self._repo.query(
            Key("PK").eq(partition) & Key("SK").begins_with(ORGANIZATION_PREFIX),
            limit=limit,
            start_key=None if cursor is None else {"PK": partition, "SK": _open_cursor(cursor)},
        )
        following = page.last_evaluated_key
        return OrganizationPage(
            organization_ids=[str(item["organization_id"]) for item in page.items],
            cursor=None if following is None else _cursor(str(following["SK"])),
        )


def _cursor(sort_key: str) -> str:
    """Encode the sort key a listing resumes after.

    Args:
        sort_key: The last listed item's sort key.

    Returns:
        The cursor, unpadded base64url.
    """
    return base64.urlsafe_b64encode(sort_key.encode()).decode().rstrip("=")


def _open_cursor(cursor: str) -> str:
    """Decode a cursor to the sort key it resumes after.

    Args:
        cursor: The cursor.

    Returns:
        The sort key.

    Raises:
        InvalidOrganizationCursorError: When it is not an organization's sort key.
    """
    try:
        sort_key = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True).decode()
    except (binascii.Error, ValueError) as error:
        msg = "cursor is not base64url text"
        raise InvalidOrganizationCursorError(msg) from error
    if not sort_key.startswith(ORGANIZATION_PREFIX):
        msg = "cursor does not name an organization"
        raise InvalidOrganizationCursorError(msg)
    return sort_key
