"""Pooled envelope encryption: one KMS key per environment, one KEK row per tenant, shred by tombstoning it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from webbpulse.dynamodb import Repository
from webbpulse.tenancy.sealed import EnvelopeOpenFailed

from waxtrail.db import KEYS_TABLE
from waxtrail.keyring import (
    KEK_VERSION,
    KekUnavailableError,
    TenantKeyring,
    TenantShreddedError,
    build_keyring,
    kek_pk,
)
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_kms import KMSClient
    from mypy_boto3_kms.type_defs import DecryptResponseTypeDef, GenerateDataKeyWithoutPlaintextResponseTypeDef

BINDINGS = {"stream": "S#t_a#ws_1", "seq": "1"}
FIXED_NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class CountingKms:
    """A KMS client that counts the calls it forwards."""

    def __init__(self, client: KMSClient) -> None:
        """Wrap a real (mocked) KMS client and create the environment key in it.

        Args:
            client: The client to forward to.
        """
        self.client = client
        self.key_id = client.create_key(Description="waxtrail tenant KEKs")["KeyMetadata"]["KeyId"]
        self.generated = 0
        self.decrypted = 0

    def generate_data_key_without_plaintext(
        self,
        *,
        KeyId: str,  # noqa: N803
        KeySpec: Literal["AES_256"],  # noqa: N803
        EncryptionContext: Mapping[str, str],  # noqa: N803
    ) -> GenerateDataKeyWithoutPlaintextResponseTypeDef:
        """Forward and count a GenerateDataKeyWithoutPlaintext call.

        Args:
            KeyId: The KMS key.
            KeySpec: The data key's spec.
            EncryptionContext: The context bound to the wrapped key.

        Returns:
            The KMS response.
        """
        self.generated += 1
        return self.client.generate_data_key_without_plaintext(
            KeyId=KeyId, KeySpec=KeySpec, EncryptionContext=EncryptionContext
        )

    def decrypt(
        self,
        *,
        CiphertextBlob: bytes,  # noqa: N803
        EncryptionContext: Mapping[str, str],  # noqa: N803
        KeyId: str,  # noqa: N803
    ) -> DecryptResponseTypeDef:
        """Forward and count a Decrypt call.

        Args:
            CiphertextBlob: The wrapped key.
            EncryptionContext: The context it was wrapped with.
            KeyId: The KMS key.

        Returns:
            The KMS response.
        """
        self.decrypted += 1
        return self.client.decrypt(CiphertextBlob=CiphertextBlob, EncryptionContext=EncryptionContext, KeyId=KeyId)


@pytest.fixture
def keys_table(table: Table) -> Repository:
    """Create the tables and return a repository over `keys`.

    Args:
        table: The mocked event table, created with the rest.

    Returns:
        The keys repository.
    """
    _ = table
    return Repository(KEYS_TABLE.logical_name, prefix=get_settings().dynamodb_table_prefix)


@pytest.fixture
def kms() -> CountingKms:
    """Create the environment's KMS key in mocked AWS.

    Returns:
        A counting client over it.
    """
    return CountingKms(boto3.client("kms", region_name=get_settings().aws_region))


def make_keyring(keys_table: Repository, kms: CountingKms) -> TenantKeyring:
    """Build a keyring over the mocked table and KMS key, with a fixed wall clock.

    Args:
        keys_table: The keys repository.
        kms: The counting KMS client.

    Returns:
        The keyring.
    """
    return TenantKeyring(keys_table, kms, kms_key_id=kms.key_id, now=lambda: FIXED_NOW)


def test_sealing_for_a_tenant_without_a_kek_creates_one(keys_table: Repository, kms: CountingKms) -> None:
    """The first seal lazily creates the tenant's KEK row, wrapped under the environment key."""
    keyring = make_keyring(keys_table, kms)
    assert keys_table.get({"pk": kek_pk("t_a"), "sk": KEK_VERSION}) is None

    sealed = keyring.encrypt("t_a", b"hello", purpose="event", bindings=BINDINGS)

    row = keys_table.get({"pk": kek_pk("t_a"), "sk": KEK_VERSION})
    assert row is not None
    assert str(row["kms_key_id"]).endswith(kms.key_id)
    assert "hello" not in sealed
    assert keyring.decrypt("t_a", sealed, purpose="event", bindings=BINDINGS) == b"hello"
    assert kms.generated == 1


