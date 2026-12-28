"""Bulk exports: start, run, download, and every refusal."""

from __future__ import annotations

import csv
import io
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from botocore.exceptions import ClientError
from webbpulse.ratelimit import FAILED_CLOSED_RETRY_SECONDS

from waxtrail import export_job
from waxtrail.domains.events.query import EventQuery, UnreadableEventError
from waxtrail.domains.events.query_router import TENANT_SHREDDED_QUERY
from waxtrail.domains.exports.formats import CSV_COLUMNS
from waxtrail.domains.exports.router import (
    export_dispatcher,
    s3_client,
)
from waxtrail.domains.exports.store import ExportStore
from waxtrail.export_job import Exporter
from waxtrail.offboarding import shred_tenant
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings, reset_settings_cache

from .tenants import TENANT_A, TENANT_B
from .test_events_ingest import bearer, make_event, post
from .test_events_verify import app_client, events

if TYPE_CHECKING:
    from collections.abc import Iterator

    import httpx2
    from fastapi.testclient import TestClient

__all__ = ["app_client"]

EXPORT_BUCKET = "waxtrail-test-exports"
READ = ("events:read",)
UNKNOWN_EXPORT = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


class FixedClock:
    """A Lambda context with a set time left."""

    def __init__(self, milliseconds: int = 900_000) -> None:
        """Set the time left.

        Args:
            milliseconds: The milliseconds left.
        """
        self._milliseconds = milliseconds

    def get_remaining_time_in_millis(self) -> int:
        """Return the set time.

        Returns:
            The milliseconds left.
        """
        return self._milliseconds


def create_export_bucket() -> None:
    """Create the exports bucket in mocked AWS."""
    region = get_settings().aws_region
    boto3.client("s3", region_name=region).create_bucket(
        Bucket=EXPORT_BUCKET,
        CreateBucketConfiguration={"LocationConstraint": region},  # pyright: ignore[reportArgumentType]
    )


