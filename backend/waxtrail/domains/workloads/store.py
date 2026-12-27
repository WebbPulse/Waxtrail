"""A tenant's workload identities and the short-lived tokens exchanged for them.

Both live in the event table, which the API may add to but never update or delete from:

| Item | PK | SK |
| --- | --- | --- |
| Identity | `T#<tenant>` | `W#<identity_id>` |
| Token | `K#<sha256 of the token>` | `K` |

An identity id carries its tenant's id, so the exchange reads one item and can never land in
another tenant. Removing an identity replaces it with a mark that DynamoDB expires, and a
token is honoured only while its identity is live, so a removal ends its tokens at once.

A token is 32 random bytes, returned once and stored only as its hash. DynamoDB may keep an
expired item for days, so expiry is always checked here as well.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Final

from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed
from webbpulse.identity.workload import OidcTrust

from waxtrail.db import TTL_ATTRIBUTE
from waxtrail.domains.events.organizations import TENANT_PREFIX

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from datetime import datetime

    from webbpulse.dynamodb import Item, Repository

IDENTITY_PREFIX: Final = "W#"
"""The sort-key prefix of a workload identity in its tenant's partition."""

TOKEN_PK_PREFIX: Final = "K#"  # noqa: S105
"""The partition-key prefix of a token, followed by its hash."""

TOKEN_SK: Final = "K"  # noqa: S105
"""The sort key of a token."""

TOKEN_PREFIX: Final = "wxt_"  # noqa: S105
"""What every token starts with, which no API key does."""

TOKEN_LIFETIME: Final = timedelta(minutes=15)
"""How long a token works for."""

REMOVED_RETENTION: Final = timedelta(days=30)
"""How long a removed identity's mark is kept before DynamoDB expires it."""

IDENTITY_ID_PATTERN: Final = r"^wid_[0-9A-HJKMNP-TV-Z]{26}_[0-9a-f]{32}$"
"""The shape of an identity id: its tenant's id and 128 random bits."""

_REMOVED_AT: Final = "removed_at"

_IDENTITY_ID: Final = re.compile(IDENTITY_ID_PATTERN)


@dataclass(frozen=True, slots=True)
class AwsRole:
    """Trusts the sessions of one IAM role.

    Attributes:
        role_arn: The role's ARN.
    """

    role_arn: str


@dataclass(frozen=True, slots=True)
class OidcSubject:
    """Trusts the tokens one OIDC issuer signs for a subject.

    Attributes:
        trust: The issuer, audience and subject pattern.
        claims: Further claims the token must carry with exactly these values.
    """

    trust: OidcTrust
    claims: Mapping[str, str] = field(default_factory=dict)


type Trust = AwsRole | OidcSubject
"""What a workload must prove to be given an identity's token."""


@dataclass(frozen=True, slots=True)
class WorkloadIdentity:
    """A workload a tenant lets in without a stored key.

    Attributes:
        identity_id: The id the workload names when it asks for a token.
        tenant_id: The tenant it belongs to.
        name: The label its tenant knows it by.
        scopes: The scopes its tokens carry.
        trust: What the workload must prove.
        created_at: When it was registered.
        created_by: The id of the API key that registered it.
    """

    identity_id: str
    tenant_id: str
    name: str
    scopes: tuple[str, ...]
    trust: Trust
    created_at: str
    created_by: str


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """A token as it is handed out, the only time its plaintext exists.

    Attributes:
        plaintext: The bearer token.
        expires_at: When it stops working, in epoch seconds.
    """

    plaintext: str = field(repr=False)
    expires_at: int


def new_identity_id(tenant_id: str) -> str:
    """Allocate an identity id.

    Args:
        tenant_id: The tenant the identity will belong to.

    Returns:
        The id.
    """
    return f"wid_{tenant_id}_{secrets.token_hex(16)}"


def is_token(credential: str) -> bool:
    """Tell a workload token from an API key.

    Args:
        credential: The bearer credential.

    Returns:
        True when it has a workload token's prefix.
    """
    return credential.startswith(TOKEN_PREFIX)


