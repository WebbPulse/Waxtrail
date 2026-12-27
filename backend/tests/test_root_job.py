"""The daily root job anchors every stream's latest checkpoint in one signed Merkle root."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import boto3
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key
from webbpulse.dynamodb import Repository

from waxtrail.checkpoint_job import Checkpointer, checkpoint_key
from waxtrail.db import TABLE
from waxtrail.domains.events.store import StreamHead, read_head
from waxtrail.merkle import tree_root
from waxtrail.root_job import (
    CheckpointMismatchError,
    InclusionProof,
    KmsRootSigner,
    RootJob,
    RootManifest,
    SignedRoot,
    StreamLeaf,
    build_manifest,
    closed_day,
    handler,
    manifest_key,
    prove,
    root_key,
    verify_proof,
)
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings, reset_settings_cache

from .tenants import TENANT_A, TENANT_B, TENANT_C, TENANT_SHREDDED, TENANT_X
from .test_events_ingest import bearer, make_event, post

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_kms import KMSClient
    from mypy_boto3_s3 import S3Client

BUCKET = "waxtrail-test-roots"

DAY = date(2026, 12, 9)


@pytest.fixture
def s3(table: Table) -> S3Client:
    """Create the Object Lock bucket, with a compliance-mode default retention, in mocked AWS.

    Args:
        table: The mocked tables, created first.

    Returns:
        The S3 client.
    """
    _ = table
    region = get_settings().aws_region
    s3_client = boto3.client("s3", region_name=region)
    s3_client.create_bucket(
        Bucket=BUCKET,
        ObjectLockEnabledForBucket=True,
        CreateBucketConfiguration={"LocationConstraint": region},  # pyright: ignore[reportArgumentType]
    )
    s3_client.put_object_lock_configuration(
        Bucket=BUCKET,
        ObjectLockConfiguration={
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 1}},
        },
    )
    return s3_client


@pytest.fixture
def kms(table: Table) -> KMSClient:
    """Return a KMS client in the same mocked AWS.

    Args:
        table: The mocked tables, created first.

    Returns:
        The KMS client.
    """
    _ = table
    return boto3.client("kms", region_name=get_settings().aws_region)


@pytest.fixture
def signer(kms: KMSClient) -> KmsRootSigner:
    """Create an ECC P-256 signing key and a signer over it.

    Args:
        kms: The KMS client.

    Returns:
        The signer.
    """
    key = kms.create_key(KeySpec="ECC_NIST_P256", KeyUsage="SIGN_VERIFY")["KeyMetadata"]["KeyId"]
    return KmsRootSigner(kms, key)


def job(s3: S3Client, signer: KmsRootSigner) -> RootJob:
    """Build the job over the test bucket.

    Args:
        s3: The S3 client.
        signer: The signer.

    Returns:
        The job.
    """
    return RootJob(get_keyring(), s3, signer, bucket=BUCKET, now=lambda: datetime(2026, 12, 10, 0, 15, tzinfo=UTC))


def checkpoint(s3: S3Client) -> None:
    """Run one checkpoint pass over the test bucket.

    Args:
        s3: The S3 client.
    """
    Checkpointer(Repository(TABLE, prefix=get_settings().dynamodb_table_prefix), get_keyring(), s3, bucket=BUCKET).run()


def head(tenant_id: str) -> StreamLeaf:
    """Read a stream's current head as a leaf.

    Args:
        tenant_id: The tenant, in organization `ws_1`.

    Returns:
        The leaf.
    """
    stream = read_head(Repository(TABLE, prefix=get_settings().dynamodb_table_prefix), tenant_id, "ws_1")
    return StreamLeaf(tenant_id=tenant_id, organization_id="ws_1", seq=stream.seq, hash=stream.hash)


def manifest(s3: S3Client, day: date = DAY) -> RootManifest:
    """Read a day's stored manifest.

    Args:
        s3: The S3 client.
        day: The day.

    Returns:
        The manifest.
    """
    return RootManifest.model_validate_json(s3.get_object(Bucket=BUCKET, Key=manifest_key(day))["Body"].read())


def signed_root(s3: S3Client, day: date = DAY) -> SignedRoot:
    """Read a day's stored root statement.

    Args:
        s3: The S3 client.
        day: The day.

    Returns:
        The signed root.
    """
    return SignedRoot.model_validate_json(s3.get_object(Bucket=BUCKET, Key=root_key(day))["Body"].read())


def test_the_root_covers_every_stream_in_order_and_is_signed(
    client: TestClient, s3: S3Client, kms: KMSClient, signer: KmsRootSigner
) -> None:
    """The manifest lists each stream's latest checkpoint in tenant order, and KMS signs the root."""
    post(client, bearer(TENANT_B), [make_event()])
    post(client, bearer(TENANT_A), [make_event(), make_event()])
    checkpoint(s3)

    run = job(s3, signer).run(DAY)

    leaves = [head(TENANT_A), head(TENANT_B)]
    assert (run.tree_size, run.written, run.shredded) == (2, True, 0)
    assert run.root_hash == tree_root([leaf.leaf_hash() for leaf in leaves]).hex()
    stored = manifest(s3)
    assert [entry.stream() for entry in stored.leaves] == leaves
    assert stored.is_consistent()
    root = signed_root(s3)
    assert root.statement.root_hash == run.root_hash
    assert root.statement.previous_root_hash is None
    body = s3.get_object(Bucket=BUCKET, Key=manifest_key(DAY))["Body"].read()
    assert root.statement.manifest_sha256 == hashlib.sha256(body).hexdigest()
    public = load_der_public_key(kms.get_public_key(KeyId=signer.key_id)["PublicKey"])
    assert isinstance(public, ec.EllipticCurvePublicKey)
    public.verify(base64.b64decode(root.signature.value), root.statement.body(), ec.ECDSA(hashes.SHA256()))
    for key in (manifest_key(DAY), root_key(DAY)):
        assert s3.head_object(Bucket=BUCKET, Key=key)["ObjectLockMode"] == "COMPLIANCE"


