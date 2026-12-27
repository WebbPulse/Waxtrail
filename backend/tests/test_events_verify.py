"""`GET /v1/verify` end to end over moto: intact chains, every kind of tampering, checkpoints and pages."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from webbpulse.dynamodb import Repository

from waxtrail.checkpoint_job import Checkpointer, checkpoint_body, checkpoint_key
from waxtrail.db import TABLE
from waxtrail.domains.events.store import StreamHead, head_item, read_head
from waxtrail.domains.events.verify import (
    CHECKPOINT_BEYOND_HEAD,
    CHECKPOINT_MISMATCH,
    MISMATCHED_INDEX,
    MISSING_EVENT,
    UNOPENED_CHECKPOINT,
    UNOPENED_EVENT,
    ChainVerifier,
    S3Checkpoints,
)
from waxtrail.domains.events.verify_router import TENANT_SHREDDED_VERIFY, chain_verifier
from waxtrail.offboarding import shred_tenant
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings
from waxtrail.wiring import build_app

from .tenants import TENANT_A, TENANT_B
from .test_checkpoint_job import BUCKET, s3
from .test_events_ingest import bearer, make_event, post, stream_items

if TYPE_CHECKING:
    from collections.abc import Iterator

    import httpx2
    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_s3 import S3Client

__all__ = ["s3"]

READ = ("events:read",)


def events() -> Repository:
    """Build a repository over the event table.

    Returns:
        The repository.
    """
    return Repository(TABLE, prefix=get_settings().dynamodb_table_prefix)


@pytest.fixture
def app_client(aws_credentials: None, table: Table) -> Iterator[TestClient]:
    """Serve the whole surface, with the tables in place, so a test can override the verifier.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.
        table: The event table, created with every other table.

    Yields:
        A test client whose app's dependency overrides the test may set.
    """
    _ = (aws_credentials, table)
    with TestClient(build_app()) as test_client:
        yield test_client


def use_verifier(client: TestClient, verifier: ChainVerifier) -> None:
    """Serve `/v1/verify` with a given verifier.

    Args:
        client: The test client from `app_client`.
        verifier: The verifier to use.
    """
    app: Any = client.app
    app.dependency_overrides[chain_verifier] = lambda: verifier


def seed(client: TestClient, count: int, tenant_id: str = TENANT_A) -> None:
    """Store `count` events in tenant `tenant_id`'s `ws_1` stream, in order.

    Args:
        client: The test client.
        count: How many events.
        tenant_id: The tenant.
    """
    headers = bearer(tenant_id)
    for index in range(count):
        response = post(client, headers, [make_event(action=f"issue.step_{index}")])
        assert response.status_code == 200, response.text


def get_verify(client: TestClient, tenant_id: str = TENANT_A, **params: int | str) -> httpx2.Response:
    """Call `GET /v1/verify` for organization `ws_1` with a read key.

    Args:
        client: The test client.
        tenant_id: The tenant whose key is presented.
        **params: Further query parameters.

    Returns:
        The response.
    """
    return client.get("/v1/verify", headers=bearer(tenant_id, READ), params={"organization_id": "ws_1", **params})


def item_at(table: Table, seq: int, tenant_id: str = TENANT_A) -> dict[str, Any]:
    """Read the stored event item at one sequence.

    Args:
        table: The event table.
        seq: The sequence.
        tenant_id: The tenant.

    Returns:
        The item.
    """
    return next(item for item in stream_items(table, tenant_id) if int(item["seq"]) == seq)


def test_an_intact_chain_verifies_to_its_head(app_client: TestClient) -> None:
    """Every stored event links, and the range ends at the head."""
    seed(app_client, 3)

    body = get_verify(app_client).json()

    head = read_head(events(), TENANT_A, "ws_1")
    assert body["ok"] is True
    assert (body["from_seq"], body["to_seq"], body["checked"]) == (1, 3, 3)
    assert body["head"] == {"seq": 3, "hash": head.hash}
    assert "broken_link" not in body
    assert "next_from_seq" not in body
    assert "checkpoint" not in body


def test_verifying_needs_the_read_scope(app_client: TestClient) -> None:
    """A write-only key is refused, and so is no key at all."""
    seed(app_client, 1)

    write_only = app_client.get("/v1/verify", headers=bearer(TENANT_A), params={"organization_id": "ws_1"})
    anonymous = app_client.get("/v1/verify", params={"organization_id": "ws_1"})

    assert write_only.status_code == 403
    assert anonymous.status_code == 401


def test_a_key_verifies_only_its_own_tenants_stream(app_client: TestClient) -> None:
    """Another tenant asking for the same organization id sees its own empty stream."""
    seed(app_client, 2)

    body = get_verify(app_client, tenant_id=TENANT_B).json()

    assert body["ok"] is True
    assert (body["head"]["seq"], body["checked"]) == (0, 0)


def test_a_range_below_its_start_is_refused(app_client: TestClient) -> None:
    """`to_seq` below `from_seq` is a 422, before anything is read."""
    assert get_verify(app_client, from_seq=3, to_seq=2).status_code == 422


def test_an_edited_hash_breaks_at_that_event(app_client: TestClient, table: Table) -> None:
    """Rewriting a stored hash breaks the chain there, naming both hashes."""
    seed(app_client, 3)
    tampered = item_at(table, 2)
    table.put_item(Item={**tampered, "hash": "f" * 64})

    body = get_verify(app_client).json()

    assert body["ok"] is False
    broken = body["broken_link"]
    assert (broken["seq"], broken["event_id"], broken["actual_hash"]) == (2, tampered["id"], "f" * 64)
    assert broken["expected_hash"] == tampered["hash"]


def test_an_edited_hashed_field_breaks_at_that_event(app_client: TestClient, table: Table) -> None:
    """Changing a field the hash covers breaks the chain at that event."""
    seed(app_client, 3)
    table.put_item(Item={**item_at(table, 2), "action": "issue.forged"})

    assert get_verify(app_client).json()["broken_link"]["seq"] == 2


def test_an_edited_index_attribute_breaks_at_that_event(app_client: TestClient, table: Table) -> None:
    """An index attribute that disagrees with the hashed record is a break, though the hash still links."""
    seed(app_client, 3)
    table.put_item(Item={**item_at(table, 2), "actor_id": "usr_forged"})

    broken = get_verify(app_client).json()["broken_link"]

    assert (broken["seq"], broken["reason"]) == (2, MISMATCHED_INDEX)


def test_swapped_sealed_fields_do_not_open(app_client: TestClient, table: Table) -> None:
    """Sealed fields are bound to their position, so another event's cannot be put in place."""
    seed(app_client, 3)
    table.put_item(Item={**item_at(table, 2), "sealed": item_at(table, 3)["sealed"]})

    broken = get_verify(app_client).json()["broken_link"]

    assert (broken["seq"], broken["reason"]) == (2, UNOPENED_EVENT)


