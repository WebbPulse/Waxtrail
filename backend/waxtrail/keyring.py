"""Pooled tenant encryption: one shared KMS key, one wrapped KEK per tenant, shred by delete.

A thin local seam shaped like the PLAT-243 interface of `webbpulse.tenancy`, which is not
released yet; when it is, `TenantKeyring` is swapped for the shared one and this module
goes. The design is PLAT-241's pooled model:

- One KMS key per environment wraps every tenant's key-encryption key (KEK). KMS is
  called with the encryption context `{org_id, product, purpose="kek"}`, so a wrapped KEK
  copied to another tenant's row does not unwrap.
- Each tenant's KEK lives wrapped in the `tenant-keys` table as `<tenant_id>#KEK` / `0001`. That
  table keeps seven days of point-in-time recovery and no backups.
- Values are sealed client-side with `webbpulse.tenancy.sealed`: a fresh data key per
  value, wrapped under the tenant's unwrapped KEK with key id `kek/<tenant_id>/<version>`.
- Shredding a tenant replaces its KEK rows with a tombstone holding no key material. Once
  the last recovery point that holds the wrapped KEK ages out, nothing anywhere can unwrap
  that tenant's data keys again, and the tombstone stops a new KEK being minted for it.

`ensure_org_key` is called lazily on the first seal, never on decrypt, and refuses a
tombstoned tenant: a tenant that has been shredded stays shredded. A caller that must never
mint a KEK, such as the checkpoint job, seals with `create=False`.

Every seal and open reads the tenant's KEK row consistently first, so a shred on one
instance is honoured by every other at once; the cache only saves the KMS `Decrypt`.
"""

from __future__ import annotations

import base64
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Final, Literal, Protocol

import boto3
from boto3.dynamodb.conditions import Attr, Key
from webbpulse.dynamodb import ConditionFailed, Repository
from webbpulse.tenancy.sealed import (
    DATA_KEY_BYTES,
    Envelope,
    EnvelopeOpenFailed,
    LocalKeyProvider,
    encryption_context,
    open_,
    seal,
)

from waxtrail.db import KEYS_TABLE
from waxtrail.settings import Settings, get_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from webbpulse.dynamodb import Item


PRODUCT: Final = "waxtrail"
"""The product bound into every encryption context."""

KEK_PURPOSE: Final = "kek"
"""The encryption-context purpose of a wrapped KEK."""

KEK_VERSION: Final = "0001"
"""The version every KEK is created at; rotation is off, so it is the only one."""

CACHE_TTL: Final = timedelta(minutes=15)
"""How long an unwrapped KEK is reused before KMS is asked again. The row is still read on
every use, so the TTL bounds KMS calls, never how long a shred takes to apply."""

CACHE_SIZE: Final = 1024
"""The most tenants whose unwrapped KEKs are held at once."""

PITR_WINDOW: Final = timedelta(days=7)
"""How long the `tenant-keys` table can be restored to a point before a shred."""

SHREDDED_AT: Final = "shredded_at"
"""The attribute that marks a KEK row as a shred tombstone, holding when the shred happened."""

LOCAL_KMS_KEY_ID: Final = "local"
"""The key id `LocalKekKms` reports, for workstations and tests with no KMS key."""


class KekUnavailableError(EnvelopeOpenFailed):
    """A tenant has no KEK, so nothing sealed for it can be opened: it was shredded or never sealed."""


class TenantShreddedError(KekUnavailableError):
    """A tenant was shredded: nothing sealed for it opens, and nothing new is sealed for it."""


class KekKmsClient(Protocol):
    """The two KMS calls the keyring makes, in boto3's own keyword spelling."""

    def generate_data_key_without_plaintext(
        self,
        *,
        KeyId: str,  # noqa: N803
        KeySpec: Literal["AES_256"],  # noqa: N803
        EncryptionContext: Mapping[str, str],  # noqa: N803
    ) -> Mapping[str, object]:
        """Return a fresh 256-bit key encrypted under `KeyId`, without its plaintext."""
        ...

    def decrypt(
        self,
        *,
        CiphertextBlob: bytes,  # noqa: N803
        EncryptionContext: Mapping[str, str],  # noqa: N803
        KeyId: str,  # noqa: N803
    ) -> Mapping[str, object]:
        """Unwrap a key, rejecting another KMS key or a mismatched encryption context."""
        ...