def test_a_single_stream_root_is_its_leaf_hash(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """With one stream the root is that stream's domain-separated leaf hash."""
    post(client, bearer(TENANT_A), [make_event()])
    checkpoint(s3)

    run = job(s3, signer).run(DAY)

    assert run.tree_size == 1
    assert run.root_hash == head(TENANT_A).leaf_hash().hex()


def test_no_checkpoints_give_the_empty_root(s3: S3Client, signer: KmsRootSigner) -> None:
    """A day with no streams still gets a signed root, the empty tree's."""
    run = job(s3, signer).run(DAY)

    assert (run.tree_size, run.root_hash) == (0, hashlib.sha256(b"").hexdigest())
    assert signed_root(s3).statement.tree_size == 0


def test_only_the_latest_checkpoint_of_a_stream_is_a_leaf(
    client: TestClient, s3: S3Client, signer: KmsRootSigner
) -> None:
    """A stream checkpointed several times contributes its newest head once."""
    headers = bearer(TENANT_A)
    post(client, headers, [make_event()])
    checkpoint(s3)
    post(client, headers, [make_event(), make_event()])
    checkpoint(s3)

    job(s3, signer).run(DAY)

    assert [entry.stream() for entry in manifest(s3).leaves] == [head(TENANT_A)]
    assert head(TENANT_A).seq == 3


def test_the_next_day_lists_after_yesterday_and_chains_its_root(
    client: TestClient, s3: S3Client, signer: KmsRootSigner
) -> None:
    """The next root names the previous one and picks up checkpoints written since."""
    headers = bearer(TENANT_A)
    post(client, headers, [make_event()])
    checkpoint(s3)
    first = job(s3, signer).run(DAY)
    post(client, headers, [make_event()])
    post(client, bearer(TENANT_B), [make_event()])
    checkpoint(s3)

    second = job(s3, signer).run(date(2026, 12, 10))

    assert signed_root(s3, date(2026, 12, 10)).statement.previous_root_hash == first.root_hash
    assert [entry.stream() for entry in manifest(s3, date(2026, 12, 10)).leaves] == [head(TENANT_A), head(TENANT_B)]
    assert second.tree_size == 2


def test_a_second_run_for_the_day_writes_nothing(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """The root is written once; a rerun reports it without touching the bucket."""
    post(client, bearer(TENANT_A), [make_event()])
    checkpoint(s3)
    first = job(s3, signer).run(DAY)
    post(client, bearer(TENANT_B), [make_event()])
    checkpoint(s3)

    again = job(s3, signer).run(DAY)

    assert (again.written, again.root_hash, again.tree_size) == (False, first.root_hash, 1)


def test_an_interrupted_run_signs_the_stored_manifest(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """A manifest left without its root is signed as stored, even when streams moved since."""
    post(client, bearer(TENANT_A), [make_event()])
    checkpoint(s3)
    stored = build_manifest(DAY, {head(TENANT_A): False})
    s3.put_object(Bucket=BUCKET, Key=manifest_key(DAY), Body=stored.body(), IfNoneMatch="*")
    post(client, bearer(TENANT_B), [make_event()])
    checkpoint(s3)

    run = job(s3, signer).run(DAY)

    assert (run.tree_size, run.root_hash, run.written) == (1, stored.root_hash, True)
    assert signed_root(s3).statement.root_hash == stored.root_hash
    assert manifest(s3) == stored


def test_an_inconsistent_stored_manifest_is_refused(s3: S3Client, signer: KmsRootSigner) -> None:
    """A stored manifest whose leaves do not hash to its root is never signed."""
    forged = RootManifest(schema_version=1, date=DAY.isoformat(), tree_size=0, root_hash="00" * 32, leaves=())
    s3.put_object(Bucket=BUCKET, Key=manifest_key(DAY), Body=forged.body(), IfNoneMatch="*")

    with pytest.raises(ValueError, match="does not hash to its root"):
        job(s3, signer).run(DAY)


def test_a_shredded_tenant_stays_in_as_its_hash_alone(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """The shredded stream still counts towards the root, but the manifest names nothing of it."""
    post(client, bearer(TENANT_A), [make_event()])
    post(client, bearer(TENANT_SHREDDED), [make_event()])
    checkpoint(s3)
    shredded = head(TENANT_SHREDDED)
    get_keyring().shred(TENANT_SHREDDED)

    run = job(s3, signer).run(DAY)

    assert (run.tree_size, run.shredded) == (2, 1)
    assert run.root_hash == tree_root([head(TENANT_A).leaf_hash(), shredded.leaf_hash()]).hex()
    entry = manifest(s3).leaves[1]
    assert entry.shredded
    assert entry.leaf_hash == shredded.leaf_hash().hex()
    assert entry.stream() is None
    body = s3.get_object(Bucket=BUCKET, Key=manifest_key(DAY))["Body"].read()
    assert TENANT_SHREDDED.encode() not in body
    assert shredded.hash.encode() not in body


def test_a_checkpoint_whose_body_disagrees_with_its_key_is_refused(
    client: TestClient, s3: S3Client, signer: KmsRootSigner
) -> None:
    """A body naming another head than its key never becomes a leaf, and no root is written."""
    post(client, bearer(TENANT_A), [make_event()])
    checkpoint(s3)
    real = head(TENANT_A)
    lie = StreamHead(seq=real.seq + 1, hash="f" * 64)
    key = checkpoint_key(TENANT_A, "ws_1", lie)
    body = json.dumps({"tenant_id": TENANT_A, "organization_id": "ws_1", "seq": real.seq, "hash": real.hash}).encode()
    sealed = get_keyring().seal_object(TENANT_A, body, object_key=key, create=False)
    s3.put_object(Bucket=BUCKET, Key=key, Body=sealed.body, Metadata=sealed.metadata(), IfNoneMatch="*")

    with pytest.raises(CheckpointMismatchError):
        job(s3, signer).run(DAY)
    assert s3.list_objects_v2(Bucket=BUCKET, Prefix="roots/")["KeyCount"] == 0


def test_inclusion_proofs_verify_and_a_tampered_leaf_does_not(
    client: TestClient, s3: S3Client, signer: KmsRootSigner
) -> None:
    """Each stream proves into the signed root; changing any leaf field breaks the proof."""
    for tenant_id in (TENANT_A, TENANT_B, TENANT_C):
        post(client, bearer(tenant_id), [make_event()])
    checkpoint(s3)
    job(s3, signer).run(DAY)
    root = signed_root(s3).statement.root_hash

    for tenant_id in (TENANT_A, TENANT_B, TENANT_C):
        proof = prove(manifest(s3), tenant_id, "ws_1")
        assert verify_proof(InclusionProof.model_validate_json(proof.model_dump_json()), head(tenant_id), root)

    proof = prove(manifest(s3), TENANT_B, "ws_1")
    leaf = head(TENANT_B)
    for tampered in (
        StreamLeaf(tenant_id=TENANT_B, organization_id="ws_1", seq=leaf.seq + 1, hash=leaf.hash),
        StreamLeaf(tenant_id=TENANT_B, organization_id="ws_1", seq=leaf.seq, hash="0" * 64),
        StreamLeaf(tenant_id=TENANT_X, organization_id="ws_1", seq=leaf.seq, hash=leaf.hash),
    ):
        assert not verify_proof(proof, tampered, root)
    assert not verify_proof(proof, leaf, "00" * 32)
    assert not verify_proof(proof.model_copy(update={"path": ("zz",)}), leaf, root)


def test_a_stream_without_a_leaf_has_no_proof(s3: S3Client, signer: KmsRootSigner) -> None:
    """Asking for a stream the day's tree does not hold is an error."""
    job(s3, signer).run(DAY)

    with pytest.raises(LookupError):
        prove(manifest(s3), TENANT_A, "ws_1")


def test_the_closed_day_is_yesterday_unless_named() -> None:
    """A scheduled run closes the UTC day before it; a payload date overrides it."""
    now = datetime(2026, 12, 10, 0, 15, tzinfo=UTC)

    assert closed_day({}, now) == DAY
    assert closed_day({"date": "2026-11-30"}, now) == date(2026, 11, 30)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        closed_day({"date": 20261130}, now)


def test_the_handler_runs_against_the_configured_bucket_and_key(
    client: TestClient, s3: S3Client, signer: KmsRootSigner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entrypoint reads its bucket and key from settings and reports the root."""
    post(client, bearer(TENANT_A), [make_event()])
    checkpoint(s3)
    monkeypatch.setenv("CHECKPOINT_BUCKET", BUCKET)
    monkeypatch.setenv("ROOT_SIGNING_KEY_ID", signer.key_id)
    reset_settings_cache()

    outcome = handler({"date": DAY.isoformat()}, None)

    assert outcome == {
        "date": DAY.isoformat(),
        "tree_size": 1,
        "root_hash": head(TENANT_A).leaf_hash().hex(),
        "shredded": 0,
        "written": True,
    }


def test_the_handler_refuses_to_run_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing bucket or signing key is a deployment error, not a silent no-op."""
    monkeypatch.setenv("CHECKPOINT_BUCKET", BUCKET)
    reset_settings_cache()

    with pytest.raises(RuntimeError, match="ROOT_SIGNING_KEY_ID"):
        handler({}, None)
