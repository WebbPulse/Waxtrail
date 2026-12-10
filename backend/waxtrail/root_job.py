"""The daily job that anchors every stream's latest checkpoint in one signed Merkle root.

EventBridge Scheduler runs `handler` shortly after each UTC midnight, for the day that just
closed. The job:

1. finds every stream that has a checkpoint and its latest one, listing each stream only
   after the checkpoint the previous day's manifest named, so a run lists what is new;
2. opens each latest checkpoint under its tenant's KEK and checks the body names the same
   stream and head as its key, so a mislabelled object cannot become a leaf;
3. builds the RFC 9162 Merkle tree whose leaves are `(tenant, organization, seq, hash)` in
   ascending `(tenant, organization)` order, each leaf hashing the RFC 8785 form of those
   four fields;
4. writes the manifest, every leaf in order, to `roots/<date>/manifest.json`, then the
   signed root statement to `roots/<date>/root.json`, both only if no object holds the key
   yet, under the bucket's compliance-mode Object Lock.

A shredded tenant's leaves stay in the tree, so the root still covers them, but its
manifest entries carry the leaf hash alone and nothing that names the tenant. A run that
finds the day's root already written does nothing; one that finds only the manifest, from
a run that stopped between the two writes, signs the stored manifest's root.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal, Protocol

import boto3
import rfc8785
from botocore.exceptions import ClientError
from pydantic import BaseModel, ConfigDict
from webbpulse.tenancy import OrgShredded

from waxtrail.checkpoint_job import (
    ALREADY_WRITTEN,
    CHECKPOINT_PREFIX,
    CheckpointRef,
    checkpoint_key,
    parse_checkpoint_key,
    stream_prefix,
)
from waxtrail.domains.events.store import StreamHead, iso
from waxtrail.merkle import inclusion_proof, leaf_hash, tree_root, verify_inclusion
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from mypy_boto3_kms import KMSClient
    from mypy_boto3_s3 import S3Client

    from waxtrail.sealing import SealingKeyring

ROOT_SCHEMA_VERSION: Final = 1
"""The version of the manifest's and the root statement's shape."""

ROOTS_PREFIX: Final = "roots/"
"""The prefix every daily root object key starts with."""

SIGNING_ALGORITHM: Final = "ECDSA_SHA_256"
"""The KMS signing algorithm, over the raw canonical statement."""

NOT_FOUND: Final = frozenset({"404", "NoSuchKey", "NotFound"})
"""The S3 error codes for a key that holds no object."""


class CheckpointMismatchError(ValueError):
    """A checkpoint's sealed body does not name the stream and head its key names."""


class RootSigner(Protocol):
    """Signs a root statement."""

    @property
    def key_id(self) -> str:
        """The signing key, as the statement's verifier looks it up."""
        ...

    def sign(self, message: bytes) -> bytes:
        """Sign a message.

        Args:
            message: The canonical statement.

        Returns:
            The DER-encoded signature.
        """
        ...


class KmsRootSigner:
    """Signs root statements with an asymmetric KMS key that never leaves KMS."""

    def __init__(self, kms: KMSClient, key_id: str) -> None:
        """Bind the signer to its key.

        Args:
            kms: The KMS client.
            key_id: The ECC_NIST_P256 signing key, by ARN.
        """
        self._kms = kms
        self._key_id = key_id

    @property
    def key_id(self) -> str:
        """The signing key's ARN."""
        return self._key_id

    def sign(self, message: bytes) -> bytes:
        """Sign a message with ECDSA over SHA-256.

        Args:
            message: The canonical statement, at most 4096 bytes.

        Returns:
            The DER-encoded signature.
        """
        response = self._kms.sign(
            KeyId=self._key_id, Message=message, MessageType="RAW", SigningAlgorithm=SIGNING_ALGORITHM
        )
        return response["Signature"]


@dataclass(frozen=True, slots=True)
class StreamLeaf:
    """One stream's latest checkpoint, as a leaf of the daily tree.

    Attributes:
        tenant_id: The tenant.
        organization_id: The organization.
        seq: The last sequence the checkpoint anchors.
        hash: The chain hash at that sequence.
    """

    tenant_id: str
    organization_id: str
    seq: int
    hash: str

    def data(self) -> bytes:
        """Serialise the leaf's fields as RFC 8785 canonical JSON.

        Returns:
            The bytes the leaf hash covers.
        """
        return rfc8785.dumps(
            {"tenant_id": self.tenant_id, "organization_id": self.organization_id, "seq": self.seq, "hash": self.hash}
        )

    def leaf_hash(self) -> bytes:
        """Hash the leaf as RFC 9162 does.

        Returns:
            `SHA-256(0x00 || data)`.
        """
        return leaf_hash(self.data())


