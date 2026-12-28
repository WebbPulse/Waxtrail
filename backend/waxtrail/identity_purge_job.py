"""The identity purge worker: delete what is still held about a deleted user.

Deleting a user removes one row from the users table. That table's stream invokes this worker
with the row's key. It removes the user from every tenant, never deleting the tenant itself, and
the shared identity package deletes the password, sessions and other sign-in rows. Two kinds of
row cannot be found by user and expire on their own: one-time tokens within a day, and the
sign-in attempt log, which holds an email or source address, after 30 days. The work is
idempotent, so a repeated record does no harm.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from webbpulse.identity import (
    DynamoUsersHooks,
    IdentityFlows,
    TokenService,
    UserPurge,
    dynamo_stores,
    signing_client,
)
from webbpulse.identity.users import User

from waxtrail.domains.identity.departures import AccountRemoval
from waxtrail.domains.identity.issuer import build_identity_settings
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from waxtrail.settings import Settings


class PurgeFailedError(RuntimeError):
    """A deleted user's rows could not all be removed."""


def build_purge(settings: Settings) -> UserPurge:
    """Build the package's purge over this deployment's tenants and identity tables.

    Args:
        settings: The application settings naming the environment, table prefix and endpoint.

    Returns:
        The purge. It signs nothing, so the worker's role needs no use of the signing key.
    """
    prefix = settings.dynamodb_table_prefix
    endpoint_url = settings.dynamodb_endpoint_url
    identity = build_identity_settings(settings)
    flows = IdentityFlows(
        identity,
        DynamoUsersHooks(model=User, prefix=prefix, endpoint_url=endpoint_url),
        dynamo_stores(prefix, endpoint_url=endpoint_url),
        TokenService(identity, signing_client(identity)),
    )
    return UserPurge(AccountRemoval(settings, flows))


def handler(event: Mapping[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Purge every user a stream batch deleted, as the worker Lambda's entrypoint.

    A failure raises rather than naming the failed records, because Lambda counts only a raised
    error in the metric the alarm watches. The event source splits a failed batch, so one bad
    record does not hold back the others.

    Args:
        event: The users table's stream batch.
        context: The Lambda context, unused.

    Returns:
        An empty failure list.

    Raises:
        PurgeFailedError: When any user's rows could not be removed.
    """
    _ = context
    outcome = build_purge(get_settings()).handle(event)
    if outcome["batchItemFailures"]:
        message = f"{len(outcome['batchItemFailures'])} deleted users could not be purged."
        raise PurgeFailedError(message)
    return outcome
