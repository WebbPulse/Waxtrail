"""Pooled envelope encryption: one KMS key per environment, one KEK per tenant, shred leaves only a tombstone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from webbpulse.dynamodb import Repository
from webbpulse.tenancy import OrgKeyMissing, OrgShredded
from webbpulse.tenancy.sealed import EnvelopeOpenFailed
from webbpulse.tenancy.store import DynamoKekStore

from waxtrail.db import KEYS_TABLE
from waxtrail.sealing import SealingKeyring, UnreadableTenantKeyError, build_keyring
from waxtrail.settings import get_settings

from .tenants import TENANT_A, TENANT_B

if TYPE_CHECKING:
    from collections.abc import Mapping

    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_kms import KMSClient
    from mypy_boto3_kms.type_defs import (
        DecryptResponseTypeDef,
        GenerateDataKeyWithoutPlaintextResponseTypeDef,
        RotateKeyOnDemandResponseTypeDef,
    )

KEK_KEY = {"pk": f"{TENANT_A}#KEK", "sk": "0001"}
SHREDDED_KEY = {"pk": f"{TENANT_A}#KEK", "sk": "SHREDDED"}
BINDINGS = {"stream": f"S#{TENANT_A}#ws_1", "seq": "1"}
FIXED_NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class CountingKms:
    """A KMS client that counts the calls it forwards."""

    def __init__(self, client: KMSClient) -> None:
        """Wrap a real (mocked) KMS client and create the environment key in it.

        Args:
            client: The client to forward to.
        """
        self.client = client
        self.key_arn = client.create_key(Description="waxtrail tenant KEKs")["KeyMetadata"].get("Arn", "")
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

    def rotate_key_on_demand(self, *, KeyId: str) -> RotateKeyOnDemandResponseTypeDef:  # noqa: N803
        """Forward a RotateKeyOnDemand call.

        Args:
            KeyId: The KMS key.

        Returns:
            The KMS response.
        """
        return self.client.rotate_key_on_demand(KeyId=KeyId)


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


def make_keyring(keys_table: Repository, kms: CountingKms) -> SealingKeyring:
    """Build a keyring over the mocked table and KMS key, with a fixed wall clock.

    Args:
        keys_table: The keys repository.
        kms: The counting KMS client.

    Returns:
        The keyring.
    """
    return SealingKeyring(DynamoKekStore(keys_table), kms, cmk_arn=kms.key_arn, now=lambda: FIXED_NOW)


def test_sealing_for_a_tenant_without_a_kek_creates_one(keys_table: Repository, kms: CountingKms) -> None:
    """The first seal lazily creates the tenant's KEK row, wrapped under the environment key."""
    keyring = make_keyring(keys_table, kms)
    assert keys_table.get(KEK_KEY) is None

    sealed = keyring.encrypt(TENANT_A, b"hello", purpose="event", bindings=BINDINGS)

    row = keys_table.get(KEK_KEY)
    assert row is not None
    assert row["cmk_arn"] == kms.key_arn
    assert "hello" not in sealed
    assert keyring.decrypt(TENANT_A, sealed, purpose="event", bindings=BINDINGS) == b"hello"
    assert kms.generated == 1


def test_every_instance_seals_under_the_tenants_one_kek(keys_table: Repository, kms: CountingKms) -> None:
    """A second writer, cold or warm, reuses the existing KEK and never wraps another."""
    for _ in range(2):
        make_keyring(keys_table, kms).encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)

    assert kms.generated == 1
    versions = keys_table.query_pages(Key("pk").eq(KEK_KEY["pk"]), consistent=True)
    assert len(list(keys_table.iter_all(versions, reason="completeness-check"))) == 1


def test_another_instance_opens_what_one_instance_sealed(keys_table: Repository, kms: CountingKms) -> None:
    """The KEK is the tenant's, not the process's: a cold keyring unwraps it through KMS."""
    sealed = make_keyring(keys_table, kms).encrypt(TENANT_A, b"hello", purpose="event", bindings=BINDINGS)

    assert make_keyring(keys_table, kms).decrypt(TENANT_A, sealed, purpose="event", bindings=BINDINGS) == b"hello"