class ManifestLeaf(BaseModel):
    """One leaf as the manifest lists it.

    Attributes:
        leaf_hash: The leaf hash, hex.
        tenant_id: The tenant, absent when shredded.
        organization_id: The organization, absent when shredded.
        seq: The anchored sequence, absent when shredded.
        hash: The anchored chain hash, absent when shredded.
        shredded: Whether the tenant was shredded, leaving the hash alone.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    leaf_hash: str
    tenant_id: str | None = None
    organization_id: str | None = None
    seq: int | None = None
    hash: str | None = None
    shredded: bool = False

    def stream(self) -> StreamLeaf | None:
        """Rebuild the leaf's stream fields.

        Returns:
            The stream leaf, or None when the tenant was shredded.
        """
        if self.tenant_id is None or self.organization_id is None or self.seq is None or self.hash is None:
            return None
        return StreamLeaf(tenant_id=self.tenant_id, organization_id=self.organization_id, seq=self.seq, hash=self.hash)


class RootManifest(BaseModel):
    """Every leaf of one day's tree, in tree order, and the root they hash to.

    Attributes:
        schema_version: The shape's version.
        date: The UTC day the root closes, `YYYY-MM-DD`.
        hash_algorithm: The hash every node uses.
        tree: The tree construction.
        leaf_order: How the leaves are ordered.
        tree_size: The number of leaves.
        root_hash: The root, hex.
        leaves: The leaves, in tree order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int
    date: str
    hash_algorithm: Literal["sha256"] = "sha256"
    tree: Literal["rfc9162"] = "rfc9162"
    leaf_order: Literal["tenant_id,organization_id"] = "tenant_id,organization_id"
    tree_size: int
    root_hash: str
    leaves: tuple[ManifestLeaf, ...]

    def leaf_hashes(self) -> list[bytes]:
        """List the leaf hashes in tree order.

        Returns:
            The raw leaf hashes.
        """
        return [bytes.fromhex(leaf.leaf_hash) for leaf in self.leaves]

    def body(self) -> bytes:
        """Serialise the manifest as RFC 8785 canonical JSON.

        Returns:
            The object body, with absent fields left out.
        """
        return rfc8785.dumps(self.model_dump(mode="json", exclude_none=True, exclude_defaults=False))

    def is_consistent(self) -> bool:
        """Tell whether the leaves really hash to the recorded root and size.

        Returns:
            True when they do.
        """
        hashes = self.leaf_hashes()
        return len(hashes) == self.tree_size and tree_root(hashes).hex() == self.root_hash


class RootStatement(BaseModel):
    """What a day's signature covers, signed as its RFC 8785 canonical JSON.

    Attributes:
        schema_version: The shape's version.
        date: The UTC day the root closes, `YYYY-MM-DD`.
        tree_size: The number of leaves.
        root_hash: The root, hex.
        manifest_key: Where the day's manifest is stored.
        manifest_sha256: The SHA-256 of the manifest's stored body, hex.
        previous_root_hash: The day before's root, hex, or None when there was none.
        computed_at: When the root was computed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int
    date: str
    tree_size: int
    root_hash: str
    manifest_key: str
    manifest_sha256: str
    previous_root_hash: str | None
    computed_at: str

    def body(self) -> bytes:
        """Serialise the statement as the bytes that are signed.

        Returns:
            The RFC 8785 canonical JSON.
        """
        return rfc8785.dumps(self.model_dump(mode="json"))


class RootSignature(BaseModel):
    """A signature over a root statement.

    Attributes:
        algorithm: The KMS signing algorithm.
        key_id: The signing key's ARN.
        value: The DER-encoded signature, base64.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    algorithm: Literal["ECDSA_SHA_256"] = SIGNING_ALGORITHM
    key_id: str
    value: str


class SignedRoot(BaseModel):
    """The day's `root.json`: the statement and its signature.

    Attributes:
        statement: What is signed.
        signature: The signature over the statement's canonical body.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    statement: RootStatement
    signature: RootSignature


class InclusionProof(BaseModel):
    """The audit path that ties one stream's leaf to a day's root.

    Attributes:
        date: The UTC day of the root.
        tree_size: The number of leaves in that day's tree.
        leaf_index: The stream's position in the tree.
        leaf: The stream's leaf.
        leaf_hash: The leaf's hash, hex.
        path: The sibling hashes from the leaf up, hex.
        root_hash: The root the path leads to, hex.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    date: str
    tree_size: int
    leaf_index: int
    leaf: ManifestLeaf
    leaf_hash: str
    path: tuple[str, ...]
    root_hash: str


