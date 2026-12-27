"""The wire v1 event schema, one event at a time."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from waxtrail.domains.events.schema import (
    MAX_EVENT_BYTES,
    EventError,
    ValidatedEvent,
    request_body_schema,
    validate_event,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def make_event(**overrides: object) -> dict[str, Any]:
    """Build a minimal valid event, with fields replaced or added.

    Args:
        **overrides: Fields to set on the event.

    Returns:
        The raw event.
    """
    event: dict[str, Any] = {
        "organization_id": "ws_123",
        "action": "issue.status_changed",
        "occurred_at": "2026-12-09T11:59:00.123Z",
        "actor": {"id": "usr_42"},
    }
    event.update(overrides)
    return event


def accepted(raw: object) -> ValidatedEvent:
    """Validate an event that must be accepted.

    Args:
        raw: The raw event.

    Returns:
        The accepted event.
    """
    outcome = validate_event(raw, received_at=NOW)
    assert isinstance(outcome, ValidatedEvent), outcome
    return outcome


def rejected(raw: object) -> list[EventError]:
    """Validate an event that must be rejected.

    Args:
        raw: The raw event.

    Returns:
        Its errors.
    """
    outcome = validate_event(raw, received_at=NOW)
    assert isinstance(outcome, list), outcome
    return outcome


def codes(errors: list[EventError]) -> set[tuple[tuple[str | int, ...], str]]:
    """Reduce errors to their location and code.

    Args:
        errors: The errors.

    Returns:
        Each error's location and code.
    """
    return {(error.loc, error.code) for error in errors}


def test_full_v1_event_with_every_amendment_is_accepted() -> None:
    """Every amended field validates and keeps its value."""
    validated = accepted(
        make_event(
            idempotency_key="01JF8Y2K3M4N5P6Q7R8S9T0V1W",
            actor={
                "id": "agent_7",
                "kind": "agent",
                "name": "Triage bot",
                "source": "mcp",
                "ip": "203.0.113.9",
                "amr": ["pwd", "mfa"],
                "credential": {"id": "key_1", "kind": "api_key"},
                "on_behalf_of": {"id": "usr_42", "kind": "user", "name": "Ada"},
                "parent_id": "agent_1",
            },
            target={"type": "flag", "id": "proj_1/new_ui", "label": "New UI", "version": "17"},
            context={
                "request_id": "req_abc",
                "correlation_id": "turn_9",
                "cause": "evt_1",
                "environment": "production",
                "user_agent": "curl/8",
            },
            outcome="denied",
            dry_run=True,
            reason="Policy blocks writes on Fridays",
        )
    )

    event = validated.event
    assert event.actor.credential is not None
    assert event.actor.credential.kind == "api_key"
    assert event.actor.on_behalf_of is not None
    assert event.actor.parent_id == "agent_1"
    assert event.target is not None
    assert event.target.version == "17"
    assert event.outcome == "denied"
    assert event.dry_run is True
    assert validated.context["correlation_id"] == "turn_9"
    assert validated.context["user_agent"] == "curl/8"
    assert validated.warnings == ()


def test_defaults_apply_when_optional_fields_are_absent() -> None:
    """Outcome defaults to succeeded, dry_run to false and actor kind to user."""
    event = accepted(make_event()).event

    assert event.outcome == "succeeded"
    assert event.dry_run is False
    assert event.actor.kind == "user"


def test_unknown_actor_kind_is_stored_with_a_warning() -> None:
    """An open-set kind matching the pattern warns rather than rejects."""
    validated = accepted(make_event(actor={"id": "x", "kind": "jira", "on_behalf_of": {"id": "y", "kind": "robot"}}))

    assert {warning.loc for warning in validated.warnings} == {("actor", "kind"), ("actor", "on_behalf_of", "kind")}
    assert {warning.code for warning in validated.warnings} == {"unknown_actor_kind"}


@pytest.mark.parametrize("kind", ["User", "1user", "a" * 33, "has-dash"])
def test_actor_kind_outside_the_pattern_is_invalid(kind: str) -> None:
    """A kind that breaks the pattern is invalid."""
    assert ("actor", "kind") in {error.loc for error in rejected(make_event(actor={"id": "x", "kind": kind}))}


@pytest.mark.parametrize("action", ["flag.killed", "experiment.started", "a.b.c.d", "member_x.removed_all"])
def test_open_action_vocabulary_accepts_dot_namespaced_names(action: str) -> None:
    """Any lowercase two to four segment action is accepted without a registry."""
    accepted(make_event(action=action))


@pytest.mark.parametrize("action", ["issue", "a.b.c.d.e", "Issue.updated", "issue.", "issue.1updated"])
def test_action_outside_the_vocabulary_pattern_is_invalid(action: str) -> None:
    """An action breaking the pattern is invalid at `action`."""
    assert ("action",) in {error.loc for error in rejected(make_event(action=action))}


def test_event_over_the_size_cap_is_too_large_not_truncated() -> None:
    """A 32 KB event is rejected with `too_large` on the whole event."""
    errors = rejected(make_event(payload={"blob": "x" * MAX_EVENT_BYTES}))

    assert ((), "too_large") in codes(errors)


def test_context_over_two_kilobytes_is_too_large() -> None:
    """A context over 2 KB is rejected naming `context`."""
    errors = rejected(make_event(context={"note": "x" * 2100}))

    assert codes(errors) == {(("context",), "too_large")}


def test_reason_over_one_kilobyte_is_too_large() -> None:
    """A reason over 1 KB of UTF-8 is rejected naming `reason`."""
    errors = rejected(make_event(reason="é" * 600))

    assert codes(errors) == {(("reason",), "too_large")}


@pytest.mark.parametrize(
    ("field", "value", "loc"),
    [
        ("target", {"type": "flag", "id": "f", "version": "v" * 65}, ("target", "version")),
        ("context", {"request_id": "r" * 129}, ("context", "request_id")),
        ("context", {"environment": "e" * 65}, ("context", "environment")),
        ("idempotency_key", "k" * 129, ("idempotency_key",)),
    ],
)
def test_length_caps_report_too_large_naming_the_field(field: str, value: object, loc: tuple[str, ...]) -> None:
    """A string over its length cap is `too_large` at that field."""
    assert codes(rejected(make_event(**{field: value}))) == {(loc, "too_large")}


def test_secret_material_is_redacted_from_free_form_fields() -> None:
    """Secret-looking keys and credential-shaped values are scrubbed before storage."""
    validated = accepted(
        make_event(
            payload={"password": "hunter2", "nested": {"api_token": "abc"}, "ok": 1},
            context={"authorization": "Bearer abc"},
        )
    )

    assert validated.event.payload == {"password": "[redacted]", "nested": {"api_token": "[redacted]"}, "ok": 1}
    assert validated.context["authorization"] == "[redacted]"


@pytest.mark.parametrize(
    ("overrides", "loc"),
    [
        ({"occurred_at": "2026-12-09T11:59:00"}, ("occurred_at",)),
        ({"occurred_at": "2026-12-01T11:59:00Z"}, ("occurred_at",)),
        ({"occurred_at": "2026-12-09T12:06:00Z"}, ("occurred_at",)),
        ({"organization_id": "ws#1"}, ("organization_id",)),
        ({"organization_id": "."}, ("organization_id",)),
        ({"organization_id": ".."}, ("organization_id",)),
        ({"target": {"type": "is#sue", "id": "1"}}, ("target", "type")),
        ({"dry_run": "yes"}, ("dry_run",)),
        ({"outcome": "maybe"}, ("outcome",)),
        ({"tenant_id": "other"}, ("tenant_id",)),
        ({"actor": {"id": "x", "credential": {"id": "k", "kind": "password"}}}, ("actor", "credential", "kind")),
        ({"actor": {"id": "x", "ip": "not-an-ip"}}, ("actor", "ip")),
        ({"idempotency_key": "has space"}, ("idempotency_key",)),
    ],
)
def test_field_level_errors_name_the_field(overrides: dict[str, Any], loc: tuple[str, ...]) -> None:
    """Each invalid field is reported at its own location."""
    assert loc in {error.loc for error in rejected(make_event(**overrides))}


def test_occurred_at_inside_the_window_is_accepted() -> None:
    """Six days back and four minutes ahead are both inside the window."""
    accepted(make_event(occurred_at=(NOW - timedelta(days=6)).isoformat()))
    accepted(make_event(occurred_at=(NOW + timedelta(minutes=4)).isoformat()))


def test_missing_required_fields_are_reported() -> None:
    """An empty object names every required field."""
    assert {error.loc for error in rejected({})} >= {("organization_id",), ("action",), ("occurred_at",), ("actor",)}


def test_non_object_event_is_invalid() -> None:
    """An event that is not a JSON object is invalid as a whole."""
    assert codes(rejected(["not", "an", "event"])) == {((), "model_type")}


def test_context_nested_too_deeply_is_invalid() -> None:
    """A context deeper than redaction walks is rejected rather than stored unscrubbed."""
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(40):
        node["a"] = {}
        node = node["a"]

    assert codes(rejected(make_event(context=deep))) == {(("context",), "too_deep")}


def test_request_body_schema_is_self_contained() -> None:
    """The documented body schema carries no references the OpenAPI document cannot resolve."""
    schema = request_body_schema()

    assert "$ref" not in json.dumps(schema)
    assert schema["required"] == ["events"]
