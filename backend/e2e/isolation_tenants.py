"""Where the deployed isolation suite's two test tenants live, shared with their provisioning script."""

from __future__ import annotations

from typing import Final

STAGING_SSM_PREFIX: Final = "/waxtrail-staging/e2e-isolation"
"""The SSM path holding staging's test tenant credentials."""

TENANT_PARAMETERS: Final = ("tenant-a", "tenant-b")
"""The parameter names under the prefix, one per test tenant."""

ORGANIZATION_ID: Final = "isolation-e2e"
"""The organization both test tenants record their seed events under."""
