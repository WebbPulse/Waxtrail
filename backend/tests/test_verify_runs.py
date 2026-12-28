"""`/v1/verify-runs` end to end over moto: recorded passes, breaks, pages, interruptions and listing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from webbpulse.ratelimit import FAILED_CLOSED_RETRY_SECONDS

from waxtrail.db import repository
from waxtrail.domains.events.router import event_store
from waxtrail.domains.events.store import BUSY, StreamHead, head_item
from waxtrail.domains.events.verify import ChainVerifier
from waxtrail.domains.events.verify_runs import COMPLETED_ACTION, STREAM_SHRANK
from waxtrail.domains.workloads.store import WorkloadStore
from waxtrail.offboarding import shred_tenant
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings, reset_settings_cache

from .tenants import TENANT_A, TENANT_B
from .test_events_ingest import bearer, make_event, opened, stream_items
from .test_events_verify import READ, app_client, events, seed, use_verifier

if TYPE_CHECKING:
    from collections.abc import Mapping

    import httpx2
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

    from waxtrail.domains.events.verify import Verification

__all__ = ["app_client"]


def advance(client: TestClient, headers: Mapping[str, str], run_id: str | None = None) -> httpx2.Response:
    """Start a run on `ws_1`, or continue one.

    Args:
        client: The test client.
        headers: The caller's credentials.
        run_id: The run to continue, or None to start one.

    Returns:
        The response.
    """
    body = {"organization_id": "ws_1"} | ({} if run_id is None else {"run_id": run_id})
    return client.post("/v1/verify-runs", headers=dict(headers), json=body)


def listed(client: TestClient, headers: Mapping[str, str], **params: int | str) -> dict[str, Any]:
    """List the runs of `ws_1`.

    Args:
        client: The test client.
        headers: The caller's credentials.
        **params: Further query parameters.

    Returns:
        The page.
    """
    response = client.get("/v1/verify-runs", headers=dict(headers), params={"organization_id": "ws_1", **params})
    assert response.status_code == 200, response.text
    return response.json()


def recorded(table: Table) -> list[dict[str, Any]]:
    """Read the ended runs recorded in tenant A's own stream.

    Args:
        table: The event table.

    Returns:
        The opened events, oldest first.
    """
    own = [opened(item) for item in stream_items(table, TENANT_A, "waxtrail")]
    return [event for event in own if event["action"] == COMPLETED_ACTION]


def small_pages(client: TestClient, size: int) -> None:
    """Verify `size` events per request.

    Args:
        client: The test client.
        size: The page size.
    """
    use_verifier(client, ChainVerifier(events(), get_keyring(), None, page_size=size))


def test_a_run_that_passes_is_stored_listed_and_recorded_once(app_client: TestClient, table: Table) -> None:
    """The run says who asked and what was proved, and leaves one event in the tenant's own stream."""
    seed(app_client, 3)
    caller = bearer(TENANT_A, READ)

    run = advance(app_client, caller).json()

    assert (run["status"], run["to_seq"], run["checked"], run["head_seq"]) == ("passed", 3, 3, 3)
    assert run["key_id"]
    assert listed(app_client, caller) == {"runs": [run]}
    assert advance(app_client, caller, run["run_id"]).json() == run
    (event,) = recorded(table)
    assert event["target"] == {"type": "event_stream", "id": "ws_1"}
    key = {"id": run["key_id"], "kind": "api_key"}
    assert {**event["actor"], "amr": []} == {**key, "amr": [], "credential": key}
    assert event["payload"]["result"] == "passed"
    assert event["payload"]["run_id"] == run["run_id"]


def test_a_run_of_a_workload_identity_says_so(app_client: TestClient, table: Table) -> None:
    """The recorded event names the identity as one, not as an API key."""
    seed(app_client, 1)
    body = {"name": "ci", "scopes": ["events:read"], "aws": {"role_arn": "arn:aws:iam::123456789012:role/ci"}}
    manager = bearer(TENANT_A, ("org:manage", "events:read"))
    created = app_client.post("/v1/workload-identities", headers=manager, json=body)
    assert created.status_code == 201, created.text
    store = WorkloadStore(repository(get_settings()))
    identity = store.find(created.json()["identity_id"])
    assert identity is not None
    token = store.issue(identity, datetime.now(UTC)).plaintext

    run = advance(app_client, {"Authorization": f"Bearer {token}"}).json()

    assert run["key_id"] == identity.identity_id
    (event,) = recorded(table)
    caller = {"id": identity.identity_id, "kind": "workload_identity"}
    assert {**event["actor"], "amr": []} == {**caller, "amr": [], "credential": caller}