def test_unwrapped_keks_are_cached(keys_table: Repository, kms: CountingKms) -> None:
    """Repeated seals for one tenant unwrap its KEK once."""
    keyring = make_keyring(keys_table, kms)
    for _ in range(5):
        keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)

    assert kms.decrypted == 1


def test_shredding_one_tenant_leaves_the_others_readable(keys_table: Repository, kms: CountingKms) -> None:
    """After the KEK row is deleted, the tenant's data is unreadable everywhere; other tenants are untouched."""
    keyring = make_keyring(keys_table, kms)
    sealed_a = keyring.encrypt(TENANT_A, b"tenant a", purpose="event", bindings=BINDINGS)
    sealed_b = keyring.encrypt(TENANT_B, b"tenant b", purpose="event", bindings=BINDINGS)
    object_a = keyring.seal_object(TENANT_A, b"checkpoint a", object_key=f"checkpoints/{TENANT_A}/1.json")

    receipt = keyring.shred(TENANT_A)

    assert receipt.versions_deleted == 1
    assert receipt.unrecoverable_by == FIXED_NOW + timedelta(days=7)
    for reader in (keyring, make_keyring(keys_table, kms)):
        with pytest.raises(OrgShredded):
            reader.decrypt(TENANT_A, sealed_a, purpose="event", bindings=BINDINGS)
        with pytest.raises(OrgShredded):
            reader.open_object(
                TENANT_A, object_a.body, object_a.metadata(), object_key=f"checkpoints/{TENANT_A}/1.json"
            )
        assert reader.decrypt(TENANT_B, sealed_b, purpose="event", bindings=BINDINGS) == b"tenant b"


def test_decrypting_never_creates_a_kek(keys_table: Repository, kms: CountingKms) -> None:
    """Reading for a tenant with no KEK fails instead of minting a fresh, useless key."""
    keyring = make_keyring(keys_table, kms)
    sealed = keyring.encrypt(TENANT_B, b"x", purpose="event", bindings=BINDINGS)

    with pytest.raises(OrgKeyMissing):
        keyring.decrypt(TENANT_A, sealed, purpose="event", bindings=BINDINGS)

    assert keys_table.get(KEK_KEY, consistent=True) is None


def test_a_shredded_tenant_is_never_given_a_new_kek(keys_table: Repository, kms: CountingKms) -> None:
    """After a shred, sealing fails for good instead of minting a fresh key nobody else revoked."""
    keyring = make_keyring(keys_table, kms)
    keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)
    keyring.shred(TENANT_A)
    generated = kms.generated

    with pytest.raises(OrgShredded):
        keyring.encrypt(TENANT_A, b"y", purpose="event", bindings=BINDINGS)
    with pytest.raises(OrgShredded):
        make_keyring(keys_table, kms).encrypt(TENANT_A, b"z", purpose="event", bindings=BINDINGS)

    assert kms.generated == generated
    assert keys_table.get(KEK_KEY, consistent=True) is None
    tombstone = keys_table.get(SHREDDED_KEY, consistent=True)
    assert tombstone is not None
    assert set(tombstone) == {"pk", "sk", "shredded_at"}


def test_shredding_twice_keeps_the_tombstone(keys_table: Repository, kms: CountingKms) -> None:
    """A repeated shred is harmless and reports no key versions left to destroy."""
    keyring = make_keyring(keys_table, kms)
    keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)

    assert keyring.shred(TENANT_A).versions_deleted == 1
    assert keyring.shred(TENANT_A).versions_deleted == 0
    with pytest.raises(OrgShredded):
        keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)