def test_ensure_org_key_is_idempotent_across_keyrings(keys_table: Repository, kms: CountingKms) -> None:
    """A second writer, cold or warm, reuses the existing KEK and never wraps another."""
    first = make_keyring(keys_table, kms).ensure_org_key("t_a")
    second = make_keyring(keys_table, kms).ensure_org_key("t_a")

    assert first == second
    assert kms.generated == 1
    versions = keys_table.query_pages(Key("pk").eq(kek_pk("t_a")), consistent=True)
    assert len(list(keys_table.iter_all(versions, reason="completeness-check"))) == 1


def test_another_instance_opens_what_one_instance_sealed(keys_table: Repository, kms: CountingKms) -> None:
    """The KEK is the tenant's, not the process's: a cold keyring unwraps it through KMS."""
    sealed = make_keyring(keys_table, kms).encrypt("t_a", b"hello", purpose="event", bindings=BINDINGS)

    assert make_keyring(keys_table, kms).decrypt("t_a", sealed, purpose="event", bindings=BINDINGS) == b"hello"


def test_unwrapped_keks_are_cached(keys_table: Repository, kms: CountingKms) -> None:
    """Repeated seals for one tenant unwrap its KEK once."""
    keyring = make_keyring(keys_table, kms)
    for _ in range(5):
        keyring.encrypt("t_a", b"x", purpose="event", bindings=BINDINGS)

    assert kms.decrypted == 1


def test_shredding_one_tenant_leaves_the_others_readable(keys_table: Repository, kms: CountingKms) -> None:
    """After the KEK row is deleted, the tenant's data is unreadable everywhere; other tenants are untouched."""
    keyring = make_keyring(keys_table, kms)
    sealed_a = keyring.encrypt("t_a", b"tenant a", purpose="event", bindings=BINDINGS)
    sealed_b = keyring.encrypt("t_b", b"tenant b", purpose="event", bindings=BINDINGS)
    object_a = keyring.seal_object("t_a", b"checkpoint a", object_key="checkpoints/t_a/1.json")

    receipt = keyring.shred("t_a")

    assert receipt.versions == (KEK_VERSION,)
    assert receipt.unrecoverable_by == FIXED_NOW + timedelta(days=7)
    for reader in (keyring, make_keyring(keys_table, kms)):
        with pytest.raises(KekUnavailableError):
            reader.decrypt("t_a", sealed_a, purpose="event", bindings=BINDINGS)
        with pytest.raises(KekUnavailableError):
            reader.open_object("t_a", object_a, object_key="checkpoints/t_a/1.json")
        assert reader.decrypt("t_b", sealed_b, purpose="event", bindings=BINDINGS) == b"tenant b"


def test_decrypting_never_creates_a_kek(keys_table: Repository, kms: CountingKms) -> None:
    """Reading a shredded or unknown tenant fails instead of minting a fresh, useless key."""
    keyring = make_keyring(keys_table, kms)
    sealed = keyring.encrypt("t_a", b"x", purpose="event", bindings=BINDINGS)
    keyring.shred("t_a")

    with pytest.raises(KekUnavailableError):
        keyring.decrypt("t_a", sealed, purpose="event", bindings=BINDINGS)

    assert "wrapped_kek" not in (keys_table.get({"pk": kek_pk("t_a"), "sk": KEK_VERSION}) or {})