def test_a_runs_row_expires_and_names_its_key_by_id_alone(app_client: TestClient, table: Table) -> None:
    """The row goes 400 days after the run started, however long it took, and holds no name a shred would miss."""
    seed(app_client, 2)
    small_pages(app_client, 1)
    caller = bearer(TENANT_A, READ)
    run = advance(app_client, caller).json()
    row = {"PK": f"V#{TENANT_A}#ws_1", "SK": run["run_id"]}
    expiry = int((datetime.fromisoformat(run["started_at"]) + timedelta(days=400)).timestamp())

    first = table.get_item(Key=row).get("Item", {})
    assert advance(app_client, caller, run["run_id"]).json()["status"] == "passed"
    last = table.get_item(Key=row).get("Item", {})

    assert [first.get("expires_at"), last.get("expires_at")] == [expiry, expiry]
    assert "key_name" not in {*first, *last, *run}


def test_reading_verify_records_nothing(app_client: TestClient, table: Table) -> None:
    """`GET /v1/verify` stays read-only, so a client may poll it."""
    seed(app_client, 1)
    caller = bearer(TENANT_A, READ)

    assert app_client.get("/v1/verify", headers=caller, params={"organization_id": "ws_1"}).status_code == 200

    assert listed(app_client, caller) == {"runs": []}
    assert recorded(table) == []


def test_a_broken_chain_is_recorded_as_failed(app_client: TestClient, table: Table) -> None:
    """The run keeps where the chain broke, and so does the audit event."""
    seed(app_client, 3)
    item = next(item for item in stream_items(table, TENANT_A) if int(item["seq"]) == 2)
    table.put_item(Item={**item, "action": "issue.forged"})

    run = advance(app_client, bearer(TENANT_A, READ)).json()

    assert run["status"] == "failed"
    assert run["broken_link"]["seq"] == 2
    assert run["to_seq"] == 1
    (event,) = recorded(table)
    assert (event["payload"]["result"], event["payload"]["broken_seq"]) == ("failed", 2)


def test_a_long_chain_is_one_run_over_several_calls(app_client: TestClient, table: Table) -> None:
    """The run stays unfinished, and unrecorded, until its last page."""
    seed(app_client, 5)
    small_pages(app_client, 2)
    caller = bearer(TENANT_A, READ)

    first = advance(app_client, caller).json()
    assert (first["status"], first["to_seq"]) == ("unfinished", 2)
    assert listed(app_client, caller)["runs"] == [first]
    assert recorded(table) == []
    second = advance(app_client, caller, first["run_id"]).json()
    last = advance(app_client, caller, first["run_id"]).json()

    assert (second["status"], second["to_seq"]) == ("unfinished", 4)
    assert (last["status"], last["to_seq"], last["checked"]) == ("passed", 5, 5)
    assert last["started_at"] == first["started_at"]
    assert len(recorded(table)) == 1


def test_a_stream_cut_short_during_a_run_fails_it(app_client: TestClient, table: Table) -> None:
    """A head behind what the run already proved is a break, not the end of the chain."""
    seed(app_client, 4)
    small_pages(app_client, 3)
    caller = bearer(TENANT_A, READ)
    run = advance(app_client, caller).json()
    kept = next(item for item in stream_items(table, TENANT_A) if int(item["seq"]) == 1)
    head = StreamHead(seq=1, hash=str(kept["hash"]))
    table.put_item(Item=head_item(TENANT_A, "ws_1", head, str(kept["received_at"])))

    ended = advance(app_client, caller, run["run_id"]).json()

    assert (ended["status"], ended["broken_link"]) == ("failed", {"seq": 2, "reason": STREAM_SHRANK})


