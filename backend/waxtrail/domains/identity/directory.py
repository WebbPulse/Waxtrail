"""Opens the org directory: which tenants exist and who belongs to each."""

from __future__ import annotations

from typing import TYPE_CHECKING

from webbpulse.dynamodb import Repository
from webbpulse.tenancy.store import DynamoOrgDirectory

from waxtrail.db import DIRECTORY_TABLE, MEMBERS_TABLE
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from webbpulse.dynamodb import Item, Key


class ConsistentRepository(Repository):
    """A repository whose single reads are strongly consistent unless told otherwise."""

    def get(self, key: Key, *, consistent: bool = True) -> Item | None:
        """Fetch one item by its full primary key.

        Args:
            key: The primary key.
            consistent: Whether to read the latest write, true by default.

        Returns:
            The item, or None when it is absent.
        """
        return super().get(key, consistent=consistent)


def org_directory() -> DynamoOrgDirectory:
    """Return the org directory, a dependency tests can override.

    Returns:
        The directory over this deployment's `org-directory` and `org-members` tables.
    """
    settings = get_settings()

    def table(name: str) -> ConsistentRepository:
        """Open one of the directory's tables.

        Args:
            name: The table's logical name.

        Returns:
            The repository.
        """
        return ConsistentRepository(
            name, prefix=settings.dynamodb_table_prefix, endpoint_url=settings.dynamodb_endpoint_url
        )

    return DynamoOrgDirectory(table(DIRECTORY_TABLE), table(MEMBERS_TABLE))
