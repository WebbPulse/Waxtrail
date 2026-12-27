"""The CloudWatch namespace every Waxtrail metric is published under."""

from __future__ import annotations

from typing import Final

METRIC_NAMESPACE: Final = "Waxtrail"
"""The namespace the alarms in `infra/` watch."""
