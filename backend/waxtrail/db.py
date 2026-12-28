"""The DynamoDB tables this backend owns, as specs Terraform, tests and local tooling share.

`main` is the single table of events, stream heads and idempotency markers, with string
`PK`/`SK`, on-demand billing, a TTL on `expires_at`, the sparse `by_correlation` index, the
sparse `dirty` index of stream heads awaiting a checkpoint, and four query indexes over each
organization's events by time: all of them, by actor, by action and by target. `tenant-keys` holds each tenant's
wrapped key-encryption key; Terraform keeps it apart so it can carry its own recovery
window and IAM. `api-keys` is the shared `webbpulse.identity.api_keys` table and `rate-limits` the shared
`webbpulse.ratelimit` counter table. `org-directory` and `org-members` are the shared
`webbpulse.tenancy` tables of which people belong to which tenant, and with what role.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse.dynamodb import IndexSpec, KeyAttribute, Repository, TableSpec
from webbpulse.identity.api_keys import API_KEY_TABLE
from webbpulse.ratelimit import RATE_LIMIT_TABLE
from webbpulse.tenancy.store import directory_table_spec, kek_store_table_spec, org_scoped_table_spec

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

DIRTY: Final = "dirty"
"""The sparse index over stream heads that have moved since their last checkpoint."""

DIRTY_SHARD: Final = "dirty_shard"
"""The `dirty` partition key: one of `DIRTY_SHARDS` shards, set only while a head is dirty."""

DIRTY_SINCE: Final = "dirty_since"
"""The `dirty` sort key: when the head first moved after its last checkpoint."""

DIRTY_SHARDS: Final = 10
"""How many `dirty` partitions heads are spread over, so no one partition runs hot."""

EVENT_TIME: Final = "event_time"
"""The sort key of every query index, `<occurred_at>#<id>`, so results order by when events happened."""

BY_ORGANIZATION: Final = "by_organization"
"""The query index over every event of one organization."""

ORGANIZATION_PK: Final = "organization_pk"
"""The `by_organization` partition key, `O#<tenant>#<org>`."""

BY_ACTOR: Final = "by_actor"
"""The query index over one actor's events in one organization."""

ACTOR_PK: Final = "actor_pk"
"""The `by_actor` partition key, `A#<tenant>#<org>#<actor_id>`."""

BY_ACTION: Final = "by_action"
"""The query index over one action's events in one organization."""

ACTION_PK: Final = "action_pk"
"""The `by_action` partition key, `X#<tenant>#<org>#<action>`."""

BY_TARGET: Final = "by_target"
"""The query index over the events on one target in one organization."""

TARGET_PK: Final = "target_pk"
"""The `by_target` partition key, `G#<tenant>#<org>#<target_type>#<target_id>`; a type never holds `#`."""

SUMMARY_ATTRIBUTES: Final = (
    "id",
    "seq",
    "occurred_at",
    "action",
    "actor_id",
    "target_type",
    "target_id",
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
        *(
            IndexSpec(
                name=name,
                hash_key=KeyAttribute(partition_key),
                range_key=KeyAttribute(EVENT_TIME),
                projection="INCLUDE",
                non_key_attributes=SUMMARY_ATTRIBUTES,
            )
            for name, partition_key in (
                (BY_ORGANIZATION, ORGANIZATION_PK),
                (BY_ACTOR, ACTOR_PK),
                (BY_ACTION, ACTION_PK),
                (BY_TARGET, TARGET_PK),
            )
        ),
        IndexSpec(
            name=DIRTY,
            hash_key=KeyAttribute(DIRTY_SHARD),
            range_key=KeyAttribute(DIRTY_SINCE),
            projection="KEYS_ONLY",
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

KEYS_TABLE: Final = kek_store_table_spec("tenant-keys")
"""The shared `DynamoKekStore` table: each tenant's wrapped KEK as `<tenant_id>#KEK` / `0001`."""

DIRECTORY_TABLE: Final = "org-directory"
"""The logical name of the table that lists each person's tenants."""

DIRECTORY_TABLE_SPEC: Final = directory_table_spec(DIRECTORY_TABLE)
"""The shared `DynamoOrgDirectory` table: tenants, their status and each person's memberships."""

MEMBERS_TABLE: Final = "org-members"
"""The logical name of the table that holds each tenant's members."""

MEMBERS_TABLE_SPEC: Final = org_scoped_table_spec(MEMBERS_TABLE)
"""Each member's role, `<tenant_id>#MEMBER` / `<user_id>`: what a session is allowed is read here."""

TABLES: Final = (
    MAIN_TABLE,
    API_KEY_TABLE,
    RATE_LIMIT_TABLE_SPEC,
    KEYS_TABLE,
    DIRECTORY_TABLE_SPEC,
    MEMBERS_TABLE_SPEC,
)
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
