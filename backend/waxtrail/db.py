"""The DynamoDB tables this backend owns, as specs Terraform, tests and local tooling share.

`main` is the single table of events, stream heads and idempotency markers, with string
`PK`/`SK`, on-demand billing, a TTL on `expires_at` and the sparse `by_correlation` index.
`api-keys` is the shared `webbpulse.identity.api_keys` table and `rate-limits` the shared
`webbpulse.ratelimit` counter table.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.dynamodb import IndexSpec, KeyAttribute, Repository, TableSpec
from webbpulse.identity.api_keys import API_KEY_TABLE
from webbpulse.ratelimit import RATE_LIMIT_TABLE

if TYPE_CHECKING:
    from waxtrail.settings import Settings

TABLE: Final = "main"
"""The logical name of the single event table."""

TTL_ATTRIBUTE: Final = "expires_at"
"""The attribute DynamoDB reads as each item's expiry, in epoch seconds."""

BY_CORRELATION: Final = "by_correlation"
"""The sparse index over events that carry `context.correlation_id`."""

CORRELATION_PK: Final = "correlation_pk"
"""The `by_correlation` partition key, `C#<tenant>#<org>#<correlation_id>`."""

CORRELATION_SK: Final = "correlation_sk"
"""The `by_correlation` sort key, `<occurred_at>#<id>`."""

SUMMARY_ATTRIBUTES: Final = (
    "id",
    "seq",
    "occurred_at",
    "action",
    "actor_id",
    "target_type",
    "target_id",
    "target_label",
    "outcome",
    "dry_run",
    "environment",
)
"""The event attributes a query index projects, so a result page renders without the item."""

MAIN_TABLE: Final = TableSpec(
    logical_name=TABLE,
    partition_key=KeyAttribute("PK"),
    sort_key=KeyAttribute("SK"),
    gsis=(
        IndexSpec(
            name=BY_CORRELATION,
            hash_key=KeyAttribute(CORRELATION_PK),
            range_key=KeyAttribute(CORRELATION_SK),
            projection="INCLUDE",
            non_key_attributes=SUMMARY_ATTRIBUTES,
        ),
    ),
    ttl_attribute=TTL_ATTRIBUTE,
)
"""The single event table."""

RATE_LIMIT_TABLE_SPEC: Final = TableSpec(
    logical_name=RATE_LIMIT_TABLE,
    partition_key=KeyAttribute("pk"),
    ttl_attribute=TTL_ATTRIBUTE,
)
"""The `webbpulse.ratelimit` counter table."""

TABLES: Final = (MAIN_TABLE, API_KEY_TABLE, RATE_LIMIT_TABLE_SPEC)
"""Every table the API function reads or writes."""


def repository(settings: Settings, logical_name: str = TABLE) -> Repository:
    """Return a repository over one of this backend's tables.

    Args:
        settings: The settings naming the table prefix and endpoint.
        logical_name: The table's logical name, the event table by default.

    Returns:
        A repository pointed at DynamoDB Local when an endpoint is set.
    """
    return Repository(
        logical_name,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )
