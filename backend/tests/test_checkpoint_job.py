"""The checkpoint job anchors moved stream heads as sealed, compliance-locked objects."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from botocore.exceptions import ClientError
from webbpulse.dynamodb import Repository

from waxtrail.checkpoint_job import Checkpointer, checkpoint_key, handler
from waxtrail.db import DIRTY_SHARD, TABLE
from waxtrail.domains.events.store import StreamHead, read_head
from waxtrail.keyring import get_keyring
from waxtrail.settings import get_settings, reset_settings_cache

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


def head(tenant_id: str) -> dict[str, Any]:
    """Read a stream's raw head item.

    Args:
        tenant_id: The tenant, in organization `ws_1`.

    Returns:
        The head item.
    """
    item = events().get({"PK": f"S#{tenant_id}#ws_1", "SK": "HEAD"}, consistent=True)
    assert item is not None
    return dict(item)


def test_moved_heads_are_sealed_locked_and_marked_clean(client: TestClient, s3: S3Client) -> None:
    """Each moved stream gets one checkpoint at its head, sealed under its tenant's KEK."""
    post(client, bearer("t_a"), [make_event(), make_event()])
    post(client, bearer("t_b"), [make_event()])

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert (run.anchored, run.moved) == (2, 0)
    for tenant_id, seq in (("t_a", 2), ("t_b", 1)):
        stream = read_head(events(), tenant_id, "ws_1")
        key = checkpoint_key(tenant_id, "ws_1", stream)
        stored = s3.get_object(Bucket=BUCKET, Key=key)
        assert stored["ObjectLockMode"] == "COMPLIANCE"
        sealed = stored["Body"].read()
        assert stream.hash.encode() not in sealed
        body = json.loads(get_keyring().open_object(tenant_id, sealed, object_key=key))
        assert (body["tenant_id"], body["seq"], body["hash"]) == (tenant_id, seq, stream.hash)
        assert DIRTY_SHARD not in head(tenant_id)
        assert stream.dirty_since is None


def test_a_locked_checkpoint_cannot_be_deleted(client: TestClient, s3: S3Client) -> None:
    """Compliance retention refuses deleting the checkpoint's version, for every principal."""
    post(client, bearer("t_a"), [make_event()])
    Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()
    key = checkpoint_key("t_a", "ws_1", read_head(events(), "t_a", "ws_1"))
    version = s3.head_object(Bucket=BUCKET, Key=key)["VersionId"]

    with pytest.raises(ClientError, match="AccessDenied"):
        s3.delete_object(Bucket=BUCKET, Key=key, VersionId=version, BypassGovernanceRetention=True)


def test_a_clean_stream_is_not_anchored_again(client: TestClient, s3: S3Client) -> None:
    """A run with nothing moved writes nothing; a stream that moves again is anchored at its new head."""
    headers = bearer("t_a")
    post(client, headers, [make_event()])
    checkpointer = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET)
    checkpointer.run()
    first = read_head(events(), "t_a", "ws_1")

    assert checkpointer.run().anchored == 0
    post(client, headers, [make_event()])
    assert checkpointer.run().anchored == 1
    second = read_head(events(), "t_a", "ws_1")
    keys = [item.get("Key") for item in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert keys == [checkpoint_key("t_a", "ws_1", first), checkpoint_key("t_a", "ws_1", second)]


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
        self.headers = bearer("t_a")

    def put_object(self, **kwargs: Any) -> PutObjectOutputTypeDef:  # noqa: ANN401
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
    post(client, bearer("t_a"), [make_event()])

    run = Checkpointer(events(), get_keyring(), MovingS3(s3, client), bucket=BUCKET).run()  # pyright: ignore[reportArgumentType]

    assert (run.anchored, run.moved) == (0, 1)
    assert DIRTY_SHARD in head("t_a")
    assert Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run().anchored == 1
    assert DIRTY_SHARD not in head("t_a")


def test_the_handler_runs_against_the_configured_bucket(
    client: TestClient, s3: S3Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduled entrypoint reads the bucket from settings and reports its counts."""
    post(client, bearer("t_a"), [make_event()])
    monkeypatch.setenv("CHECKPOINT_BUCKET", BUCKET)
    reset_settings_cache()

    assert handler({}, None) == {"anchored": 1, "moved": 0, "failed": 0}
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
        checkpoint_key("t_a", "ws_1", one),
        checkpoint_key("t_a", "ws_1", other),
        checkpoint_key("t_a", "ws_1/00000000000000000001", one),
        checkpoint_key("t_a/ws_1", "00000000000000000001", one),
    }

    assert len(keys) == 4
    assert checkpoint_key("t_a", "ws/1", one) == f"checkpoints/t_a/ws%2F1/00000000000000000001-{'a' * 64}.json"


def test_an_existing_checkpoint_is_never_overwritten(client: TestClient, s3: S3Client) -> None:
    """The write is conditional, so a re-run over an already anchored head leaves the first object current."""
    post(client, bearer("t_a"), [make_event()])
    stream = read_head(events(), "t_a", "ws_1")
    key = checkpoint_key("t_a", "ws_1", stream)
    s3.put_object(Bucket=BUCKET, Key=key, Body=b"first")

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert run.anchored == 1
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == b"first"
    assert len(s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])) == 1
    assert DIRTY_SHARD not in head("t_a")


def test_one_failing_stream_does_not_stop_the_others(
    client: TestClient, s3: S3Client, caplog: pytest.LogCaptureFixture
) -> None:
    """A shredded tenant's stream fails and stays dirty; every other stream is still anchored."""
    post(client, bearer("t_a"), [make_event()])
    post(client, bearer("t_b"), [make_event()])
    post(client, bearer("t_c"), [make_event()])
    get_keyring().shred("t_b")

    run = Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()

    assert (run.anchored, run.moved, run.failed) == (2, 0, 1)
    assert DIRTY_SHARD not in head("t_a")
    assert DIRTY_SHARD in head("t_b")
    assert DIRTY_SHARD not in head("t_c")
    assert "S#t_b#ws_1" in caplog.text