def test_a_run_that_dies_stays_unfinished(
    app_client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is written first, so a crash leaves evidence of an incomplete run and never a pass."""
    seed(app_client, 1)

    def crash(*_args: object, **_kwargs: object) -> Verification:
        """Fail partway.

        Raises:
            RuntimeError: Always.
        """
        message = "the function died"
        raise RuntimeError(message)

    crashing = ChainVerifier(events(), get_keyring(), None)
    monkeypatch.setattr(crashing, "verify", crash)
    use_verifier(app_client, crashing)
    caller = bearer(TENANT_A, READ)

    with pytest.raises(RuntimeError, match="the function died"):
        advance(app_client, caller)

    (run,) = listed(app_client, caller)["runs"]
    assert (run["status"], run["to_seq"]) == ("unfinished", 0)
    assert recorded(table) == []
    use_verifier(app_client, ChainVerifier(events(), get_keyring(), None))
    assert advance(app_client, caller, run["run_id"]).json()["status"] == "passed"


def test_a_result_that_cannot_be_recorded_is_not_a_pass_yet(
    app_client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy audit stream answers 503 and leaves the run to be continued."""
    seed(app_client, 1)
    caller = bearer(TENANT_A, READ)
    app: Any = app_client.app
    busy = event_store()
    monkeypatch.setattr(busy, "append_batch", lambda *_args, **_kwargs: {0: BUSY})
    app.dependency_overrides[event_store] = lambda: busy

    refused = advance(app_client, caller)

    assert (refused.status_code, refused.headers["Retry-After"]) == (503, "1")
    (run,) = listed(app_client, caller)["runs"]
    assert run["status"] == "unfinished"
    del app.dependency_overrides[event_store]
    assert advance(app_client, caller, run["run_id"]).json()["status"] == "passed"
    assert len(recorded(table)) == 1


def test_a_retry_records_the_result_already_reached(
    app_client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events added after the last page change neither the stored result nor the recorded one."""
    seed(app_client, 1)
    caller = bearer(TENANT_A, READ)
    app: Any = app_client.app
    busy = event_store()
    monkeypatch.setattr(busy, "append_batch", lambda *_args, **_kwargs: {0: BUSY})
    app.dependency_overrides[event_store] = lambda: busy
    assert advance(app_client, caller).status_code == 503
    del app.dependency_overrides[event_store]
    (run,) = listed(app_client, caller)["runs"]
    item = next(iter(stream_items(table, TENANT_A)))
    table.put_item(Item={**item, "action": "issue.forged"})

    ended = advance(app_client, caller, run["run_id"]).json()

    assert (ended["status"], ended["to_seq"]) == ("passed", 1)
    (event,) = recorded(table)
    assert (event["payload"]["result"], event["payload"]["to_seq"]) == ("passed", 1)


def test_a_caller_cannot_forge_or_pre_claim_a_recorded_result(app_client: TestClient, table: Table) -> None:
    """Ingest refuses Waxtrail's own stream and actions, so the real event of a run is always stored."""
    seed(app_client, 2)
    small_pages(app_client, 1)
    caller = bearer(TENANT_A, READ)
    run_id = advance(app_client, caller).json()["run_id"]
    key = f"chain_verification.completed:{run_id}"
    forged = [
        make_event(idempotency_key=key, organization_id="waxtrail", action=COMPLETED_ACTION),
        make_event(idempotency_key=key, organization_id="waxtrail", action="issue.created"),
        make_event(idempotency_key=key, organization_id="ws_1", action=COMPLETED_ACTION),
    ]

    response = app_client.post("/v1/events", headers=bearer(TENANT_A), json={"events": forged})

    assert response.status_code == 422
    assert [[(error["loc"], error["code"]) for error in result["errors"]] for result in response.json()["results"]] == [
        [(["organization_id"], "reserved"), (["action"], "reserved")],
        [(["organization_id"], "reserved")],
        [(["action"], "reserved")],
    ]
    assert recorded(table) == []
    assert advance(app_client, caller, run_id).json()["status"] == "passed"
    (event,) = recorded(table)
    assert event["payload"]["run_id"] == run_id


def test_a_run_cannot_be_moved_or_continued_elsewhere(app_client: TestClient) -> None:
    """The caller cannot pick where a run resumes, nor continue it under another organization."""
    seed(app_client, 2)
    small_pages(app_client, 1)
    caller = bearer(TENANT_A, READ)
    run_id = advance(app_client, caller).json()["run_id"]

    skipping = {"organization_id": "ws_1", "run_id": run_id, "from_seq": 2}
    elsewhere = {"organization_id": "ws_2", "run_id": run_id}

    assert app_client.post("/v1/verify-runs", headers=caller, json=skipping).status_code == 422
    assert app_client.post("/v1/verify-runs", headers=caller, json=elsewhere).status_code == 404


def test_two_requests_cannot_both_continue_a_run(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one that finds the run already moved answers 409."""
    seed(app_client, 3)
    small_pages(app_client, 1)
    caller = bearer(TENANT_A, READ)
    run_id = advance(app_client, caller).json()["run_id"]
    verify = ChainVerifier.verify

    def overtaken(self: ChainVerifier, *args: str, **kwargs: int) -> Verification:
        """Let another request continue the run while this one verifies.

        Args:
            self: The verifier.
            *args: The tenant and organization.
            **kwargs: The range.

        Returns:
            The page.
        """
        monkeypatch.setattr(ChainVerifier, "verify", verify)
        assert advance(app_client, caller, run_id).status_code == 200
        return verify(self, *args, **kwargs)

    monkeypatch.setattr(ChainVerifier, "verify", overtaken)

    assert advance(app_client, caller, run_id).status_code == 409


def test_only_the_key_that_started_a_run_continues_it(app_client: TestClient) -> None:
    """Another key of the tenant, and another tenant, find no such run."""
    seed(app_client, 2)
    seed(app_client, 1, TENANT_B)
    small_pages(app_client, 1)
    run_id = advance(app_client, bearer(TENANT_A, READ)).json()["run_id"]

    for other in (bearer(TENANT_A, READ), bearer(TENANT_B, READ)):
        assert advance(app_client, other, run_id).status_code == 404
    assert listed(app_client, bearer(TENANT_B, READ)) == {"runs": []}


def test_runs_are_listed_newest_first_a_page_at_a_time(app_client: TestClient) -> None:
    """The cursor continues where the page ended, and the last page has none."""
    seed(app_client, 1)
    caller = bearer(TENANT_A, READ)
    made = [advance(app_client, caller).json()["run_id"] for _ in range(3)]

    first = listed(app_client, caller, limit=2)
    second = listed(app_client, caller, limit=2, cursor=first["next_cursor"])

    assert [run["run_id"] for run in [*first["runs"], *second["runs"]]] == sorted(made, reverse=True)
    assert "next_cursor" not in second


def test_an_organization_without_events_has_nothing_to_verify(app_client: TestClient) -> None:
    """No run is stored for a stream that does not exist."""
    caller = bearer(TENANT_A, READ)

    assert advance(app_client, caller).status_code == 404
    assert listed(app_client, caller) == {"runs": []}


def test_a_run_needs_the_read_scope(app_client: TestClient) -> None:
    """A write-only key neither starts nor lists runs."""
    writer = bearer(TENANT_A)

    assert advance(app_client, writer).status_code == 403
    assert app_client.get("/v1/verify-runs", headers=writer, params={"organization_id": "ws_1"}).status_code == 403


def test_starting_runs_is_rate_limited_per_tenant(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit counts started runs, not the calls that continue them, and not another tenant's."""
    monkeypatch.setenv("VERIFY_RUN_RATE_LIMIT", "1")
    reset_settings_cache()
    seed(app_client, 2)
    seed(app_client, 1, TENANT_B)
    small_pages(app_client, 1)
    caller = bearer(TENANT_A, READ)

    run_id = advance(app_client, caller).json()["run_id"]

    assert advance(app_client, caller, run_id).json()["status"] == "passed"
    limited = advance(app_client, caller)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0
    assert advance(app_client, bearer(TENANT_B, READ)).status_code == 200


@pytest.mark.usefixtures("unreachable_rate_limits")
def test_a_run_is_refused_when_the_rate_limit_cannot_be_counted(app_client: TestClient) -> None:
    """The caller is told to ask again shortly."""
    refused = advance(app_client, bearer(TENANT_A, READ))

    assert refused.status_code == 429
    assert 0 < int(refused.headers["Retry-After"]) <= FAILED_CLOSED_RETRY_SECONDS


def test_a_shredded_tenants_runs_are_closed(app_client: TestClient) -> None:
    """Neither the past runs nor a new one can be read after the shred."""
    seed(app_client, 2)
    small_pages(app_client, 1)
    caller = bearer(TENANT_A, READ)
    run_id = advance(app_client, caller).json()["run_id"]

    shred_tenant(get_keyring(), events(), TENANT_A)

    assert advance(app_client, caller).status_code == 403
    assert advance(app_client, caller, run_id).status_code == 403
    assert app_client.get("/v1/verify-runs", headers=caller, params={"organization_id": "ws_1"}).status_code == 403
