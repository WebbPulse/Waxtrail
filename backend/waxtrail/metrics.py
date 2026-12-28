"""The CloudWatch namespace every Waxtrail metric is published under."""

from __future__ import annotations

from typing import Final

METRIC_NAMESPACE: Final = "Waxtrail"
"""The namespace the alarms in `infra/` watch."""

UNRECORDED_METRIC: Final = "KeyRevocationUnrecorded"
"""Counts access withdrawn without its audit event, because the tenant's key cannot seal one."""
