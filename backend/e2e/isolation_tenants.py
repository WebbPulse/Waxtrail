"""Where the deployed isolation suite's two test tenants live, shared with their provisioning script."""

from __future__ import annotations

from typing import Final

STAGING_SSM_PREFIX: Final = "/waxtrail-staging/e2e-isolation"
"""The SSM path holding staging's test tenant credentials."""

TENANT_PARAMETERS: Final = ("tenant-c", "tenant-d")
"""The parameter names under the prefix, one per test tenant.

`tenant-a` and `tenant-b` are retired: their keys predate the shared keyring's format (AUDIT-97).
"""

ORGANIZATION_ID: Final = "isolation-e2e"
"""The organization both test tenants record their seed events under."""

SHARED_ACTION: Final = "isolation.seeded"
"""The action tenants provisioned before AUDIT-103 all recorded, which therefore proves no leak."""