def manifest_key(day: date) -> str:
    """Build the object key of a day's manifest.

    Args:
        day: The UTC day.

    Returns:
        `roots/<YYYY-MM-DD>/manifest.json`.
    """
    return f"{ROOTS_PREFIX}{day.isoformat()}/manifest.json"


def root_key(day: date) -> str:
    """Build the object key of a day's signed root statement.

    Args:
        day: The UTC day.

    Returns:
        `roots/<YYYY-MM-DD>/root.json`.
    """
    return f"{ROOTS_PREFIX}{day.isoformat()}/root.json"


def build_manifest(day: date, leaves: Mapping[StreamLeaf, bool]) -> RootManifest:
    """Order the leaves and compute the day's root.

    Args:
        day: The UTC day the root closes.
        leaves: Each stream's leaf, mapped to whether its tenant was shredded.

    Returns:
        The manifest, with shredded tenants' leaves reduced to their hashes.
    """
    ordered = sorted(leaves, key=lambda leaf: (leaf.tenant_id, leaf.organization_id))
    entries = tuple(
        ManifestLeaf(leaf_hash=leaf.leaf_hash().hex(), shredded=True)
        if leaves[leaf]
        else ManifestLeaf(
            leaf_hash=leaf.leaf_hash().hex(),
            tenant_id=leaf.tenant_id,
            organization_id=leaf.organization_id,
            seq=leaf.seq,
            hash=leaf.hash,
        )
        for leaf in ordered
    )
    hashes = [leaf.leaf_hash() for leaf in ordered]
    return RootManifest(
        schema_version=ROOT_SCHEMA_VERSION,
        date=day.isoformat(),
        tree_size=len(entries),
        root_hash=tree_root(hashes).hex(),
        leaves=entries,
    )


def prove(manifest: RootManifest, tenant_id: str, organization_id: str) -> InclusionProof:
    """Build the inclusion proof of one stream in a day's root.

    Args:
        manifest: The day's manifest.
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        The proof.

    Raises:
        LookupError: When the stream has no leaf in that day's tree.
    """
    hashes = manifest.leaf_hashes()
    for index, entry in enumerate(manifest.leaves):
        if (entry.tenant_id, entry.organization_id) == (tenant_id, organization_id):
            return InclusionProof(
                date=manifest.date,
                tree_size=manifest.tree_size,
                leaf_index=index,
                leaf=entry,
                leaf_hash=entry.leaf_hash,
                path=tuple(node.hex() for node in inclusion_proof(hashes, index)),
                root_hash=manifest.root_hash,
            )
    msg = f"stream {tenant_id}/{organization_id} has no leaf in the root for {manifest.date}."
    raise LookupError(msg)


def verify_proof(proof: InclusionProof, leaf: StreamLeaf, root_hash: str) -> bool:
    """Check that a stream's leaf is in the tree with a trusted root.

    The leaf hash is recomputed from the stream's fields, so a proof for different fields
    does not verify, and the root is the caller's, such as one read from a signed statement.

    Args:
        proof: The proof.
        leaf: The stream's leaf, as the verifier knows it.
        root_hash: The trusted root, hex.

    Returns:
        True only when the leaf, at the proof's index, leads to that root.
    """
    try:
        path = [bytes.fromhex(node) for node in proof.path]
        root = bytes.fromhex(root_hash)
    except ValueError:
        return False
    return verify_inclusion(leaf.leaf_hash(), proof.leaf_index, proof.tree_size, path, root)


@dataclass(frozen=True, slots=True)
class RootRun:
    """What one run did.

    Attributes:
        date: The UTC day the root closes.
        tree_size: The number of leaves.
        root_hash: The root, hex.
        shredded: Leaves whose tenant was shredded, kept as hashes alone.
        written: Whether this run wrote the root statement; False when it already existed.
    """

    date: str
    tree_size: int
    root_hash: str
    shredded: int
    written: bool


