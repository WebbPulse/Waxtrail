"""Opens the org directory: which tenants exist and who belongs to each."""

from __future__ import annotations

from webbpulse.dynamodb import Repository
from webbpulse.tenancy.store import DynamoOrgDirectory

from waxtrail.db import DIRECTORY_TABLE, MEMBERS_TABLE
from waxtrail.settings import get_settings


def org_directory() -> DynamoOrgDirectory:
    """Return the org directory, a dependency tests can override.

    Returns:
        The directory over this deployment's `org-directory` and `org-members` tables.
    """
    settings = get_settings()

    def table(name: str) -> Repository:
        """Open one of the directory's tables.

        Args:
            name: The table's logical name.

        Returns:
            The repository.
        """
        return Repository(name, prefix=settings.dynamodb_table_prefix, endpoint_url=settings.dynamodb_endpoint_url)

    return DynamoOrgDirectory(table(DIRECTORY_TABLE), table(MEMBERS_TABLE))