class LocalKekKms:
    """Stands in for KMS on a workstation: KEKs are wrapped under a key held in memory.

    Anything it wrapped is lost with the process, which is the point: it never leaves a
    workstation and is refused in a deployed environment.
    """

    def __init__(self, master_key: bytes | None = None) -> None:
        """Hold the wrapping key.

        Args:
            master_key: A 32-byte key, random when omitted.
        """
        self._provider = LocalKeyProvider(master_key or os.urandom(DATA_KEY_BYTES), key_id=LOCAL_KMS_KEY_ID)

    def generate_data_key_without_plaintext(
        self,
        *,
        KeyId: str,  # noqa: N803
        KeySpec: Literal["AES_256"],  # noqa: N803
        EncryptionContext: Mapping[str, str],  # noqa: N803
    ) -> Mapping[str, object]:
        """Return a fresh key wrapped under the in-memory key, bound to the context.

        Args:
            KeyId: Ignored; there is one local key.
            KeySpec: Ignored; the key is always 256 bits.
            EncryptionContext: The context the wrap is bound to.

        Returns:
            `{"CiphertextBlob": ..., "KeyId": "local"}`, as KMS shapes it.
        """
        _ = (KeyId, KeySpec)
        data_key = self._provider.generate_data_key(EncryptionContext["org_id"], EncryptionContext)
        return {"CiphertextBlob": data_key.wrapped, "KeyId": LOCAL_KMS_KEY_ID}

    def decrypt(
        self,
        *,
        CiphertextBlob: bytes,  # noqa: N803
        EncryptionContext: Mapping[str, str],  # noqa: N803
        KeyId: str,  # noqa: N803
    ) -> Mapping[str, object]:
        """Unwrap a key this instance wrapped for the same context.

        Args:
            CiphertextBlob: The wrapped key.
            EncryptionContext: The context it was wrapped with.
            KeyId: Ignored; there is one local key.

        Returns:
            `{"Plaintext": ...}`, as KMS shapes it.
        """
        _ = KeyId
        plaintext = self._provider.unwrap(
            EncryptionContext["org_id"], CiphertextBlob, LOCAL_KMS_KEY_ID, EncryptionContext
        )
        return {"Plaintext": plaintext}


@dataclass(frozen=True, slots=True)
class KekRef:
    """Which KEK a tenant has.

    Attributes:
        org_id: The tenant the KEK belongs to.
        version: The KEK version, such as `0001`.
        kms_key_id: The KMS key that wraps it.
        created_at: When it was created.
    """

    org_id: str
    version: str
    kms_key_id: str
    created_at: str


@dataclass(frozen=True, slots=True)
class WrappedKek:
    """A tenant's KEK as stored: wrapped by KMS, never in plaintext.

    Attributes:
        ref: Which KEK it is.
        ciphertext: The KMS ciphertext blob.
    """

    ref: KekRef
    ciphertext: bytes


@dataclass(frozen=True, slots=True)
class ShredReceipt:
    """Proof of a shred, for the tenant's offboarding record.

    Attributes:
        org_id: The tenant that was shredded.
        versions: The KEK versions deleted.
        shredded_at: When the rows were deleted.
        unrecoverable_by: When the last recovery point holding them ages out.
    """

    org_id: str
    versions: tuple[str, ...]
    shredded_at: datetime
    unrecoverable_by: datetime


def kek_pk(org_id: str) -> str:
    """Build the partition key of a tenant's KEK rows.

    Args:
        org_id: The tenant.

    Returns:
        `<org_id>#KEK`.
    """
    return f"{org_id}#KEK"


def kek_key_id(org_id: str, version: str) -> str:
    """Build the key id stamped on every data key a tenant's KEK wraps.

    Args:
        org_id: The tenant.
        version: The KEK version.

    Returns:
        `kek/<org_id>/<version>`.
    """
    return f"kek/{org_id}/{version}"


