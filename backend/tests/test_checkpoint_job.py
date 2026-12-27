"""The checkpoint job anchors moved stream heads as sealed, compliance-locked objects."""

from __future__ import annotations

import io
import json
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.exceptions import ClientError
from webbpulse.dynamodb import Repository

from waxtrail import checkpoint_job
from waxtrail.checkpoint_job import (
    Checkpointer,
    CheckpointRun,
    checkpoint_key,
    emit_metrics,
    handler,
    parse_checkpoint_key,
    stream_prefix,
)
from waxtrail.db import DIRTY_SHARD, KEYS_TABLE, TABLE
from waxtrail.domains.events.store import StreamHead, read_head
from waxtrail.offboarding import shred_tenant
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings, reset_settings_cache

from .tenants import TENANT_A, TENANT_B, TENANT_C
from .test_events_ingest import bearer, make_event, post

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_s3.type_defs import PutObjectOutputTypeDef

BUCKET = "waxtrail-test-checkpoints"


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
    client = boto3.client("s3", region_name=region)
    client.create_bucket(
        Bucket=BUCKET,
        ObjectLockEnabledForBucket=True,
        CreateBucketConfiguration={"LocationConstraint": region},  # pyright: ignore[reportArgumentType]
    )
    client.put_object_lock_configuration(
        Bucket=BUCKET,
        ObjectLockConfiguration={
            "ObjectLockEnabled": "Enabled",
            "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 1}},
        },
    )
    return client


def events() -> Repository:
    """Build a repository over the event table.

    Returns:
        The repository.
    """
    return Repository(TABLE, prefix=get_settings().dynamodb_table_prefix)


def dirty(tenant_id: str) -> bool:
    """Tell whether a stream still has a dirty mark.

    Args:
        tenant_id: The tenant, in organization `ws_1`.

    Returns:
        True when the stream's `D#` mark exists and is listed in the `dirty` index.
    """
    item = events().get({"PK": f"D#{tenant_id}#ws_1", "SK": "D"}, consistent=True)
    return item is not None and DIRTY_SHARD in item


def test_moved_heads_are_sealed_locked_and_marked_clean(client: TestClient, s3: S3Client) -> None:
    """Each moved stream gets one checkpoint at its head, sealed under its tenant's KEK."""
    post(client, bearer(TENANT_A), [make_event(), make_event()])
    post(client, bearer(TENANT_B), [make_event()])

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert (run.anchored, run.moved) == (2, 0)
    for tenant_id, seq in ((TENANT_A, 2), (TENANT_B, 1)):
        stream = read_head(events(), tenant_id, "ws_1")
        key = checkpoint_key(tenant_id, "ws_1", stream)
        stored = s3.get_object(Bucket=BUCKET, Key=key)
        assert stored["ObjectLockMode"] == "COMPLIANCE"
        sealed = stored["Body"].read()
        assert stream.hash.encode() not in sealed
        body = json.loads(get_keyring().open_object(tenant_id, sealed, stored["Metadata"], object_key=key))
        assert (body["tenant_id"], body["seq"], body["hash"]) == (tenant_id, seq, stream.hash)
        assert not dirty(tenant_id)
        assert stream.dirty_since is None


def test_a_locked_checkpoint_cannot_be_deleted(client: TestClient, s3: S3Client) -> None:
    """Compliance retention refuses deleting the checkpoint's version, for every principal."""
    post(client, bearer(TENANT_A), [make_event()])
    Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()
    key = checkpoint_key(TENANT_A, "ws_1", read_head(events(), TENANT_A, "ws_1"))
    version = s3.head_object(Bucket=BUCKET, Key=key)["VersionId"]

    with pytest.raises(ClientError, match="AccessDenied"):
        s3.delete_object(Bucket=BUCKET, Key=key, VersionId=version, BypassGovernanceRetention=True)


