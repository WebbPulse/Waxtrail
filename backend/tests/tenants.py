"""Tenant ids for tests: the shared tenant keyring accepts only canonical ULIDs."""

from __future__ import annotations

from typing import Final

TENANT_A: Final = "01M9F000000000000000000AAA"
"""The tenant most tests act as."""

TENANT_B: Final = "01M9F000000000000000000BBB"
"""A second tenant, whose data the first must never reach."""

TENANT_C: Final = "01M9F000000000000000000CCC"
"""A third tenant."""

TENANT_SHREDDED: Final = "01M9F000000000000000000DDD"
"""A tenant whose keys are destroyed during the test."""

TENANT_X: Final = "01M9F000000000000000000XXX"
"""A tenant with nothing recorded."""
