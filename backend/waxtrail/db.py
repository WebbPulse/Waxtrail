"""The single DynamoDB table this backend owns, and its CreateTable spec.

One definition, so the test suite, the local table script and Terraform describe the
same shape: string `PK` and `SK` keys, on-demand billing and a TTL on `expires_at`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, TypedDict

from webbpulse.dynamodb import Repository, table_name

if TYPE_CHECKING:
    from waxtrail.settings import Settings

TABLE: Final = "main"
"""The logical name of the single table."""

TTL_ATTRIBUTE: Final = "expires_at"
"""The attribute DynamoDB reads as each item's expiry, in epoch seconds."""


class KeySchemaElement(TypedDict):
    """One key of the table's primary key."""

    AttributeName: str
    KeyType: Literal["HASH", "RANGE"]


class AttributeDefinition(TypedDict):
    """The type of one key attribute."""

    AttributeName: str
    AttributeType: Literal["S", "N", "B"]


class TableDefinition(TypedDict):
    """The CreateTable request for the single table."""

    TableName: str
    BillingMode: Literal["PAY_PER_REQUEST"]
    KeySchema: list[KeySchemaElement]
    AttributeDefinitions: list[AttributeDefinition]


def table_definition(prefix: str) -> TableDefinition:
    """Build the CreateTable request for the single table under one prefix.

    Args:
        prefix: The environment's table prefix, such as `waxtrail-staging`.

    Returns:
        The request, with `TableName` set to the physical name.
    """
    return {
        "TableName": table_name(TABLE, prefix),
        "BillingMode": "PAY_PER_REQUEST",
        "KeySchema": [
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        "AttributeDefinitions": [
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
    }


def repository(settings: Settings) -> Repository:
    """Return the repository over the single table for the given settings.

    Args:
        settings: The settings naming the table prefix and endpoint.

    Returns:
        A repository pointed at DynamoDB Local when an endpoint is set.
    """
    return Repository(
        TABLE,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )
