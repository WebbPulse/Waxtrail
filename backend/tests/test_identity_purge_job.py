"""The identity purge worker over mocked tables."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

import pytest
from webbpulse.identity import IdentityFlows
from webbpulse.identity.storage import (
    CREDENTIALS_TABLE,
    PASSKEYS_TABLE,
    RECOVERY_CODES_TABLE,
    REFRESH_TOKENS_TABLE,
    TOTP_FACTORS_TABLE,
)

from waxtrail.identity_purge_job import PurgeFailedError, handler
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table
    from webbpulse.identity import PurgeResult

GONE: Final = "user-gone"
"""The user the tests delete."""

KEPT: Final = "user-kept"
"""A user who stays, whose rows must not be touched."""

OAUTH_LINKS_TABLE: Final = "oauth-links"
"""The issuer's table of linked sign-in providers."""

USER_TABLES: Final = (
    CREDENTIALS_TABLE,
    REFRESH_TOKENS_TABLE,
    TOTP_FACTORS_TABLE,
    RECOVERY_CODES_TABLE,
    PASSKEYS_TABLE,
    OAUTH_LINKS_TABLE,
)
"""Every table whose rows belong to one user and are not left to expire."""


def removal(user_id: str, *, event_name: str = "REMOVE") -> dict[str, Any]:
    """Build the users stream record for one user.

    Args:
        user_id: The user.
        event_name: What happened to the row.

    Returns:
        The record, holding the row's key alone.
    """
    return {
        "eventID": f"record-{user_id}",
        "eventName": event_name,
        "eventSource": "aws:dynamodb",
        "dynamodb": {"Keys": {"id": {"S": user_id}}, "SequenceNumber": f"sequence-{user_id}"},
    }


def identity_table(resource: DynamoDBServiceResource, name: str) -> Table:
    """Open one of the issuer's tables.

    Args:
        resource: The mocked DynamoDB service resource.
        name: The table's name without its prefix.

    Returns:
        The table.
    """
    return resource.Table(f"{get_settings().dynamodb_table_prefix}-{name}")


def owners(resource: DynamoDBServiceResource, name: str) -> list[str]:
    """List whose rows one table holds.

    Args:
        resource: The mocked DynamoDB service resource.
        name: The table's name without its prefix.

    Returns:
        The user id on each row, sorted.
    """
    return sorted(str(item["user_id"]) for item in identity_table(resource, name).scan()["Items"])


@pytest.fixture
def two_users(
    aws_credentials: None, dynamodb_resource: DynamoDBServiceResource, identity_tables: None
) -> DynamoDBServiceResource:
    """Give both users a row in every table that belongs to a user.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        dynamodb_resource: The mocked DynamoDB service resource.
        identity_tables: The issuer's tables.

    Returns:
        The DynamoDB service resource.
    """
    _ = (aws_credentials, identity_tables)
    for user_id in (GONE, KEPT):
        row = {
            "user_id": user_id,
            "credential_type": "password",
            "secret": "stored-form",
            "token_hash": f"token-{user_id}",
            "family_id": f"family-{user_id}",
            "generation": 1,
            "created_at": "2026-12-28T00:00:00+00:00",
            "expires_at": 4_000_000_000,
            "code_hash": f"code-{user_id}",
            "credential_id": f"passkey-{user_id}",
            "provider_subject": f"google#{user_id}",
            "provider": "google",
            "subject": user_id,
        }
        for name in USER_TABLES:
            identity_table(dynamodb_resource, name).put_item(Item=row)
    return dynamodb_resource


def test_a_deleted_user_leaves_no_row_behind(two_users: DynamoDBServiceResource) -> None:
    """Every table loses the deleted user's rows and keeps the other user's."""
    assert handler({"Records": [removal(GONE)]}, None) == {"batchItemFailures": []}

    assert {name: owners(two_users, name) for name in USER_TABLES} == {name: [KEPT] for name in USER_TABLES}


def test_a_repeated_record_changes_nothing(two_users: DynamoDBServiceResource) -> None:
    """The stream may send a record twice."""
    handler({"Records": [removal(GONE)]}, None)

    assert handler({"Records": [removal(GONE)]}, None) == {"batchItemFailures": []}
    assert owners(two_users, CREDENTIALS_TABLE) == [KEPT]


@pytest.mark.parametrize("event_name", ["INSERT", "MODIFY"])
def test_only_a_deletion_purges(two_users: DynamoDBServiceResource, event_name: str) -> None:
    """Creating or changing a user removes nothing."""
    handler({"Records": [removal(GONE, event_name=event_name)]}, None)

    assert owners(two_users, CREDENTIALS_TABLE) == [GONE, KEPT]


def test_a_failed_purge_raises_after_trying_the_rest(
    two_users: DynamoDBServiceResource, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure reaches the Errors metric, and the other deleted user is still purged."""
    purge_user = IdentityFlows.purge_user

    def refuse_one(self: IdentityFlows, user_id: str) -> PurgeResult:
        """Fail for one user and purge any other."""
        if user_id == GONE:
            raise ConnectionError
        return purge_user(self, user_id)

    monkeypatch.setattr(IdentityFlows, "purge_user", refuse_one)

    with pytest.raises(PurgeFailedError):
        handler({"Records": [removal(GONE), removal(KEPT)]}, None)

    assert owners(two_users, CREDENTIALS_TABLE) == [GONE]