def test_a_shredded_tenant_is_never_given_a_new_kek(keys_table: Repository, kms: CountingKms) -> None:
    """After a shred, sealing fails for good instead of minting a fresh key nobody else revoked."""
    keyring = make_keyring(keys_table, kms)
    keyring.encrypt("t_a", b"x", purpose="event", bindings=BINDINGS)
    keyring.shred("t_a")
    generated = kms.generated

    with pytest.raises(TenantShreddedError):
        keyring.encrypt("t_a", b"y", purpose="event", bindings=BINDINGS)
    with pytest.raises(TenantShreddedError):
        make_keyring(keys_table, kms).ensure_org_key("t_a")

    assert kms.generated == generated
    row = keys_table.get({"pk": kek_pk("t_a"), "sk": KEK_VERSION})
    assert row is not None
    assert set(row) == {"pk", "sk", "shredded_at"}


def test_shredding_twice_keeps_the_tombstone(keys_table: Repository, kms: CountingKms) -> None:
    """A repeated shred is harmless and reports no key versions left to destroy."""
    keyring = make_keyring(keys_table, kms)
    keyring.ensure_org_key("t_a")

    assert keyring.shred("t_a").versions == (KEK_VERSION,)
    assert keyring.shred("t_a").versions == ()
    with pytest.raises(TenantShreddedError):
        keyring.ensure_org_key("t_a")


def test_a_value_sealed_for_one_tenant_does_not_open_as_another(keys_table: Repository, kms: CountingKms) -> None:
    """Each tenant's KEK is distinct, so ciphertext cannot be replayed across tenants."""
    keyring = make_keyring(keys_table, kms)
    sealed = keyring.encrypt("t_a", b"x", purpose="event", bindings=BINDINGS)
    keyring.ensure_org_key("t_b")

    with pytest.raises(EnvelopeOpenFailed):
        keyring.decrypt("t_b", sealed, purpose="event", bindings=BINDINGS)


def test_a_deployed_environment_without_a_kms_key_refuses_to_start() -> None:
    """Only local and test environments may fall back to the in-memory KMS stand-in."""
    settings = get_settings().model_copy(update={"environment": "production", "tenant_kms_key_id": None})
    assert settings.is_deployed

    with pytest.raises(RuntimeError, match="TENANT_KMS_KEY_ID"):
        build_keyring(settings)


def test_a_shred_on_one_instance_reaches_a_warm_instance_at_once(keys_table: Repository, kms: CountingKms) -> None:
    """Another keyring with the tenant's KEK cached refuses to seal or open the moment it is shredded."""
    shredder = make_keyring(keys_table, kms)
    warm = make_keyring(keys_table, kms)
    sealed = shredder.encrypt("t_a", b"secret", purpose="event", bindings=BINDINGS)
    assert warm.decrypt("t_a", sealed, purpose="event", bindings=BINDINGS) == b"secret"

    shredder.shred("t_a")

    with pytest.raises(TenantShreddedError):
        warm.decrypt("t_a", sealed, purpose="event", bindings=BINDINGS)
    with pytest.raises(TenantShreddedError):
        warm.encrypt("t_a", b"more", purpose="event", bindings=BINDINGS)


def test_sealing_without_create_never_mints_a_kek(keys_table: Repository, kms: CountingKms) -> None:
    """A caller that may not create keys fails on a tenant with none and leaves the key store untouched."""
    keyring = make_keyring(keys_table, kms)

    with pytest.raises(KekUnavailableError):
        keyring.seal_object("t_a", b"checkpoint", object_key="checkpoints/t_a/1.json", create=False)
    with pytest.raises(KekUnavailableError):
        keyring.encrypt("t_a", b"value", purpose="event", bindings=BINDINGS, create=False)

    assert keys_table.get({"pk": kek_pk("t_a"), "sk": KEK_VERSION}, consistent=True) is None
    assert kms.generated == 0


def test_sealing_without_create_uses_an_existing_kek(keys_table: Repository, kms: CountingKms) -> None:
    """Once a tenant has a KEK, sealing without create works and opens as usual."""
    keyring = make_keyring(keys_table, kms)
    keyring.ensure_org_key("t_a")

    sealed = keyring.seal_object("t_a", b"checkpoint", object_key="k", create=False)

    assert keyring.open_object("t_a", sealed, object_key="k") == b"checkpoint"