def test_reordered_events_break_at_the_first_moved(app_client: TestClient, table: Table) -> None:
    """Swapping two events' positions breaks the chain at the lower one."""
    seed(app_client, 4)
    second, third = item_at(table, 2), item_at(table, 3)
    table.put_item(Item={**third, "SK": second["SK"]})
    table.put_item(Item={**second, "SK": third["SK"]})

    assert get_verify(app_client).json()["broken_link"]["seq"] == 2


def test_a_deleted_event_breaks_at_the_next(app_client: TestClient, table: Table) -> None:
    """Deleting an event in the middle breaks the chain at the event after it."""
    seed(app_client, 4)
    gone = item_at(table, 2)
    table.delete_item(Key={"PK": gone["PK"], "SK": gone["SK"]})

    assert get_verify(app_client).json()["broken_link"]["seq"] == 3


def test_a_deleted_newest_event_breaks_against_the_head(app_client: TestClient, table: Table) -> None:
    """Dropping the newest event leaves a chain that links but stops short of the head."""
    seed(app_client, 3)
    newest = item_at(table, 3)
    table.delete_item(Key={"PK": newest["PK"], "SK": newest["SK"]})

    body = get_verify(app_client).json()

    assert body["ok"] is False
    assert body["broken_link"]["expected_hash"] == newest["hash"]