class TenantKeyring:
    """Seals and opens values for one tenant at a time under that tenant's KEK.

    Thread safe: the cache of unwrapped KEKs is guarded by a lock, so one keyring serves
    every request a warm Lambda handles.
    """

    def __init__(
        self,
        repository: Repository,
        kms: KekKmsClient,
        *,
        kms_key_id: str,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Bind the keyring to the `tenant-keys` table and the environment's KMS key.

        Args:
            repository: The repository over the `tenant-keys` table.
            kms: The KMS client.
            kms_key_id: The environment's shared KMS key, by ARN, id or alias.
            clock: A monotonic clock in seconds, for cache expiry.
            now: The wall clock, for row and receipt timestamps.
        """
        self._repo = repository
        self._kms = kms
        self._kms_key_id = kms_key_id
        self._clock = clock
        self._now = now
        self._cache: OrderedDict[str, tuple[float, WrappedKek, bytes]] = OrderedDict()
        self._lock = threading.Lock()

    def ensure_org_key(self, org_id: str) -> KekRef:
        """Return the tenant's KEK, creating it on first use.

        Idempotent: a tenant that has one gets it back with no KMS call, and two callers
        racing to create one both end up with the row that won.

        Args:
            org_id: The tenant.

        Returns:
            The tenant's KEK.

        Raises:
            TenantShreddedError: When the tenant was shredded.
        """
        existing = self._stored(org_id)
        if existing is not None:
            return existing.ref
        context = encryption_context(org_id, product=PRODUCT, purpose=KEK_PURPOSE)
        response = self._kms.generate_data_key_without_plaintext(
            KeyId=self._kms_key_id, KeySpec="AES_256", EncryptionContext=context
        )
        ciphertext = response["CiphertextBlob"]
        kms_key_id = response.get("KeyId", self._kms_key_id)
        if not isinstance(ciphertext, bytes) or not isinstance(kms_key_id, str):
            msg = "KMS returned a malformed GenerateDataKeyWithoutPlaintext response."
            raise TypeError(msg)
        ref = KekRef(org_id=org_id, version=KEK_VERSION, kms_key_id=kms_key_id, created_at=self._now().isoformat())
        row: Item = {
            "pk": kek_pk(org_id),
            "sk": KEK_VERSION,
            "wrapped_kek": base64.b64encode(ciphertext).decode("ascii"),
            "kms_key_id": ref.kms_key_id,
            "created_at": ref.created_at,
        }
        try:
            self._repo.put(row, condition=Attr("pk").not_exists())
        except ConditionFailed:
            winner = self._stored(org_id)
            if winner is None:
                raise
            return winner.ref
        return ref

    def encrypt(
        self,
        org_id: str,
        plaintext: bytes,
        *,
        purpose: str,
        bindings: Mapping[str, str],
        create: bool = True,
    ) -> str:
        """Seal one value for a tenant.

        Args:
            org_id: The tenant.
            plaintext: The bytes to seal.
            purpose: What the value is, bound into the additional data.
            bindings: Where it is stored, such as its stream and sequence, bound into the
                additional data so a sealed value moved to another row will not open.
            create: Whether to create the tenant's KEK when it has none.

        Returns:
            The envelope, as the `v1.<kid>.<wk>.<nonce>.<ct>` string.

        Raises:
            TenantShreddedError: When the tenant was shredded.
            KekUnavailableError: When the tenant has no KEK and `create` is false.
        """
        return self.encrypt_many(org_id, [(plaintext, bindings)], purpose=purpose, create=create)[0]

    def encrypt_many(
        self,
        org_id: str,
        values: Sequence[tuple[bytes, Mapping[str, str]]],
        *,
        purpose: str,
        create: bool = True,
    ) -> list[str]:
        """Seal several values for one tenant after a single check that its KEK is live.

        Args:
            org_id: The tenant.
            values: Each plaintext with the bindings it is sealed to.
            purpose: What the values are, bound into each one's additional data.
            create: Whether to create the tenant's KEK when it has none.

        Returns:
            Each envelope string, in the order given.

        Raises:
            TenantShreddedError: When the tenant was shredded.
            KekUnavailableError: When the tenant has no KEK and `create` is false.
        """
        version, kek = self._kek(org_id, create=create)
        provider = LocalKeyProvider(kek, key_id=kek_key_id(org_id, version))
        return [
            seal(provider, org_id, plaintext, aad=_aad(purpose, bindings)).to_attribute()
            for plaintext, bindings in values
        ]

    def decrypt(self, org_id: str, sealed: str, *, purpose: str, bindings: Mapping[str, str]) -> bytes:
        """Open one value sealed for a tenant. Never creates a KEK.

        Args:
            org_id: The tenant the caller acts for, never read from the stored value.
            sealed: The envelope string.
            purpose: The purpose it was sealed with.
            bindings: The bindings it was sealed with.

        Returns:
            The plaintext.

        Raises:
            KekUnavailableError: When the tenant has no KEK, such as after a shred.
            EnvelopeOpenFailed: When the value belongs to another tenant, its bindings
                differ, or it was tampered with.
            InvalidEnvelope: When `sealed` is not an envelope.
        """
        envelope = Envelope.from_attribute(sealed)
        version, kek = self._kek(org_id, create=False)
        provider = LocalKeyProvider(kek, key_id=kek_key_id(org_id, version))
        return open_(provider, org_id, envelope, aad=_aad(purpose, bindings))

    def opener(self, org_id: str, *, purpose: str) -> Callable[[str, Mapping[str, str]], bytes]:
        """Check once that a tenant's KEK is live and return a function that opens its values.

        For a reader that opens many values in one request, such as a page of events, so the
        KEK row is read once rather than once per value. Never creates a KEK.

        Args:
            org_id: The tenant the caller acts for, never read from the stored values.
            purpose: The purpose the values were sealed with.

        Returns:
            A function taking an envelope string and its bindings and returning the plaintext,
            which raises `EnvelopeOpenFailed` or `InvalidEnvelope` like `decrypt`.

        Raises:
            TenantShreddedError: When the tenant was shredded.
            KekUnavailableError: When the tenant has no KEK.
        """
        version, kek = self._kek(org_id, create=False)
        provider = LocalKeyProvider(kek, key_id=kek_key_id(org_id, version))

        def open_one(sealed: str, bindings: Mapping[str, str]) -> bytes:
            """Open one value sealed for the tenant.

            Args:
                sealed: The envelope string.
                bindings: The bindings it was sealed with.

            Returns:
                The plaintext.
            """
            return open_(provider, org_id, Envelope.from_attribute(sealed), aad=_aad(purpose, bindings))

        return open_one

    def seal_object(self, org_id: str, body: bytes, *, object_key: str, create: bool = True) -> bytes:
        """Seal an object body for a tenant, bound to the key it is stored under.

        Args:
            org_id: The tenant.
            body: The object's plaintext body.
            object_key: The storage key, bound into the additional data.
            create: Whether to create the tenant's KEK when it has none.

        Returns:
            The sealed body, the envelope string as ASCII bytes.

        Raises:
            TenantShreddedError: When the tenant was shredded.
            KekUnavailableError: When the tenant has no KEK and `create` is false.
        """
        sealed = self.encrypt(org_id, body, purpose="object", bindings={"object_key": object_key}, create=create)
        return sealed.encode("ascii")

    def open_object(self, org_id: str, sealed: bytes, *, object_key: str) -> bytes:
        """Open an object body sealed by `seal_object`. Never creates a KEK.

        Args:
            org_id: The tenant.
            sealed: The sealed body.
            object_key: The storage key it was sealed for.

        Returns:
            The plaintext body.

        Raises:
            KekUnavailableError: When the tenant has no KEK.
            EnvelopeOpenFailed: When the body does not open for this tenant and key.
        """
        return self.decrypt(org_id, sealed.decode("ascii"), purpose="object", bindings={"object_key": object_key})

    def shred(self, org_id: str) -> ShredReceipt:
        """Destroy every KEK a tenant has, making everything sealed for it unreadable for good.

        The current version's row becomes a tombstone with no key material, so the tenant
        cannot be given a fresh KEK afterwards; any other version is deleted.

        Args:
            org_id: The tenant.

        Returns:
            The receipt, with when the deletion stops being restorable.
        """
        versions = self._repo.query_pages(Key("pk").eq(kek_pk(org_id)), consistent=True)
        rows = [row for row in self._repo.iter_all(versions, reason="cleanup-sweep") if SHREDDED_AT not in row]
        shredded_at = self._now()
        self._repo.put({"pk": kek_pk(org_id), "sk": KEK_VERSION, SHREDDED_AT: shredded_at.isoformat()})
        for row in rows:
            if row["sk"] != KEK_VERSION:
                self._repo.delete({"pk": row["pk"], "sk": row["sk"]})
        with self._lock:
            self._cache.pop(org_id, None)
        return ShredReceipt(
            org_id=org_id,
            versions=tuple(str(row["sk"]) for row in rows),
            shredded_at=shredded_at,
            unrecoverable_by=shredded_at + PITR_WINDOW,
        )

    def _stored(self, org_id: str) -> WrappedKek | None:
        """Read a tenant's current KEK row, consistently.

        Args:
            org_id: The tenant.

        Returns:
            The wrapped KEK, or None when the tenant has none.

        Raises:
            TenantShreddedError: When the row is a shred tombstone.
        """
        row = self._repo.get({"pk": kek_pk(org_id), "sk": KEK_VERSION}, consistent=True)
        if row is None:
            return None
        if SHREDDED_AT in row:
            msg = f"tenant {org_id!r} was shredded at {row[SHREDDED_AT]}"
            raise TenantShreddedError(msg)
        ref = KekRef(
            org_id=org_id,
            version=str(row["sk"]),
            kms_key_id=str(row["kms_key_id"]),
            created_at=str(row["created_at"]),
        )
        return WrappedKek(ref=ref, ciphertext=base64.b64decode(str(row["wrapped_kek"])))

    def _kek(self, org_id: str, *, create: bool) -> tuple[str, bytes]:
        """Return a tenant's unwrapped KEK after a consistent read of its row.

        The row is read on every call, so a shred made through any instance is seen at once;
        a cached plaintext is used only while it still matches that row.

        Args:
            org_id: The tenant.
            create: Whether to create the KEK when the tenant has none.

        Returns:
            The KEK version and its 32 plaintext bytes.

        Raises:
            TenantShreddedError: When the tenant was shredded.
            KekUnavailableError: When the tenant has no KEK and `create` is false.
        """
        now = self._clock()
        try:
            stored = self._stored(org_id)
        except TenantShreddedError:
            with self._lock:
                self._cache.pop(org_id, None)
            raise
        if stored is not None:
            with self._lock:
                cached = self._cache.get(org_id)
                if cached is not None and cached[0] > now and cached[1] == stored:
                    self._cache.move_to_end(org_id)
                    return stored.ref.version, cached[2]
        if stored is None:
            if not create:
                msg = f"tenant {org_id!r} has no KEK"
                raise KekUnavailableError(msg)
            self.ensure_org_key(org_id)
            stored = self._stored(org_id)
            if stored is None:
                msg = f"tenant {org_id!r} KEK vanished after creation"
                raise KekUnavailableError(msg)
        context = encryption_context(org_id, product=PRODUCT, purpose=KEK_PURPOSE)
        response = self._kms.decrypt(
            CiphertextBlob=stored.ciphertext, EncryptionContext=context, KeyId=stored.ref.kms_key_id
        )
        plaintext = response["Plaintext"]
        if not isinstance(plaintext, bytes) or len(plaintext) != DATA_KEY_BYTES:
            msg = "KMS returned a malformed Decrypt response."
            raise TypeError(msg)
        with self._lock:
            self._cache[org_id] = (now + CACHE_TTL.total_seconds(), stored, plaintext)
            self._cache.move_to_end(org_id)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return stored.ref.version, plaintext


def _aad(purpose: str, bindings: Mapping[str, str]) -> dict[str, str]:
    """Build a sealed value's additional data.

    Args:
        purpose: What the value is.
        bindings: Where it is stored.

    Returns:
        The product, the purpose and the bindings.
    """
    return {**bindings, "product": PRODUCT, "purpose": purpose}


def build_keyring(settings: Settings) -> TenantKeyring:
    """Build a keyring from the settings.

    Args:
        settings: The settings naming the KMS key and the table prefix.

    Returns:
        A keyring over the real KMS key, or over `LocalKekKms` off a deployment.

    Raises:
        RuntimeError: When a deployed environment has no KMS key configured.
    """
    repository = Repository(
        KEYS_TABLE.logical_name,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
    )
    if settings.tenant_kms_key_id is None:
        if settings.is_deployed:
            msg = "TENANT_KMS_KEY_ID must be set in a deployed environment."
            raise RuntimeError(msg)
        return TenantKeyring(repository, LocalKekKms(), kms_key_id=LOCAL_KMS_KEY_ID)
    client: KekKmsClient = boto3.client("kms", region_name=settings.aws_region)
    return TenantKeyring(repository, client, kms_key_id=settings.tenant_kms_key_id)


@lru_cache(maxsize=1)
def get_keyring() -> TenantKeyring:
    """Return the process-wide keyring, so its KEK cache spans requests.

    Returns:
        The cached keyring.
    """
    return build_keyring(get_settings())


def reset_keyring_cache() -> None:
    """Drop the cached keyring, for tests that change the environment."""
    get_keyring.cache_clear()
