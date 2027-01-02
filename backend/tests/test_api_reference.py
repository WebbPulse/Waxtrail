"""The public API reference: only what we chose to publish, and true of the running app."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

import pytest
from pydantic import BaseModel

from scripts.api_reference import INTERNAL, OPERATIONS, SCOPES, TARGET, UndescribedError, document, render
from waxtrail.domains.events.router import MAX_BODY_BYTES
from waxtrail.domains.events.schema import MAX_EVENT_BYTES
from waxtrail.domains.webhooks.delivery import TIMEOUT_SECONDS
from waxtrail.domains.webhooks.router import MAX_DESTINATIONS
from waxtrail.domains.workloads.router import MAX_IDENTITIES
from waxtrail.settings import Settings
from waxtrail.webhook_delivery_job import MAX_ATTEMPTS, RETRY_DELAYS
from waxtrail.wiring import build_app

from .tenants import TENANT_A
from .test_api_keys import bearer
from .test_events_ingest import make_event
from .test_events_verify import app_client
from .test_exports import client as exporting_client

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

__all__ = ["app_client", "exporting_client"]

ULID: Final = "01M9F000000000000000000AAA"
"""A well-formed id that names nothing."""

PATH: Final = {
    "seq": "1",
    "organization_id": "ws_1",
    "export_id": ULID,
    "key_id": "nothing",
    "identity_id": "nothing",
    "destination_id": "nothing",
}
"""A value for every path parameter."""

QUERY: Final = {"organization_id": "ws_1", "date": "2026-12-01"}
"""A value for every required query parameter."""

BODIES: Final[dict[str, dict[str, Any]]] = {
    "/v1/events": {"events": [{}]},
    "/v1/verify-runs": {"organization_id": "ws_1"},
    "/v1/exports": {"organization_id": "ws_1", "format": "csv"},
    "/v1/api-keys": {"scopes": ["org:manage"]},
    "/v1/api-keys/{key_id}/rotate": {},
    "/v1/workload-identities": {"name": "ci", "scopes": ["events:read"], "aws": {"role_arn": "nonsense"}},
    "/v1/webhook-destinations": {"name": "SIEM", "url": "https://127.0.0.1/"},
    "/v1/auth/token": {"identity_id": "nothing", "oidc_jwt": "nothing"},
}
"""A body for every route that takes one."""


class Plan(BaseModel):
    """A model with a field nobody explained."""

    mystery: str


def read_plan() -> Plan:
    """Answer for a route the reference does not know.

    Returns:
        The plan.
    """
    return Plan(mystery="")


def call(client: TestClient, method: str, path: str, headers: dict[str, str]) -> int:
    """Call a route with harmless values.

    Args:
        client: The test client.
        method: The method.
        path: The path as the reference writes it.
        headers: The credential, if any.

    Returns:
        The status.
    """
    return client.request(
        method,
        path.format(**PATH),
        params=QUERY if method == "get" else None,
        json=BODIES.get(path) if method == "post" else None,
        headers=headers,
    ).status_code


def test_the_committed_reference_is_current() -> None:
    """The file the console serves is what the app's code generates."""
    assert TARGET.read_text(encoding="utf-8") == render(), "run `uv run python -m scripts.api_reference`"


def test_internal_routes_and_notes_stay_out() -> None:
    """Our monitoring routes, isolation markers and docstring sections are not published."""
    text = render()
    paths = json.loads(text)["paths"]

    assert not {path for _, path in INTERNAL} & paths.keys()
    assert all(path.startswith("/v1/") for path in paths)
    for private in ("x-webbpulse-isolation", "HealthResponse", "Args:", "Returns:", "Raises:", "Attributes:"):
        assert private not in text


def test_a_new_route_is_not_published_by_accident() -> None:
    """A route nobody described stops the build instead of appearing."""
    app = build_app()
    app.add_api_route("/v1/secret-plans", lambda: None)

    with pytest.raises(UndescribedError, match="secret-plans"):
        document(app)


