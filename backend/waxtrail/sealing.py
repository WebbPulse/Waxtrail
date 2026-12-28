"""Waxtrail's sealing over the shared pooled keyring of `webbpulse.tenancy.crypto` (PLAT-243).

Every tenant's KEK is the shared `PooledKeyProvider`'s: generated under the environment's
pooled KMS key with the context `{org_id, product="waxtrail", purpose="kek"}` and stored
wrapped by `DynamoKekStore` in `waxtrail-<env>-tenant-keys` as `<tenant_id>#KEK` / `0001`.
`TenantKeyring` provisions a missing KEK and shreds; a shred leaves the `SHREDDED`
tombstone, so the tenant never gets a KEK again.

Values are sealed with the shared SealedSecret v1 and `SealedObject` formats under the
tenant's KEK. Their encryption context is the shared `{org_id, product, purpose}` plus the
row bindings Waxtrail needs, such as an event's stream and sequence or an object's key, so
a sealed value copied to another row or key does not open.

Two Waxtrail guarantees sit on top of the shared provider. Every seal and open first reads
the tenant's latest KEK row consistently, so a shred made through any instance is honoured
by every warm instance at once; the shared cache only saves the KMS `Decrypt`. And a caller
that must never write the key store, such as the checkpoint job, seals with `create=False`.

The shared API is asynchronous and Waxtrail's callers are not, so each keyring runs the
shared coroutines on one private event loop thread, which also serialises the provider's
cache and per-tenant locks.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from functools import lru_cache
from typing import TYPE_CHECKING, Final, Literal, override

import boto3
from webbpulse.dynamodb import Repository
from webbpulse.tenancy import OrgId, OrgKeyMissing, PooledKeyProvider, TenantKeyring, parse_org_id
from webbpulse.tenancy.sealed import (
    DATA_KEY_BYTES,
    LocalKeyProvider,
    SealedObject,
    SealedSecret,
    check_key_id_org,
    encryption_context,
    open_object,
    open_secret,
    seal_object,
    seal_secret,
)
from webbpulse.tenancy.store import DynamoKekStore

from waxtrail.db import KEYS_TABLE
from waxtrail.settings import Settings, get_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Mapping, Sequence
    from datetime import datetime

    from webbpulse.tenancy import KmsClient, ShredReceipt, WrappedKek


_LOG: Final = logging.getLogger(__name__)

PRODUCT: Final = "waxtrail"
"""The product bound into every encryption context."""

LOCAL_CMK_ARN: Final = "arn:aws:kms:local:000000000000:key/local"
"""The key `LocalKms` stands in for, on workstations and in tests with no KMS key."""


class LocalKms:
    """Stands in for KMS on a workstation: KEKs are wrapped under a key held in memory.

    Anything it wrapped is lost with the process, which is the point: it never leaves a
    workstation and is refused in a deployed environment.
    """

    def __init__(self, master_key: bytes | None = None) -> None:
        """Hold the wrapping key.

        Args:
            master_key: A 32-byte key, random when omitted.
        """
        self._provider = LocalKeyProvider(master_key or os.urandom(DATA_KEY_BYTES), key_id=LOCAL_CMK_ARN)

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
            `{"CiphertextBlob": ..., "KeyId": ...}`, as KMS shapes it.
        """
        _ = (KeyId, KeySpec)
        data_key = self._provider.generate_data_key(EncryptionContext["org_id"], EncryptionContext)
        return {"CiphertextBlob": data_key.wrapped, "KeyId": LOCAL_CMK_ARN}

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
        plaintext = self._provider.unwrap(EncryptionContext["org_id"], CiphertextBlob, LOCAL_CMK_ARN, EncryptionContext)
        return {"Plaintext": plaintext}

    def rotate_key_on_demand(self, *, KeyId: str) -> Mapping[str, object]:  # noqa: N803
        """Accept a rotation of the in-memory key, which has nothing to rotate.

        Args:
            KeyId: Ignored; there is one local key.

        Returns:
            `{"KeyId": ...}`, as KMS shapes it.
        """
        _ = KeyId
        return {"KeyId": LOCAL_CMK_ARN}


