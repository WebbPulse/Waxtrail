"""The CloudWatch namespace every Waxtrail metric is published under."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.metrics import emit

from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

METRIC_NAMESPACE: Final = "Waxtrail"
"""The namespace the alarms in `infra/` watch."""

UNRECORDED_METRIC: Final = "KeyRevocationUnrecorded"
"""Counts access withdrawn without its audit event, because the tenant's key cannot seal one."""


def emit_unrecorded(error: Exception, properties: Mapping[str, str]) -> None:
    """Count one withdrawal of access that could not be recorded.

    Args:
        error: Why the tenant's key could not seal the event.
        properties: The ids of what was withdrawn.
    """
    emit(
        namespace=METRIC_NAMESPACE,
        metrics={UNRECORDED_METRIC: 1},
        dimensions={"Environment": get_settings().environment},
        properties={**properties, "reason": type(error).__name__},
    )
