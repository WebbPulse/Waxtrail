"""The API key the browser cases sign in with, created for one run and revoked when it ends.

A test tenant's own key can write events and manage keys, so it never enters a browser. It is
used outside one to create a key through `/v1/api-keys` that can only read events. A run that is
cancelled before it can revoke that key leaves it to expire.

Creating and revoking the key each leave a permanent event in the tenant's own audit stream.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, SecretStr
from webbpulse.e2e.masking import mask_in_runner_log

if TYPE_CHECKING:
    from collections.abc import Iterator

    from webbpulse.e2e.client import E2EClient

API_KEYS_ROUTE: Final = "/v1/api-keys"
"""The key management route."""

READER_LABEL: Final = "console-e2e-reader"
"""The label of every key created here."""

READER_SCOPES: Final = ("events:read",)
"""Everything a key created here may do."""

READER_LIFETIME: Final = timedelta(hours=1)
"""How long a key outlives a run that never revoked it, which is longer than any run takes."""


class CreatedKey(BaseModel):
    """The parts of a created key this suite reads.

    Attributes:
        key_id: The id to revoke the key by.
        secret: The key itself.
        scopes: What the key may do.
        expires_at: When it stops working.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    key_id: str
    secret: SecretStr
    scopes: tuple[str, ...]
    expires_at: AwareDatetime | None


def create_reader(client: E2EClient) -> CreatedKey:
    """Create a key that can only read events and soon expires, and hide it from the run's public log.

    Args:
        client: Sends requests with a key of the tenant that may manage keys.

    Returns:
        The key.

    Raises:
        RuntimeError: When the API did not create it. The message holds the status only.
    """
    response = client.post(
        API_KEYS_ROUTE,
        json={
            "name": READER_LABEL,
            "scopes": list(READER_SCOPES),
            "expires_at": (datetime.now(UTC) + READER_LIFETIME).isoformat(),
        },
    )
    if response.status_code != HTTPStatus.CREATED:
        message = f"The browser cases' key was not created: the API answered {response.status_code}"
        raise RuntimeError(message)
    created = CreatedKey.model_validate_json(response.content)
    mask_in_runner_log(created.secret.get_secret_value())
    return created


def revoke_reader(client: E2EClient, key_id: str) -> None:
    """Revoke a key created by `create_reader`.

    Args:
        client: The client that created it.
        key_id: The key's id.

    Raises:
        RuntimeError: When the API did not revoke it. The message holds the status only.
    """
    response = client.delete(f"{API_KEYS_ROUTE}/{key_id}")
    if response.status_code != HTTPStatus.NO_CONTENT:
        message = f"The browser cases' key was not revoked and will expire: the API answered {response.status_code}"
        raise RuntimeError(message)


@contextmanager
def temporary_reader(client: E2EClient) -> Iterator[SecretStr]:
    """Hold a key that can only read events, and revoke it however the block ends.

    Args:
        client: Sends requests with a key of the tenant that may manage keys.

    Yields:
        The key.

    Raises:
        RuntimeError: When the key could not be created or revoked, or can do more or live
            longer than was asked.
    """
    created = create_reader(client)
    try:
        if created.scopes != READER_SCOPES or created.expires_at is None:
            message = "The browser cases' key is not a read-only key that expires, so it was not used"
            raise RuntimeError(message)
        yield created.secret
    finally:
        revoke_reader(client, created.key_id)