def test_a_value_sealed_for_one_tenant_does_not_open_as_another(keys_table: Repository, kms: CountingKms) -> None:
    """Each tenant's KEK is distinct, so ciphertext cannot be replayed across tenants."""
    keyring = make_keyring(keys_table, kms)
    sealed = keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)
    keyring.encrypt(TENANT_B, b"x", purpose="event", bindings=BINDINGS)

    with pytest.raises(EnvelopeOpenFailed):
        keyring.decrypt(TENANT_B, sealed, purpose="event", bindings=BINDINGS)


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
    sealed = shredder.encrypt(TENANT_A, b"secret", purpose="event", bindings=BINDINGS)
    assert warm.decrypt(TENANT_A, sealed, purpose="event", bindings=BINDINGS) == b"secret"

    shredder.shred(TENANT_A)

    with pytest.raises(OrgShredded):
        warm.decrypt(TENANT_A, sealed, purpose="event", bindings=BINDINGS)
    with pytest.raises(OrgShredded):
        warm.encrypt(TENANT_A, b"more", purpose="event", bindings=BINDINGS)


def test_sealing_without_create_never_mints_a_kek(keys_table: Repository, kms: CountingKms) -> None:
    """A caller that may not create keys fails on a tenant with none and leaves the key store untouched."""
    keyring = make_keyring(keys_table, kms)

    with pytest.raises(OrgKeyMissing):
        keyring.seal_object(TENANT_A, b"checkpoint", object_key=f"checkpoints/{TENANT_A}/1.json", create=False)
    with pytest.raises(OrgKeyMissing):
        keyring.encrypt(TENANT_A, b"value", purpose="event", bindings=BINDINGS, create=False)

    assert keys_table.get(KEK_KEY, consistent=True) is None
    assert kms.generated == 0


def test_sealing_without_create_uses_an_existing_kek(keys_table: Repository, kms: CountingKms) -> None:
    """Once a tenant has a KEK, sealing without create works and opens as usual."""
    keyring = make_keyring(keys_table, kms)
    keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)

    sealed = keyring.seal_object(TENANT_A, b"checkpoint", object_key="k", create=False)

    assert keyring.open_object(TENANT_A, sealed.body, sealed.metadata(), object_key="k") == b"checkpoint"


def test_a_sealed_value_moved_to_another_row_does_not_open(keys_table: Repository, kms: CountingKms) -> None:
    """The stream and sequence are bound in, so an event's ciphertext cannot stand in for another's."""
    keyring = make_keyring(keys_table, kms)
    sealed = keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)

    with pytest.raises(EnvelopeOpenFailed):
        keyring.decrypt(TENANT_A, sealed, purpose="event", bindings={**BINDINGS, "seq": "2"})
    with pytest.raises(EnvelopeOpenFailed):
        keyring.decrypt(TENANT_A, sealed, purpose="cursor", bindings=BINDINGS)


def test_a_sealed_object_copied_to_another_key_does_not_open(keys_table: Repository, kms: CountingKms) -> None:
    """The storage key is bound in, so a checkpoint cannot be replayed under another name."""
    keyring = make_keyring(keys_table, kms)
    sealed = keyring.seal_object(TENANT_A, b"checkpoint", object_key="k")

    with pytest.raises(EnvelopeOpenFailed):
        keyring.open_object(TENANT_A, sealed.body, sealed.metadata(), object_key="other")


def test_a_key_row_in_the_old_format_fails_by_name(keys_table: Repository, caplog: pytest.LogCaptureFixture) -> None:
    """A row written before the shared keyring raises and logs what is wrong with it, and is left as it was."""
    old_row = {**KEK_KEY, "wrapped_kek": b"old", "kms_key_id": "key", "created_at": FIXED_NOW.isoformat()}
    keys_table.put(old_row)
    keyring = build_keyring(get_settings())

    with pytest.raises(UnreadableTenantKeyError, match=rf"{TENANT_A}.*no 'wrapped' field"):
        keyring.encrypt(TENANT_A, b"x", purpose="event", bindings=BINDINGS)
    with pytest.raises(UnreadableTenantKeyError):
        keyring.opener(TENANT_A, purpose="event")

    assert f"The KEK row of tenant {TENANT_A} is not in the shared keyring's format" in caplog.text
    row = keys_table.get(KEK_KEY)
    assert row is not None
    assert row.keys() == old_row.keys()