def test_a_clean_stream_is_not_anchored_again(client: TestClient, s3: S3Client) -> None:
    """A run with nothing moved writes nothing; a stream that moves again is anchored at its new head."""
    headers = bearer(TENANT_A)
    post(client, headers, [make_event()])
    checkpointer = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET)
    checkpointer.run()
    first = read_head(events(), TENANT_A, "ws_1")

    assert checkpointer.run().anchored == 0
    post(client, headers, [make_event()])
    assert checkpointer.run().anchored == 1
    second = read_head(events(), TENANT_A, "ws_1")
    keys = [item.get("Key") for item in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert keys == [checkpoint_key(TENANT_A, "ws_1", first), checkpoint_key(TENANT_A, "ws_1", second)]


class MovingS3:
    """An S3 client where the stream moves while its checkpoint is being written."""

    def __init__(self, s3: S3Client, client: TestClient) -> None:
        """Wrap the real client.

        Args:
            s3: The S3 client to forward to.
            client: The API client that moves the stream.
        """
        self.s3 = s3
        self.client = client
        self.headers = bearer(TENANT_A)

    def put_object(self, **kwargs: Any) -> PutObjectOutputTypeDef:
        """Write the object, then ingest one more event into the stream.

        Args:
            **kwargs: The PutObject arguments.

        Returns:
            The S3 response.
        """
        response = self.s3.put_object(**kwargs)
        post(self.client, self.headers, [make_event()])
        return response


def test_a_head_that_moves_during_its_checkpoint_stays_dirty(client: TestClient, s3: S3Client) -> None:
    """The clean mark is conditional on the head not moving, so the newer events are anchored next run."""
    post(client, bearer(TENANT_A), [make_event()])

    run = Checkpointer(events(), get_keyring(), MovingS3(s3, client), bucket=BUCKET).run()  # pyright: ignore[reportArgumentType]

    assert (run.anchored, run.moved) == (0, 1)
    assert dirty(TENANT_A)
    assert Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run().anchored == 1
    assert not dirty(TENANT_A)


def test_the_handler_runs_against_the_configured_bucket(
    client: TestClient, s3: S3Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduled entrypoint reads the bucket from settings and reports its counts."""
    post(client, bearer(TENANT_A), [make_event()])
    monkeypatch.setenv("CHECKPOINT_BUCKET", BUCKET)
    reset_settings_cache()

    assert handler({}, None) == {"anchored": 1, "moved": 0, "failed": 0, "shredded": 0}
    assert s3.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 1


def test_the_handler_refuses_to_run_without_a_bucket() -> None:
    """A missing bucket is a deployment error, not a silent no-op."""
    with pytest.raises(RuntimeError, match="CHECKPOINT_BUCKET"):
        handler({}, None)


def test_checkpoint_keys_never_collide() -> None:
    """Different heads at one sequence, and ids holding slashes, all get their own key."""
    one = StreamHead(seq=1, hash="a" * 64)
    other = StreamHead(seq=1, hash="b" * 64)

    keys = {
        checkpoint_key(TENANT_A, "ws_1", one),
        checkpoint_key(TENANT_A, "ws_1", other),
        checkpoint_key(TENANT_A, "ws_1/00000000000000000001", one),
        checkpoint_key(f"{TENANT_A}/ws_1", "00000000000000000001", one),
    }

    assert len(keys) == 4
    assert (
        checkpoint_key(TENANT_A, "ws/1", one) == f"checkpoints/{TENANT_A}/ws%2F1/00000000000000000001-{'a' * 64}.json"
    )


def test_an_existing_checkpoint_is_never_overwritten(client: TestClient, s3: S3Client) -> None:
    """The write is conditional, so a re-run over an already anchored head leaves the first object current."""
    post(client, bearer(TENANT_A), [make_event()])
    stream = read_head(events(), TENANT_A, "ws_1")
    key = checkpoint_key(TENANT_A, "ws_1", stream)
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"first")

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert run.anchored == 1
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"first"
    assert len(s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])) == 1
    assert not dirty(TENANT_A)


def drop_kek(tenant_id: str) -> None:
    """Delete a tenant's KEK row outright, as if it was never created.

    Args:
        tenant_id: The tenant.
    """
    keys = Repository(KEYS_TABLE.logical_name, prefix=get_settings().dynamodb_table_prefix)
    keys.delete({"pk": f"{tenant_id}#KEK", "sk": "0001"})


def test_one_failing_stream_does_not_stop_the_others(
    client: TestClient, s3: S3Client, caplog: pytest.LogCaptureFixture
) -> None:
    """A stream that cannot be sealed fails and stays dirty; every other stream is still anchored."""
    post(client, bearer(TENANT_A), [make_event()])
    post(client, bearer(TENANT_B), [make_event()])
    post(client, bearer(TENANT_C), [make_event()])
    drop_kek(TENANT_B)

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert (run.anchored, run.moved, run.failed) == (2, 0, 1)
    assert not dirty(TENANT_A)
    assert dirty(TENANT_B)
    assert not dirty(TENANT_C)
    assert f"D#{TENANT_B}#ws_1" in caplog.text


def test_the_checkpoint_job_never_creates_a_kek(client: TestClient, s3: S3Client) -> None:
    """A tenant with no KEK row fails its checkpoint rather than getting a fresh key."""
    post(client, bearer(TENANT_A), [make_event()])
    drop_kek(TENANT_A)

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert run.failed == 1
    keys = Repository(KEYS_TABLE.logical_name, prefix=get_settings().dynamodb_table_prefix)
    assert keys.get({"pk": f"{TENANT_A}#KEK", "sk": "0001"}, consistent=True) is None
    assert s3.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 0


def test_a_shredded_tenants_mark_is_dropped(client: TestClient, s3: S3Client) -> None:
    """A shredded stream can never be anchored, so its mark is deleted instead of failing every run."""
    post(client, bearer(TENANT_A), [make_event()])
    post(client, bearer(TENANT_B), [make_event()])
    get_keyring().shred(TENANT_B)

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert (run.anchored, run.failed, run.shredded) == (1, 0, 1)
    assert not dirty(TENANT_B)
    assert Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run() == CheckpointRun()


def test_shredding_a_tenant_clears_its_marks(client: TestClient, s3: S3Client) -> None:
    """Offboarding deletes every dirty mark the tenant holds and leaves other tenants' alone."""
    _ = s3
    post(client, bearer(TENANT_A), [make_event()])
    post(client, bearer(TENANT_A), [make_event(organization_id="ws_2")])
    post(client, bearer(TENANT_B), [make_event()])

    shred_tenant(get_keyring(), events(), TENANT_A)

    assert not dirty(TENANT_A)
    assert events().get({"PK": f"D#{TENANT_A}#ws_2", "SK": "D"}, consistent=True) is None
    assert dirty(TENANT_B)


def test_failures_do_not_use_up_a_shards_budget(
    client: TestClient, s3: S3Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Heads that keep failing at the front of a shard never stop a newer head behind them."""
    monkeypatch.setattr(checkpoint_job, "DIRTY_SHARDS", 1)
    monkeypatch.setattr(checkpoint_job, "MAX_HEADS_PER_SHARD", 1)
    all_in_shard_zero = events()
    for tenant_id in (TENANT_A, TENANT_B, TENANT_C):
        post(client, bearer(tenant_id), [make_event()])
        mark = all_in_shard_zero.get({"PK": f"D#{tenant_id}#ws_1", "SK": "D"}, consistent=True)
        assert mark is not None
        all_in_shard_zero.put({**mark, DIRTY_SHARD: "0"})
    drop_kek(TENANT_A)
    drop_kek(TENANT_B)

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert (run.anchored, run.failed) == (1, 2)
    assert not dirty(TENANT_C)


def test_the_handler_emits_failed_and_moved_as_embedded_metrics() -> None:
    """Non-zero counts become one EMF line in the `Waxtrail` namespace; a quiet run emits nothing."""
    out = io.StringIO()
    emit_metrics(CheckpointRun(anchored=3, moved=1, failed=2), "staging", stream=out)
    emit_metrics(CheckpointRun(anchored=3), "staging", stream=out)

    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    line = json.loads(lines[0])
    directive = line["_aws"]["CloudWatchMetrics"][0]
    assert directive["Namespace"] == "Waxtrail"
    assert directive["Dimensions"] == [["Environment"]]
    assert {metric["Name"] for metric in directive["Metrics"]} == {"CheckpointFailed", "CheckpointMoved"}
    assert (line["Environment"], line["CheckpointFailed"], line["CheckpointMoved"]) == ("staging", 2, 1)


def test_clearing_a_mark_never_writes_the_head(client: TestClient, s3: S3Client) -> None:
    """Anchoring leaves the head item exactly as the writer stored it."""
    post(client, bearer(TENANT_A), [make_event()])
    before = events().get({"PK": f"S#{TENANT_A}#ws_1", "SK": "HEAD"}, consistent=True)

    Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert events().get({"PK": f"S#{TENANT_A}#ws_1", "SK": "HEAD"}, consistent=True) == before


@pytest.mark.parametrize(
    ("tenant_id", "organization_id"), [(TENANT_A, "ws_1"), ("t/a", "ws 1"), (TENANT_A, "ws_1/00000000000000000001")]
)
def test_checkpoint_keys_parse_back_to_their_stream_and_head(tenant_id: str, organization_id: str) -> None:
    """Every key the job writes reads back as the stream and head it names, under the stream's prefix."""
    head = StreamHead(seq=42, hash="c" * 64)
    key = checkpoint_key(tenant_id, organization_id, head)

    ref = parse_checkpoint_key(key)

    assert (ref.tenant_id, ref.organization_id, ref.head) == (tenant_id, organization_id, head)
    assert key.startswith(stream_prefix(tenant_id, organization_id))


@pytest.mark.parametrize(
    "key",
    [
        "roots/2026-12-09/root.json",
        f"checkpoints/{TENANT_A}/ws_1/manifest.json",
        f"checkpoints/{TENANT_A}/ws_1/42-" + "c" * 64 + ".json",
        f"checkpoints/{TENANT_A}/ws_1/00000000000000000042-" + "c" * 63 + ".json",
        f"checkpoints/{TENANT_A}/ws_1/extra/00000000000000000042-" + "c" * 64 + ".json",
        "checkpoints/t/a/ws_1/00000000000000000042-" + "c" * 64 + ".json",
    ],
)
def test_anything_but_a_checkpoint_key_is_refused(key: str) -> None:
    """A key the job would not have written does not parse."""
    with pytest.raises(ValueError, match="not a checkpoint key"):
        parse_checkpoint_key(key)