class UnreadableTenantKeyError(RuntimeError):
    """A tenant's stored KEK row lacks a field the shared keyring's format requires."""


class WaxtrailKekStore(DynamoKekStore):
    """The shared key store, failing by name on a KEK row in another format."""

    @override
    async def get(self, org_id: OrgId, version: int | None = None) -> WrappedKek | None:
        """Read a tenant's KEK as the shared store does.

        Args:
            org_id: The tenant.
            version: The version, or `None` for the latest.

        Returns:
            The wrapped KEK, or `None` when the tenant has no such version.

        Raises:
            OrgShredded: When `version` is `None` and the tenant has been shredded.
            UnreadableTenantKeyError: When the stored row lacks a required field, such as one
                written before the shared keyring.
        """
        try:
            return await super().get(org_id, version)
        except KeyError as error:
            msg = f"The KEK row of tenant {org_id} is not in the shared keyring's format: it has no {error} field."
            _LOG.exception(msg)
            raise UnreadableTenantKeyError(msg) from error


class _LoopThread:
    """One event loop on a daemon thread, which runs coroutines for synchronous callers."""

    def __init__(self) -> None:
        """Start the loop."""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="waxtrail-keyring", daemon=True)
        self._thread.start()

    def run[T](self, coroutine: Coroutine[object, object, T]) -> T:
        """Run a coroutine on the loop and wait for its result.

        Args:
            coroutine: The coroutine.

        Returns:
            Its result; its exception propagates.
        """
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    def close(self) -> None:
        """Stop the loop and wait for its thread."""
        if self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join()
        self._loop.close()