class RootJob:
    """Anchors every stream's latest checkpoint in a signed daily root."""

    def __init__(
        self,
        keyring: SealingKeyring,
        s3: S3Client,
        signer: RootSigner,
        *,
        bucket: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Bind the job to its keyring, bucket and signing key.

        Args:
            keyring: Opens each checkpoint under its tenant's KEK; never creates one.
            s3: The S3 client.
            signer: Signs the root statement.
            bucket: The Object Lock bucket that holds checkpoints and roots.
            now: The wall clock.
        """
        self._keyring = keyring
        self._s3 = s3
        self._signer = signer
        self._bucket = bucket
        self._now = now

    def run(self, day: date) -> RootRun:
        """Write the root for one UTC day, unless it is already written.

        Args:
            day: The UTC day the root closes.

        Returns:
            What the run did.

        Raises:
            CheckpointMismatchError: When a checkpoint's body disagrees with its key.
            ValueError: When a stored manifest does not hash to its own root.
        """
        existing = self._read(root_key(day))
        if existing is not None:
            stored = SignedRoot.model_validate_json(existing).statement
            manifest = self._stored_manifest(day)
            return RootRun(
                date=stored.date,
                tree_size=stored.tree_size,
                root_hash=stored.root_hash,
                shredded=0 if manifest is None else sum(leaf.shredded for leaf in manifest.leaves),
                written=False,
            )
        previous = self._stored_manifest(day - timedelta(days=1))
        manifest = self._write_manifest(day, build_manifest(day, self._leaves(previous)))
        statement = RootStatement(
            schema_version=ROOT_SCHEMA_VERSION,
            date=manifest.date,
            tree_size=manifest.tree_size,
            root_hash=manifest.root_hash,
            manifest_key=manifest_key(day),
            manifest_sha256=hashlib.sha256(manifest.body()).hexdigest(),
            previous_root_hash=None if previous is None else previous.root_hash,
            computed_at=iso(self._now()),
        )
        signature = self._signer.sign(statement.body())
        document = SignedRoot(
            statement=statement,
            signature=RootSignature(key_id=self._signer.key_id, value=base64.b64encode(signature).decode("ascii")),
        )
        written = self._put(root_key(day), rfc8785.dumps(document.model_dump(mode="json")))
        return RootRun(
            date=manifest.date,
            tree_size=manifest.tree_size,
            root_hash=manifest.root_hash,
            shredded=sum(leaf.shredded for leaf in manifest.leaves),
            written=written,
        )

    def _write_manifest(self, day: date, manifest: RootManifest) -> RootManifest:
        """Write the day's manifest, or adopt the one an interrupted run already wrote.

        Args:
            day: The UTC day.
            manifest: The manifest this run computed.

        Returns:
            The manifest now stored under the day's key.

        Raises:
            ValueError: When the stored manifest does not hash to its own root.
        """
        if self._put(manifest_key(day), manifest.body()):
            return manifest
        stored = self._stored_manifest(day)
        if stored is None or not stored.is_consistent():
            msg = f"the stored manifest for {day.isoformat()} does not hash to its root."
            raise ValueError(msg)
        return stored

    def _stored_manifest(self, day: date) -> RootManifest | None:
        """Read a day's manifest.

        Args:
            day: The UTC day.

        Returns:
            The manifest, or None when that day has none.
        """
        body = self._read(manifest_key(day))
        return None if body is None else RootManifest.model_validate_json(body)

    def _leaves(self, previous: RootManifest | None) -> dict[StreamLeaf, bool]:
        """Collect every stream's latest checkpoint as a leaf.

        Args:
            previous: The day before's manifest, whose checkpoints are listed after.

        Returns:
            Each stream's leaf, mapped to whether its tenant was shredded.
        """
        known: dict[str, str] = {}
        for entry in () if previous is None else previous.leaves:
            leaf = entry.stream()
            if leaf is not None:
                head = StreamHead(seq=leaf.seq, hash=leaf.hash)
                prefix = stream_prefix(leaf.tenant_id, leaf.organization_id)
                known[prefix] = checkpoint_key(leaf.tenant_id, leaf.organization_id, head)
        leaves: dict[StreamLeaf, bool] = {}
        for stream in self._prefixes(CHECKPOINT_PREFIX, depth=2):
            latest = self._latest(stream, known.get(stream))
            if latest is not None:
                leaf, shredded = self._open(latest)
                leaves[leaf] = shredded
        return leaves

    def _prefixes(self, prefix: str, *, depth: int) -> Iterator[str]:
        """List the key prefixes a given number of levels below one.

        Args:
            prefix: Where to start, ending in a slash.
            depth: How many levels down to go.

        Yields:
            Each prefix at that depth, ending in a slash.
        """
        paginator = self._s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix, Delimiter="/"):
            for common in page.get("CommonPrefixes", []):
                child = common.get("Prefix")
                if child is None:
                    continue
                if depth == 1:
                    yield child
                else:
                    yield from self._prefixes(child, depth=depth - 1)

    def _latest(self, stream: str, start_after: str | None) -> str | None:
        """Find a stream's latest checkpoint key.

        Sequences are zero-padded, so keys list in sequence order and the last is latest.

        Args:
            stream: The stream's key prefix.
            start_after: A checkpoint already known to exist, listed after, or None.

        Returns:
            The latest key, or None when the stream has none.
        """
        paginator = self._s3.get_paginator("list_objects_v2")
        pages = (
            paginator.paginate(Bucket=self._bucket, Prefix=stream)
            if start_after is None
            else paginator.paginate(Bucket=self._bucket, Prefix=stream, StartAfter=start_after)
        )
        latest = start_after
        for page in pages:
            for item in page.get("Contents", []):
                key = item.get("Key")
                if key is not None:
                    latest = key
        return latest

    def _open(self, key: str) -> tuple[StreamLeaf, bool]:
        """Open a checkpoint and check it names the stream and head its key does.

        Args:
            key: The checkpoint's key.

        Returns:
            The stream's leaf, and whether its tenant was shredded.

        Raises:
            CheckpointMismatchError: When the body disagrees with the key.
        """
        ref = parse_checkpoint_key(key)
        leaf = StreamLeaf(
            tenant_id=ref.tenant_id, organization_id=ref.organization_id, seq=ref.head.seq, hash=ref.head.hash
        )
        stored = self._s3.get_object(Bucket=self._bucket, Key=key)
        try:
            body = json.loads(
                self._keyring.open_object(ref.tenant_id, stored["Body"].read(), stored["Metadata"], object_key=key)
            )
        except OrgShredded:
            return leaf, True
        if not _matches(body, ref):
            msg = f"checkpoint {key} does not name the stream and head its key names."
            raise CheckpointMismatchError(msg)
        return leaf, False

    def _read(self, key: str) -> bytes | None:
        """Read an object.

        Args:
            key: The object key.

        Returns:
            The body, or None when no object holds the key.
        """
        try:
            return self._s3.get_object(Bucket=self._bucket, Key=key)["Body"].read()
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in NOT_FOUND:
                return None
            raise

    def _put(self, key: str, body: bytes) -> bool:
        """Write an object only if no object holds its key yet.

        Args:
            key: The object key.
            body: The body.

        Returns:
            True when written, False when the key already held an object.
        """
        try:
            self._s3.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
                ChecksumAlgorithm="SHA256",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != ALREADY_WRITTEN:
                raise
            return False
        return True


def _matches(body: object, ref: CheckpointRef) -> bool:
    """Tell whether an opened checkpoint body names the same stream and head as its key.

    Args:
        body: The parsed body.
        ref: What the key names.

    Returns:
        True when tenant, organization, seq and hash all agree.
    """
    if not isinstance(body, dict):
        return False
    return (body.get("tenant_id"), body.get("organization_id"), body.get("seq"), body.get("hash")) == (
        ref.tenant_id,
        ref.organization_id,
        ref.head.seq,
        ref.head.hash,
    )


def closed_day(event: Mapping[str, object], now: datetime) -> date:
    """Pick the UTC day a run closes.

    Args:
        event: The scheduler's payload; a `date` of `YYYY-MM-DD` names the day explicitly.
        now: The wall clock.

    Returns:
        The named day, or the UTC day before `now`.

    Raises:
        ValueError: When `date` is present but is not an ISO date.
    """
    named = event.get("date")
    if isinstance(named, str):
        return date.fromisoformat(named)
    if named is not None:
        msg = "date must be a YYYY-MM-DD string."
        raise ValueError(msg)
    return (now.astimezone(UTC) - timedelta(days=1)).date()


def handler(event: Mapping[str, object], context: object) -> dict[str, str | int | bool]:
    """Write one day's root, as the scheduled Lambda entrypoint.

    Args:
        event: The scheduler's payload; an optional `date` names the day.
        context: The Lambda context, unused.

    Returns:
        The run's outcome, which lands in the function's logs.

    Raises:
        RuntimeError: When the bucket or the signing key is not configured.
    """
    _ = context
    settings = get_settings()
    if settings.checkpoint_bucket is None or settings.root_signing_key_id is None:
        msg = "CHECKPOINT_BUCKET and ROOT_SIGNING_KEY_ID must be set for the daily root job."
        raise RuntimeError(msg)
    signer = KmsRootSigner(boto3.client("kms", region_name=settings.aws_region), settings.root_signing_key_id)
    run = RootJob(
        get_keyring(),
        boto3.client("s3", region_name=settings.aws_region),
        signer,
        bucket=settings.checkpoint_bucket,
    ).run(closed_day(event, datetime.now(UTC)))
    return {
        "date": run.date,
        "tree_size": run.tree_size,
        "root_hash": run.root_hash,
        "shredded": run.shredded,
        "written": run.written,
    }