@pytest.fixture
def client(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Serve the app with an exports bucket and a worker that runs only when a test runs it.

    Args:
        app_client: The app over mocked tables.
        monkeypatch: Sets the exports configuration.

    Yields:
        The test client.
    """
    monkeypatch.setenv("EXPORT_BUCKET", EXPORT_BUCKET)
    monkeypatch.setenv("EXPORT_FUNCTION_NAME", "waxtrail-test-export")
    reset_settings_cache()
    create_export_bucket()
    app: Any = app_client.app
    app.dependency_overrides[export_dispatcher] = lambda: lambda _tenant_id, _export_id: None
    yield app_client
    app.dependency_overrides.clear()


def store() -> ExportStore:
    """Build the store over the mocked bucket.

    Returns:
        The store.
    """
    return ExportStore(s3_client(), EXPORT_BUCKET)


def start(client: TestClient, tenant_id: str = TENANT_A, **body: object) -> httpx2.Response:
    """Start an export of organization `ws_1`.

    Args:
        client: The test client.
        tenant_id: The tenant whose key is presented.
        **body: Further request fields.

    Returns:
        The response.
    """
    return client.post(
        "/v1/exports",
        headers=bearer(tenant_id, READ),
        json={"organization_id": "ws_1", "format": "jsonl", **body},
    )


def read(client: TestClient, export_id: str, tenant_id: str = TENANT_A) -> httpx2.Response:
    """Read an export.

    Args:
        client: The test client.
        export_id: The export.
        tenant_id: The tenant whose key is presented.

    Returns:
        The response.
    """
    return client.get(f"/v1/exports/{export_id}", headers=bearer(tenant_id, READ))


def run(export_id: str, tenant_id: str = TENANT_A) -> dict[str, object]:
    """Run the worker as Lambda would.

    Args:
        export_id: The export.
        tenant_id: The tenant.

    Returns:
        The handler's outcome.
    """
    return export_job.handler({"tenant_id": tenant_id, "export_id": export_id}, FixedClock())


def content(export_id: str, name: str, tenant_id: str = TENANT_A) -> bytes:
    """Read a produced file.

    Args:
        export_id: The export.
        name: The file's name.
        tenant_id: The tenant.

    Returns:
        The file.
    """
    key = f"exports/{tenant_id}/{export_id}/{name}"
    return s3_client().get_object(Bucket=EXPORT_BUCKET, Key=key)["Body"].read()


def seed(client: TestClient, count: int = 3, tenant_id: str = TENANT_A) -> None:
    """Record events that differ by action.

    Args:
        client: The test client.
        count: How many.
        tenant_id: The tenant.
    """
    batch = [make_event(action=f"issue.step_{index}", reason='said "no",\nthen =1+1') for index in range(count)]
    response = post(client, bearer(tenant_id), batch)
    assert response.status_code == 200, response.text


def test_a_jsonl_export_holds_exactly_what_the_listing_returns(client: TestClient) -> None:
    """Every record of the listing lands in the file, in order and unchanged."""
    seed(client)
    started = start(client)
    assert started.status_code == 202, started.text
    export_id = started.json()["export_id"]
    pending = read(client, export_id).json()
    assert (pending["status"], "download_url" in pending) == ("pending", False)

    outcome = run(export_id)

    listed = client.get("/v1/events", headers=bearer(TENANT_A, READ), params={"organization_id": "ws_1"}).json()
    lines = content(export_id, "events.jsonl").splitlines()
    assert [json.loads(line) for line in lines] == listed["events"]
    assert (outcome["status"], outcome["events"]) == ("complete", 3)


def test_a_csv_export_keeps_every_field_exactly(client: TestClient) -> None:
    """Quotes, line breaks and nested values survive a round trip through a CSV reader."""
    seed(client)
    export_id = start(client, format="csv").json()["export_id"]
    run(export_id)

    listed = client.get("/v1/events", headers=bearer(TENANT_A, READ), params={"organization_id": "ws_1"}).json()[
        "events"
    ]
    text = content(export_id, "events.csv").decode()
    rows = list(csv.DictReader(io.StringIO(text, newline="")))
    assert tuple(rows[0]) == CSV_COLUMNS
    assert [row["reason"] for row in rows] == [event["reason"] for event in listed]
    assert [json.loads(row["actor"]) for row in rows] == [event["actor"] for event in listed]
    assert [row["hash"] for row in rows] == [event["hash"] for event in listed]


def test_filters_narrow_the_export(client: TestClient) -> None:
    """An export takes the listing's filters."""
    seed(client)
    export_id = start(client, action="issue.step_1").json()["export_id"]
    run(export_id)

    lines = content(export_id, "events.jsonl").splitlines()
    assert [json.loads(line)["action"] for line in lines] == ["issue.step_1"]


def test_an_export_spans_every_page(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker follows cursors to the end without skipping or repeating."""
    monkeypatch.setattr(export_job, "MAX_LIMIT", 2)
    seed(client, 5)
    export_id = start(client).json()["export_id"]

    assert run(export_id)["events"] == 5
    actions = [json.loads(line)["action"] for line in content(export_id, "events.jsonl").splitlines()]
    assert sorted(actions) == [f"issue.step_{index}" for index in range(5)]


def test_a_complete_export_answers_a_short_lived_url_to_its_own_file(client: TestClient) -> None:
    """The URL is a Signature Version 4 link to the caller's file that expires."""
    seed(client, 1)
    export_id = start(client).json()["export_id"]
    run(export_id)

    body = read(client, export_id).json()

    url = urlsplit(body["download_url"])
    query = parse_qs(url.query)
    assert url.path == f"/exports/{TENANT_A}/{export_id}/events.jsonl"
    assert query["X-Amz-Expires"] == ["900"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert (body["status"], body["events"]) == ("complete", 1)


def test_another_tenants_export_is_not_found(client: TestClient) -> None:
    """An export id from another tenant reads like one that never existed."""
    seed(client, 1)
    export_id = start(client).json()["export_id"]
    run(export_id)

    foreign = read(client, export_id, TENANT_B)

    assert foreign.status_code == 404
    assert foreign.json()["message"] == read(client, UNKNOWN_EXPORT, TENANT_B).json()["message"]


def test_a_shredded_tenant_cannot_start_run_or_download(client: TestClient) -> None:
    """Shredding cuts off new exports, queued ones and files already made."""
    seed(client, 1)
    finished = start(client).json()["export_id"]
    queued = start(client).json()["export_id"]
    run(finished)
    shred_tenant(get_keyring(), events(), TENANT_A)

    assert run(queued)["status"] == "failed"
    for response in (start(client), read(client, finished)):
        assert response.status_code == 403
        assert response.json()["message"] == TENANT_SHREDDED_QUERY


def test_an_export_that_does_not_fit_fails_with_its_reason(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Running out of file or time tells the caller to narrow the export."""
    seed(client, 3)
    query = EventQuery(events(), get_keyring())
    by_size = start(client).json()["export_id"]
    by_time = start(client).json()["export_id"]

    Exporter(query, store(), max_file_bytes=10).run(TENANT_A, by_size, FixedClock())
    with monkeypatch.context() as patch:
        patch.setattr(export_job, "MAX_LIMIT", 1)
        Exporter(query, store()).run(TENANT_A, by_time, FixedClock(1_000))

    for export_id in (by_size, by_time):
        body = read(client, export_id).json()
        assert (body["status"], body["error"], "download_url" in body) == ("failed", "too_large", False)


@pytest.mark.parametrize(
    ("raised", "recorded", "retried"),
    [(UnreadableEventError("bad", 1), "unreadable_event", False), (RuntimeError("boom"), "internal", True)],
)
def test_a_failed_run_is_recorded_and_only_unexpected_ones_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, raised: Exception, recorded: str, *, retried: bool
) -> None:
    """The job names its failure; an unexpected one also raises, so Lambda retries and alarms."""

    def fail(*_args: object, **_kwargs: object) -> None:
        """Stand in for a listing that fails.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Raises:
            Exception: Always.
        """
        raise raised

    export_id = start(client).json()["export_id"]
    with monkeypatch.context() as patch:
        patch.setattr(EventQuery, "list_events", fail)
        if retried:
            with pytest.raises(RuntimeError, match="boom"):
                run(export_id)
        else:
            run(export_id)

    assert read(client, export_id).json()["error"] == recorded
    if retried:
        assert run(export_id)["status"] == "complete"


def test_a_repeated_delivery_leaves_a_finished_export_alone(client: TestClient) -> None:
    """Lambda may deliver an event twice; the second run changes nothing."""
    seed(client, 1)
    export_id = start(client).json()["export_id"]
    run(export_id)
    first = store().load(TENANT_A, export_id)
    seed(client, 2)

    run(export_id)

    assert store().load(TENANT_A, export_id) == first


def test_a_worker_that_cannot_start_answers_503(client: TestClient) -> None:
    """A refused invocation is reported at once instead of leaving the export pending."""

    def refuse(_tenant_id: str, _export_id: str) -> None:
        """Stand in for a throttled invocation.

        Args:
            _tenant_id: Ignored.
            _export_id: Ignored.

        Raises:
            ClientError: Always.
        """
        raise ClientError({"Error": {"Code": "TooManyRequestsException", "Message": "slow down"}}, "Invoke")

    app: Any = client.app
    app.dependency_overrides[export_dispatcher] = lambda: refuse

    response = start(client)

    assert response.status_code == 503


def test_exports_need_the_read_scope(client: TestClient) -> None:
    """A write-only key and no key are both refused."""
    body = {"organization_id": "ws_1", "format": "csv"}

    assert client.post("/v1/exports", headers=bearer(TENANT_A), json=body).status_code == 403
    assert client.post("/v1/exports", json=body).status_code == 401
    assert client.get(f"/v1/exports/{UNKNOWN_EXPORT}", headers=bearer(TENANT_A)).status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"format": "xml"},
        {"organization_id": "a#b"},
        {"target_id": "42"},
        {"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
        {"from": "2026-01-02T00:00:00"},
        {"tenant": TENANT_B},
    ],
)
def test_malformed_requests_are_refused(client: TestClient, body: dict[str, str]) -> None:
    """Bad filters, formats and unknown fields, a tenant id included, are a 422."""
    assert start(client, **body).status_code == 422


def test_starting_exports_is_rate_limited_per_tenant(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """One tenant's limit does not slow another."""
    monkeypatch.setenv("EXPORT_RATE_LIMIT", "1")
    reset_settings_cache()

    assert start(client).status_code == 202
    limited = start(client)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0
    assert start(client, TENANT_B).status_code == 202


@pytest.mark.usefixtures("unreachable_rate_limits")
def test_an_export_is_refused_when_the_rate_limit_cannot_be_counted(client: TestClient) -> None:
    """The caller is told to ask again shortly."""
    refused = start(client)

    assert refused.status_code == 429
    assert 0 < int(refused.headers["Retry-After"]) <= FAILED_CLOSED_RETRY_SECONDS


def test_a_caller_without_a_key_is_refused_before_the_configuration_is_read(app_client: TestClient) -> None:
    """Where exports are not configured, a caller with no key still learns only that it needs one."""
    body = {"organization_id": "org", "format": "csv"}

    assert app_client.post("/v1/exports", json=body).status_code == 401


def test_unconfigured_exports_answer_503(app_client: TestClient) -> None:
    """Without a bucket and worker the routes are unavailable."""
    response = start(app_client)

    assert response.status_code == 503