class SealingKeyring:
    """Seals and opens values for one tenant at a time under its KEK from the shared keyring.

    Thread safe: every shared call runs on the keyring's own event loop thread, so one
    keyring serves every request a warm Lambda handles.
    """

    def __init__(
        self,
        store: DynamoKekStore,
        kms: KmsClient,
        *,
        cmk_arn: str,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Bind the keyring to the key store and the environment's pooled KMS key.

        Args:
            store: The shared key store over `tenant-keys`.
            kms: The KMS client.
            cmk_arn: The environment's pooled KMS key.
            clock: A monotonic clock in seconds, for the shared KEK cache.
            now: The wall clock for shred receipts; the current UTC time when omitted.
        """
        self._store = store
        self._provider = PooledKeyProvider(kms, store, product=PRODUCT, cmk_arn=cmk_arn, clock=clock, now=now)
        self._keyring = TenantKeyring(self._provider, product=PRODUCT, s3_cmk_arn=cmk_arn)
        self._loop = _LoopThread()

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
            purpose: What the value is.
            bindings: Where it is stored, such as its stream and sequence, bound into the
                encryption context so a sealed value moved to another row will not open.
            create: Whether to create the tenant's KEK when it has none.

        Returns:
            The SealedSecret v1 JSON.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK and `create` is false.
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
            purpose: What the values are.
            create: Whether to create the tenant's KEK when it has none.

        Returns:
            Each SealedSecret v1 JSON, in the order given.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK and `create` is false.
        """
        tenant = parse_org_id(org_id)
        provider = self._loop.run(self._sealing_key(tenant, create=create))
        return [
            seal_secret(provider, tenant, plaintext, context=_context(tenant, purpose, bindings)).to_json()
            for plaintext, bindings in values
        ]

    def decrypt(self, org_id: str, sealed: str, *, purpose: str, bindings: Mapping[str, str]) -> bytes:
        """Open one value sealed for a tenant. Never creates a KEK.

        Args:
            org_id: The tenant the caller acts for, never read from the stored value.
            sealed: The SealedSecret v1 JSON.
            purpose: The purpose it was sealed with.
            bindings: The bindings it was sealed with.

        Returns:
            The plaintext.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK.
            EnvelopeOpenFailed: When the value belongs to another tenant, its bindings
                differ, or it was tampered with.
            InvalidEnvelope: When `sealed` is not a SealedSecret v1.
        """
        return self.opener(org_id, purpose=purpose)(sealed, bindings)

    def opener(self, org_id: str, *, purpose: str) -> Callable[[str, Mapping[str, str]], bytes]:
        """Check once that a tenant's KEK is live and return a function that opens its values.

        For a reader that opens many values in one request, such as a page of events, so the
        KEK row is read once rather than once per value. Never creates a KEK.

        Args:
            org_id: The tenant the caller acts for, never read from the stored values.
            purpose: The purpose the values were sealed with.

        Returns:
            A function taking a SealedSecret v1 JSON and its bindings and returning the
            plaintext, which raises `EnvelopeOpenFailed` or `InvalidEnvelope` like `decrypt`.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK.
        """
        tenant = parse_org_id(org_id)
        self._loop.run(self._require_live(tenant))
        providers: dict[str, LocalKeyProvider] = {}

        def open_one(sealed: str, bindings: Mapping[str, str]) -> bytes:
            """Open one value sealed for the tenant.

            Args:
                sealed: The SealedSecret v1 JSON.
                bindings: The bindings it was sealed with.

            Returns:
                The plaintext.
            """
            secret = SealedSecret.from_json(sealed)
            provider = providers.get(secret.kid)
            if provider is None:
                provider = providers[secret.kid] = self._loop.run(self._opening_key(tenant, secret.kid))
            return open_secret(provider, tenant, secret, context=_context(tenant, purpose, bindings))

        return open_one

    def seal_object(self, org_id: str, body: bytes, *, object_key: str, create: bool = True) -> SealedObject:
        """Seal an object body for a tenant, bound to the key it is stored under.

        Args:
            org_id: The tenant.
            body: The object's plaintext body.
            object_key: The storage key, bound into the encryption context.
            create: Whether to create the tenant's KEK when it has none.

        Returns:
            The sealed object: upload its `body` with its `metadata()`.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK and `create` is false.
        """
        tenant = parse_org_id(org_id)
        provider = self._loop.run(self._sealing_key(tenant, create=create))
        return seal_object(provider, tenant, body, context=_object_context(tenant, object_key))

    def open_object(self, org_id: str, body: bytes, metadata: Mapping[str, str], *, object_key: str) -> bytes:
        """Open an object sealed by `seal_object`. Never creates a KEK.

        Args:
            org_id: The tenant.
            body: The stored object body.
            metadata: The object's S3 user metadata.
            object_key: The storage key it was sealed for.

        Returns:
            The plaintext body.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK.
            EnvelopeOpenFailed: When the body does not open for this tenant and key.
            InvalidEnvelope: When the object carries no well-formed sealed header.
        """
        tenant = parse_org_id(org_id)
        sealed = SealedObject.from_metadata(body, metadata)
        self._loop.run(self._require_live(tenant))
        provider = self._loop.run(self._opening_key(tenant, sealed.kid))
        return open_object(provider, tenant, sealed, context=_object_context(tenant, object_key))

    def require_live(self, org_id: str) -> None:
        """Check that a tenant's KEK is live, for a reader of its unsealed attributes.

        Args:
            org_id: The tenant the caller acts for.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK.
        """
        self._loop.run(self._require_live(parse_org_id(org_id)))

    def shred(self, org_id: str) -> ShredReceipt:
        """Destroy every KEK a tenant has, making everything sealed for it unreadable for good.

        Args:
            org_id: The tenant.

        Returns:
            The receipt, with when the deletion stops being restorable.
        """
        return self._loop.run(self._keyring.shred(parse_org_id(org_id)))

    def close(self) -> None:
        """Stop the keyring's event loop thread."""
        self._loop.close()

    async def _require_live(self, org_id: OrgId) -> None:
        """Read the tenant's latest KEK row consistently and require one.

        Args:
            org_id: The tenant.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK.
        """
        if await self._store.get(org_id) is None:
            msg = f"Org {org_id} has no KEK."
            raise OrgKeyMissing(msg)

    async def _sealing_key(self, org_id: OrgId, *, create: bool) -> LocalKeyProvider:
        """A data-key provider over the tenant's latest KEK, after a consistent read of its row.

        Args:
            org_id: The tenant.
            create: Whether to provision the KEK when the tenant has none.

        Returns:
            A `LocalKeyProvider` stamped with the KEK's `kid`.

        Raises:
            OrgShredded: When the tenant was shredded.
            OrgKeyMissing: When the tenant has no KEK and `create` is false.
        """
        if await self._store.get(org_id) is None:
            if not create:
                msg = f"Org {org_id} has no KEK."
                raise OrgKeyMissing(msg)
            await self._keyring.ensure_org_key(org_id)
        ref, kek = await self._provider.current(org_id)
        return LocalKeyProvider(kek, key_id=ref.kid)

    async def _opening_key(self, org_id: OrgId, kid: str) -> LocalKeyProvider:
        """A data-key provider over the tenant's KEK version that `kid` names.

        Args:
            org_id: The tenant the caller acts for.
            kid: The stored key id.

        Returns:
            A `LocalKeyProvider` stamped with `kid`.

        Raises:
            EnvelopeOpenFailed: When `kid` names another tenant or a missing version.
        """
        check_key_id_org(org_id, kid)
        return LocalKeyProvider(await self._provider.resolve(org_id, kid), key_id=kid)


def _context(org_id: str, purpose: str, bindings: Mapping[str, str]) -> dict[str, str]:
    """Build a sealed value's encryption context.

    Args:
        org_id: The tenant.
        purpose: What the value is.
        bindings: Where it is stored.

    Returns:
        The bindings with the shared `{org_id, product, purpose}` over them.
    """
    return {**bindings, **encryption_context(org_id, product=PRODUCT, purpose=purpose)}


def _object_context(org_id: str, object_key: str) -> dict[str, str]:
    """Build a sealed object's encryption context.

    Args:
        org_id: The tenant.
        object_key: The storage key.

    Returns:
        The object purpose bound to the key.
    """
    return _context(org_id, "object", {"object_key": object_key})


def build_keyring(settings: Settings) -> SealingKeyring:
    """Build a keyring from the settings.

    Args:
        settings: The settings naming the KMS key and the table prefix.

    Returns:
        A keyring over the real KMS key, or over `LocalKms` off a deployment.

    Raises:
        RuntimeError: When a deployed environment has no KMS key configured.
    """
    store = WaxtrailKekStore(
        Repository(
            KEYS_TABLE.logical_name,
            prefix=settings.dynamodb_table_prefix,
            endpoint_url=settings.dynamodb_endpoint_url,
        )
    )
    if settings.tenant_kms_key_id is None:
        if settings.is_deployed:
            msg = "TENANT_KMS_KEY_ID must be set in a deployed environment."
            raise RuntimeError(msg)
        return SealingKeyring(store, LocalKms(), cmk_arn=LOCAL_CMK_ARN)
    client: KmsClient = boto3.client("kms", region_name=settings.aws_region)
    return SealingKeyring(store, client, cmk_arn=settings.tenant_kms_key_id)


@lru_cache(maxsize=1)
def get_keyring() -> SealingKeyring:
    """Return the process-wide keyring, so its KEK cache spans requests.

    Returns:
        The cached keyring.
    """
    return build_keyring(get_settings())


def reset_keyring_cache() -> None:
    """Stop and drop the cached keyring, for tests that change the environment."""
    if get_keyring.cache_info().currsize:
        get_keyring().close()
    get_keyring.cache_clear()