class WorkloadStore:
    """Reads and writes workload identities and their tokens."""

    def __init__(self, repository: Repository) -> None:
        """Bind the store to the event table.

        Args:
            repository: The repository over the event table.
        """
        self._repo = repository

    def add(self, identity: WorkloadIdentity) -> None:
        """Register an identity.

        Args:
            identity: The identity, with a fresh id.
        """
        self._repo.put(_identity_item(identity), condition=Attr("PK").not_exists())

    def find(self, identity_id: str) -> WorkloadIdentity | None:
        """Read a live identity by its id alone.

        Args:
            identity_id: The id, as a caller sent it.

        Returns:
            The identity, or None when there is none by that id or it was removed.
        """
        if _IDENTITY_ID.fullmatch(identity_id) is None:
            return None
        item = self._repo.get(_identity_key(identity_id), consistent=True)
        return None if item is None or _REMOVED_AT in item else _identity(item)

    def live(self, tenant_id: str) -> list[WorkloadIdentity]:
        """List a tenant's live identities.

        Args:
            tenant_id: The tenant.

        Returns:
            The identities, oldest first.
        """
        items = self._repo.iter_query(
            Key("PK").eq(f"{TENANT_PREFIX}{tenant_id}") & Key("SK").begins_with(IDENTITY_PREFIX), consistent=True
        )
        identities = [_identity(item) for item in items if _REMOVED_AT not in item]
        return sorted(identities, key=lambda identity: (identity.created_at, identity.identity_id))

    def registered_by(self, tenant_id: str, key_ids: Collection[str]) -> list[WorkloadIdentity]:
        """List the live identities some API keys registered.

        Args:
            tenant_id: The tenant.
            key_ids: The ids of the keys.

        Returns:
            The identities, oldest first.
        """
        return [identity for identity in self.live(tenant_id) if identity.created_by in key_ids]

    def remove(self, identity: WorkloadIdentity, now: datetime) -> bool:
        """Replace an identity with its removal mark, which also ends its tokens.

        Args:
            identity: The identity.
            now: When it was removed.

        Returns:
            True when this call removed it, False when it was already gone.
        """
        mark = {
            **_identity_item(identity),
            _REMOVED_AT: now.isoformat(),
            TTL_ATTRIBUTE: int((now + REMOVED_RETENTION).timestamp()),
        }
        try:
            self._repo.put(mark, condition=Attr("PK").exists() & Attr(_REMOVED_AT).not_exists())
        except ConditionFailed:
            return False
        return True

    def issue(self, identity: WorkloadIdentity, now: datetime) -> IssuedToken:
        """Mint a token for an identity whose workload has just proved itself.

        Args:
            identity: The identity.
            now: The current time.

        Returns:
            The token.
        """
        plaintext = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        expires_at = int((now + TOKEN_LIFETIME).timestamp())
        self._repo.put(
            {**_token_key(plaintext), "identity_id": identity.identity_id, TTL_ATTRIBUTE: expires_at},
            condition=Attr("PK").not_exists(),
        )
        return IssuedToken(plaintext=plaintext, expires_at=expires_at)

    def resolve(self, plaintext: str, now: datetime) -> WorkloadIdentity | None:
        """Find the identity a token speaks for.

        Args:
            plaintext: The bearer token.
            now: The current time.

        Returns:
            The identity, or None when the token is unknown or expired, or its identity was
            removed.
        """
        item = self._repo.get(_token_key(plaintext), consistent=True)
        if item is None or int(str(item[TTL_ATTRIBUTE])) <= now.timestamp():
            return None
        return self.find(str(item["identity_id"]))


def _identity_key(identity_id: str) -> Item:
    """Build an identity's key from its id.

    Args:
        identity_id: A well-formed identity id.

    Returns:
        The primary key.
    """
    tenant_id = identity_id.split("_")[1]
    return {"PK": f"{TENANT_PREFIX}{tenant_id}", "SK": f"{IDENTITY_PREFIX}{identity_id}"}


def _token_key(plaintext: str) -> Item:
    """Build a token's key from its plaintext.

    Args:
        plaintext: The token.

    Returns:
        The primary key.
    """
    return {"PK": f"{TOKEN_PK_PREFIX}{hashlib.sha256(plaintext.encode()).hexdigest()}", "SK": TOKEN_SK}


def _identity_item(identity: WorkloadIdentity) -> Item:
    """Build the item that stores an identity.

    Args:
        identity: The identity.

    Returns:
        The item.
    """
    item: Item = {
        **_identity_key(identity.identity_id),
        "identity_id": identity.identity_id,
        "tenant_id": identity.tenant_id,
        "name": identity.name,
        "scopes": list(identity.scopes),
        "created_at": identity.created_at,
        "created_by": identity.created_by,
    }
    if isinstance(identity.trust, AwsRole):
        return {**item, "role_arn": identity.trust.role_arn}
    trust = identity.trust.trust
    return {
        **item,
        "issuer": trust.issuer,
        "audience": trust.audience,
        "subject": trust.subject,
        "claims": dict(identity.trust.claims),
    }


def _identity(item: Item) -> WorkloadIdentity:
    """Read an identity from its item.

    Args:
        item: The stored item.

    Returns:
        The identity.
    """
    trust: Trust
    if "role_arn" in item:
        trust = AwsRole(role_arn=str(item["role_arn"]))
    else:
        trust = OidcSubject(
            trust=OidcTrust(issuer=str(item["issuer"]), audience=str(item["audience"]), subject=str(item["subject"])),
            claims={str(name): str(value) for name, value in item["claims"].items()},
        )
    return WorkloadIdentity(
        identity_id=str(item["identity_id"]),
        tenant_id=str(item["tenant_id"]),
        name=str(item["name"]),
        scopes=tuple(str(scope) for scope in item["scopes"]),
        trust=trust,
        created_at=str(item["created_at"]),
        created_by=str(item["created_by"]),
    )