def test_a_deleted_last_event_of_a_partial_range_breaks(app_client: TestClient, table: Table) -> None:
    """A range that stops short of the head must still end at the event stored at `to_seq`."""
    seed(app_client, 4)
    gone = item_at(table, 3)
    table.delete_item(Key={"PK": gone["PK"], "SK": gone["SK"]})

    body = get_verify(app_client, to_seq=3).json()

    assert body["ok"] is False


def test_a_range_links_to_the_event_before_it(app_client: TestClient, table: Table) -> None:
    """A range from the middle starts from its predecessor's stored hash, and fails without it."""
    seed(app_client, 4)

    assert get_verify(app_client, from_seq=3).json()["ok"] is True

    before = item_at(table, 2)
    table.delete_item(Key={"PK": before["PK"], "SK": before["SK"]})
    broken = get_verify(app_client, from_seq=3).json()["broken_link"]

    assert (broken["seq"], broken["reason"]) == (2, MISSING_EVENT)


def test_a_long_range_is_verified_a_page_at_a_time(app_client: TestClient, table: Table) -> None:
    """Pages hand on `next_from_seq`, cover every event once and stop at a break in a later page."""
    seed(app_client, 5)
    use_verifier(app_client, ChainVerifier(events(), get_keyring(), None, page_size=2))

    seen: list[tuple[int, int]] = []
    from_seq = 1
    while True:
        body = get_verify(app_client, from_seq=from_seq).json()
        assert body["ok"] is True
        seen.append((body["from_seq"], body["to_seq"]))
        if "next_from_seq" not in body:
            break
        from_seq = int(body["next_from_seq"])

    assert seen == [(1, 2), (3, 4), (5, 5)]

    table.put_item(Item={**item_at(table, 4), "hash": "e" * 64})
    first = get_verify(app_client).json()
    second = get_verify(app_client, from_seq=3).json()

    assert (first["ok"], first["next_from_seq"]) == (True, 3)
    assert (second["broken_link"]["seq"], "next_from_seq" in second) == (4, False)


def test_a_shredded_tenant_cannot_be_verified(app_client: TestClient) -> None:
    """Nothing of a shredded tenant opens, so verification refuses rather than reporting a break."""
    seed(app_client, 2)
    headers = bearer(TENANT_A, READ)
    shred_tenant(get_keyring(), events(), TENANT_A)

    response = app_client.get("/v1/verify", headers=headers, params={"organization_id": "ws_1"})

    assert response.status_code == 403
    assert response.json()["message"] == TENANT_SHREDDED_VERIFY


def anchor(s3: S3Client) -> None:
    """Anchor every moved stream head now.

    Args:
        s3: The S3 client over the checkpoint bucket.
    """
    Checkpointer(events(), get_keyring(), s3, bucket=BUCKET).run()


def checkpointed(client: TestClient, s3: S3Client) -> None:
    """Serve `/v1/verify` with a verifier that reads the test checkpoint bucket.

    Args:
        client: The test client.
        s3: The S3 client over the checkpoint bucket.
    """
    use_verifier(client, ChainVerifier(events(), get_keyring(), S3Checkpoints(s3, BUCKET, get_keyring())))


def put_checkpoint(s3: S3Client, head: StreamHead, tenant_id: str = TENANT_A) -> None:
    """Store a correctly sealed checkpoint for any head, as a rewritten history would.

    Args:
        s3: The S3 client.
        head: The head it anchors.
        tenant_id: The tenant.
    """
    key = checkpoint_key(tenant_id, "ws_1", head)
    body = checkpoint_body(tenant_id, "ws_1", head, datetime.now(UTC))
    sealed = get_keyring().seal_object(tenant_id, body, object_key=key)
    s3.put_object(Bucket=BUCKET, Key=key, Body=sealed.body, Metadata=sealed.metadata())