def test_a_field_without_a_description_stops_the_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model's new field must be explained before it is published.

    Args:
        monkeypatch: The pytest monkeypatch fixture.
    """
    app = build_app()
    app.add_api_route("/v1/plan", read_plan, tags=["events"])
    monkeypatch.setattr(
        "scripts.api_reference.OPERATIONS", {**OPERATIONS, ("get", "/v1/plan"): OPERATIONS["get", "/v1/facets"]}
    )

    with pytest.raises(UndescribedError, match=r"Plan\.mystery"):
        document(app)


@pytest.mark.parametrize(("method", "path"), list(OPERATIONS))
def test_the_app_enforces_the_scopes_the_reference_states(exporting_client: TestClient, method: str, path: str) -> None:
    """A route refuses a call without a key, refuses one without the stated scope and admits one with it.

    Args:
        exporting_client: The test client, over an app set up for exports.
        method: The method.
        path: The path.
    """
    scopes = OPERATIONS[method, path].scopes
    if scopes is None:
        assert call(exporting_client, method, path, {}) in OPERATIONS[method, path].errors
        return

    others = tuple(scope for scope in SCOPES if scope not in scopes)
    assert call(exporting_client, method, path, {}) == 401
    if scopes:
        assert call(exporting_client, method, path, bearer(TENANT_A, others)) == 403
    assert call(exporting_client, method, path, bearer(TENANT_A, scopes or others[:1])) not in {401, 403}


def test_a_stored_event_has_exactly_the_fields_the_reference_lists(client: TestClient, table: Table) -> None:
    """An event read back holds every field the reference requires and none it leaves out.

    Args:
        client: The test client.
        table: The event table.
    """
    _ = table
    schema: dict[str, Any] = json.loads(render())["components"]["schemas"]["StoredEvent"]
    full = make_event(
        idempotency_key="k1",
        target={"type": "document", "id": "d1"},
        payload={"a": 1},
        before={"a": 1},
        after={"a": 2},
        reason="Because.",
    )
    created = client.post("/v1/events", headers=bearer(TENANT_A), json={"events": [make_event(), full]})
    assert created.status_code == 200

    def read(seq: int) -> set[str]:
        """Read one event's field names.

        Args:
            seq: The event's sequence.

        Returns:
            The names.
        """
        return set(client.get(f"/v1/events/{seq}", headers=bearer(TENANT_A), params=QUERY).json())

    assert read(1) == set(schema["required"])
    assert read(2) == set(schema["properties"])


def test_an_error_has_the_shape_the_reference_gives_it(client: TestClient, table: Table) -> None:
    """A refused call answers with the fields of the published error.

    Args:
        client: The test client.
        table: The event table.
    """
    _ = table
    schema: dict[str, Any] = json.loads(render())["components"]["schemas"]["ErrorResponse"]

    body = client.get("/v1/events", headers=bearer(TENANT_A)).json()

    assert set(schema["required"]) <= body.keys() <= schema["properties"].keys()


def test_the_limits_in_the_text_are_the_ones_the_app_applies() -> None:
    """The numbers written into descriptions match the defaults every environment runs on."""
    text = render()
    fields = Settings.model_fields

    for limit, window, sentence in (
        ("ingest_rate_limit", 60, "more than {} requests in a minute"),
        ("export_rate_limit", 3600, "more than {} exports in an hour"),
        ("verify_run_rate_limit", 3600, "more than {} runs in an hour"),
        ("token_rate_limit", 60, "This address made more than {} requests in a minute"),
    ):
        assert sentence.format(fields[limit].default) in text
        assert fields[limit.replace("limit", "window_seconds")].default == window
    assert f"already has {MAX_IDENTITIES} identities" in text
    assert f"already has {MAX_DESTINATIONS} webhook destinations" in text
    assert f"within {TIMEOUT_SECONDS:.0f} seconds" in text
    assert f"{MAX_ATTEMPTS} times over about {sum(RETRY_DELAYS) // 3600} hours" in text
    assert fields["export_url_seconds"].default == 15 * 60
    assert f"up to {MAX_BODY_BYTES // 1024**2} MiB and each event up to {MAX_EVENT_BYTES // 1024} KiB" in text