def test_the_chain_matches_its_nearest_checkpoint(app_client: TestClient, s3: S3Client) -> None:
    """The newest checkpoint inside the range is compared and matches."""
    seed(app_client, 2)
    anchor(s3)
    seed(app_client, 2)
    anchor(s3)
    checkpointed(app_client, s3)

    full = get_verify(app_client).json()
    partial = get_verify(app_client, to_seq=3).json()

    assert full["ok"] is True
    assert (full["checkpoint"]["seq"], full["checkpoint"]["matches"]) == (4, True)
    assert full["checkpoint"]["hash"] == read_head(events(), TENANT_A, "ws_1").hash
    assert (partial["ok"], partial["checkpoint"]["seq"]) == (True, 2)


def test_a_chain_that_disagrees_with_a_checkpoint_breaks_there(app_client: TestClient, s3: S3Client) -> None:
    """A stream rewritten after it was anchored no longer holds the anchored hash."""
    seed(app_client, 3)
    checkpointed(app_client, s3)
    put_checkpoint(s3, StreamHead(seq=2, hash="a" * 64))

    body = get_verify(app_client).json()

    assert body["ok"] is False
    assert body["checkpoint"]["matches"] is False
    broken = body["broken_link"]
    assert (broken["seq"], broken["reason"], broken["expected_hash"]) == (2, CHECKPOINT_MISMATCH, "a" * 64)


def test_a_checkpoint_beyond_the_head_exposes_a_truncated_stream(
    app_client: TestClient, table: Table, s3: S3Client
) -> None:
    """Dropping the newest event and moving the head back links cleanly, but the checkpoint remembers."""
    seed(app_client, 3)
    anchor(s3)
    checkpointed(app_client, s3)
    newest = item_at(table, 3)
    table.delete_item(Key={"PK": newest["PK"], "SK": newest["SK"]})
    table.put_item(
        Item=head_item(TENANT_A, "ws_1", StreamHead(seq=2, hash=str(item_at(table, 2)["hash"])), "2026-01-01T00:00:00Z")
    )

    broken = get_verify(app_client).json()["broken_link"]

    assert (broken["seq"], broken["reason"]) == (3, CHECKPOINT_BEYOND_HEAD)


def test_a_checkpoint_that_does_not_open_is_a_break(app_client: TestClient, s3: S3Client) -> None:
    """A forged object under a checkpoint name does not open under the tenant's KEK."""
    seed(app_client, 2)
    checkpointed(app_client, s3)
    head = read_head(events(), TENANT_A, "ws_1")
    s3.put_object(Bucket=BUCKET, Key=checkpoint_key(TENANT_A, "ws_1", head), Body=b"not sealed")

    broken = get_verify(app_client).json()["broken_link"]

    assert (broken["seq"], broken["reason"]) == (2, UNOPENED_CHECKPOINT)


def test_a_checkpoint_moved_to_another_stream_does_not_open(app_client: TestClient, s3: S3Client) -> None:
    """A checkpoint is bound to its object key, so copying another stream's in place fails."""
    seed(app_client, 2, tenant_id=TENANT_A)
    seed(app_client, 2, tenant_id=TENANT_B)
    anchor(s3)
    checkpointed(app_client, s3)
    source = checkpoint_key(TENANT_B, "ws_1", read_head(events(), TENANT_B, "ws_1"))
    target = checkpoint_key(TENANT_A, "ws_1", read_head(events(), TENANT_A, "ws_1"))
    s3.delete_object(Bucket=BUCKET, Key=target)
    s3.put_object(Bucket=BUCKET, Key=target, Body=s3.get_object(Bucket=BUCKET, Key=source)["Body"].read())

    broken = get_verify(app_client).json()["broken_link"]

    assert (broken["seq"], broken["reason"]) == (2, UNOPENED_CHECKPOINT)
