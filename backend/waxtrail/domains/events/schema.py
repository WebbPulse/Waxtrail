"""The wire v1 event schema, validated one event at a time.

A batch is validated event by event so one bad event never sinks its neighbours: each raw
event either becomes a `ValidatedEvent`, already redacted and normalised, or a list of
field-level `EventError`s. Size caps are rejections that name the field, never truncation.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Final, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    IPvAnyAddress,
    JsonValue,
    StrictBool,
    StringConstraints,
    ValidationError,
    field_validator,
)
from webbpulse.audit import Redaction

if TYPE_CHECKING:
    from pydantic_core import ErrorDetails

SCHEMA_VERSION: Final = 1
"""The wire schema version stamped on every stored event."""

MAX_EVENT_BYTES: Final = 32 * 1024
"""The largest one event may be, as compact UTF-8 JSON."""

MAX_CONTEXT_BYTES: Final = 2 * 1024
"""The largest an event's `context` may be, as compact UTF-8 JSON."""

MAX_REASON_BYTES: Final = 1024
"""The largest an event's `reason` may be, in UTF-8 bytes."""

MAX_PAST: Final = timedelta(days=7)
"""How far before receipt `occurred_at` may lie."""

MAX_FUTURE: Final = timedelta(minutes=5)
"""How far after receipt `occurred_at` may lie, to absorb producer clock skew."""

KNOWN_ACTOR_KINDS: Final = frozenset(
    {
        "user",
        "service",
        "agent",
        "system",
        "api_key",
        "workload_identity",
        "github",
        "gitlab",
        "slack",
        "discord",
        "linear",
    }
)
"""Actor kinds stored without a warning. Any other kind matching the pattern is stored with one."""

TOO_LARGE: Final = "too_large"
"""The error code for every size cap, whether a byte cap or a length cap."""

_LENGTH_ERRORS: Final = frozenset({"string_too_long", "too_long"})
"""Pydantic error types that are size caps, reported as `too_large`."""

_REDACTION: Final = Redaction()
"""The same default scrubbing `webbpulse.audit` applies to its own payloads."""

INVALID_STRING: Final = "invalid_string"
"""The error code for a string, or object key, holding an unpaired UTF-16 surrogate."""

_SURROGATE: Final = re.compile("[\ud800-\udfff]")
"""Any surrogate code point left after JSON decoding, which pairs every valid surrogate pair."""

INVALID_NUMBER: Final = "invalid_number"
"""The error code for a JSON number that cannot be stored or hashed exactly."""

MAX_SAFE_INTEGER: Final = 2**53 - 1
"""The largest integer RFC 8785 canonical JSON, and so the hash chain, represents exactly."""

MAX_NUMBER_DIGITS: Final = 38
"""DynamoDB's number precision, in significant digits."""

MIN_NUMBER_EXPONENT: Final = -130
MAX_NUMBER_EXPONENT: Final = 125
"""The adjusted exponent range of a nonzero DynamoDB number."""

FLOAT_EXACT_LIMIT: Final = 2**53
"""The magnitude from which every float is a whole number RFC 8785 writes as an unsafe integer."""

ActionName = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}$")]
ActorKind = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
IdempotencyKey = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")]
OrganizationId = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^([^#]*[^#.][^#]*|\.{3,})$")]
"""An organization's id, except `.` and `..`, which any URL naming the organization would drop as path segments."""

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=256)]
Label = Annotated[str, StringConstraints(max_length=256)]
TraceField = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Outcome = Literal["succeeded", "denied", "failed"]
JsonObject = dict[str, JsonValue]


class Credential(BaseModel):
    """The credential an actor authenticated with, by id only, never its secret.

    Attributes:
        id: The credential's id, never its secret.
        kind: What kind of credential it is.
    """

    model_config = ConfigDict(extra="forbid")

    id: Identifier
    kind: Literal["api_key", "workload_identity", "oauth_client", "integration"]


class OnBehalfOf(BaseModel):
    """The principal an agent, API key or connected app acted for.

    Attributes:
        id: Your id for the principal.
        kind: What kind of principal it is.
        name: A readable name to show for it.
    """

    model_config = ConfigDict(extra="forbid")

    id: Identifier
    kind: ActorKind = "user"
    name: Label | None = None


class Actor(BaseModel):
    """Who performed the action.

    Attributes:
        id: Your id for the actor.
        kind: What kind of actor it is. An event with a kind Waxtrail doesn't know is stored with a
            warning.
        name: A readable name to show for the actor.
        source: Where the actor acted from, such as `web` or `cli`.
        ip: The IP address the actor used, IPv4 or IPv6.
        amr: How the actor signed in, as authentication method references such as `mfa`.
        credential: The credential the actor used.
        on_behalf_of: Who the actor was acting for.
        parent_id: The id of the actor that started this one, such as the agent behind a subagent.
    """

    model_config = ConfigDict(extra="forbid")

    id: Identifier
    kind: ActorKind = "user"
    name: Label | None = None
    source: Annotated[str, StringConstraints(max_length=64)] | None = None
    ip: IPvAnyAddress | None = None
    amr: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=32)]], Field(max_length=16)] = []
    credential: Credential | None = None
    on_behalf_of: OnBehalfOf | None = None
    parent_id: Identifier | None = None


class Target(BaseModel):
    """What the action was performed on.

    Attributes:
        type: What kind of thing it is, such as `document`.
        id: Your id for it.
        label: A readable name to show for it.
        version: Which version of it the action touched.
    """

    model_config = ConfigDict(extra="forbid")

    type: Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[^#]+$")]
    id: Identifier
    label: Label | None = None
    version: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None


class Context(BaseModel):
    """Request context: typed trace fields plus free-form keys.

    Attributes:
        request_id: The id of the request the action was part of.
        correlation_id: An id shared by every event of one larger operation.
        cause: The id of what led to the action.
        environment: The environment it happened in, such as `production`.
    """

    model_config = ConfigDict(extra="allow")

    request_id: TraceField | None = None
    correlation_id: TraceField | None = None
    cause: TraceField | None = None
    environment: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None


class EventIn(BaseModel):
    """One event as a tenant submits it.

    Attributes:
        idempotency_key: Makes a retry safe. For 7 days, the same key in the same organization
            answers with the event already stored.
        organization_id: Which of your customers or workspaces the event belongs to. Each one has
            its own hash chain.
        action: What happened, as 2 to 4 lowercase words joined by dots, such as `document.delete`.
        occurred_at: When it happened, with a time zone. It may be up to 7 days in the past or 5
            minutes in the future.
        actor: Who did it.
        target: What it was done to.
        context: Details of the request, up to 2 KiB. You can add keys of your own.
        payload: Any other details of the event. Values that look like secrets are removed.
        before: The target before the change. Values that look like secrets are removed.
        after: The target after the change. Values that look like secrets are removed.
        outcome: Whether the action succeeded, was denied or failed.
        dry_run: Whether it was only a rehearsal that changed nothing.
        reason: Why it was done, up to 1 KiB.
    """

    model_config = ConfigDict(extra="forbid")

    idempotency_key: IdempotencyKey | None = None
    organization_id: OrganizationId
    action: ActionName
    occurred_at: AwareDatetime
    actor: Actor
    target: Target | None = None
    context: Context | None = None
    payload: JsonObject | None = None
    before: JsonObject | None = None
    after: JsonObject | None = None
    outcome: Outcome = "succeeded"
    dry_run: StrictBool = False
    reason: str | None = None

    @field_validator("payload", "before", "after")
    @classmethod
    def _redact(cls, value: JsonObject | None) -> JsonObject | None:
        """Scrub secret-looking keys and credential-shaped values from a free-form object.

        Args:
            value: The submitted object, or None.

        Returns:
            The scrubbed copy, or None.
        """
        return None if value is None else _REDACTION.apply(value)

    @field_validator("reason")
    @classmethod
    def _check_reason(cls, value: str | None) -> str | None:
        """Cap `reason` at `MAX_REASON_BYTES` and scrub it when it looks like a credential.

        Args:
            value: The submitted note, or None.

        Returns:
            The note, or the redaction marker in its place.

        Raises:
            ValueError: When the note is over the byte cap.
        """
        if value is None:
            return None
        if len(value.encode()) > MAX_REASON_BYTES:
            raise ValueError(TOO_LARGE)
        return _REDACTION.apply({"reason": value})["reason"]


@dataclass(frozen=True, slots=True)
class EventError:
    """One field-level problem with one event.

    Attributes:
        loc: The path to the field inside the event; empty for the event as a whole.
        code: A stable machine-readable code, such as `too_large` or `missing`.
        msg: A human-readable sentence.
    """

    loc: tuple[str | int, ...]
    code: str
    msg: str


@dataclass(frozen=True, slots=True)
class ValidatedEvent:
    """One accepted event, redacted and ready to store.

    Attributes:
        event: The parsed event.
        context: The redacted context, empty when none was sent.
        warnings: Non-fatal notes, such as an actor kind the server does not know.
    """

    event: EventIn
    context: JsonObject = field(default_factory=dict)
    warnings: tuple[EventError, ...] = ()


def _compact_size(value: object) -> int:
    """Measure a JSON value as compact UTF-8 bytes.

    Args:
        value: The decoded JSON value.

    Returns:
        Its serialized size in bytes.
    """
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())


def _from_pydantic(detail: ErrorDetails) -> EventError:
    """Convert one Pydantic error into an `EventError`, mapping length caps to `too_large`.

    Args:
        detail: One entry of `ValidationError.errors()`.

    Returns:
        The equivalent event error.
    """
    message = detail["msg"]
    code = detail["type"]
    if code in _LENGTH_ERRORS or (code == "value_error" and message.endswith(TOO_LARGE)):
        code = TOO_LARGE
    return EventError(loc=tuple(detail["loc"]), code=code, msg=message)


def _size_errors(raw: dict[str, object]) -> list[EventError]:
    """Check the whole-event and `context` byte caps on the event as submitted.

    Args:
        raw: The decoded event object.

    Returns:
        A `too_large` error for each cap the event breaks.
    """
    errors: list[EventError] = []
    if _compact_size(raw) > MAX_EVENT_BYTES:
        errors.append(EventError(loc=(), code=TOO_LARGE, msg=f"The event is over {MAX_EVENT_BYTES} bytes."))
    context = raw.get("context")
    if context is not None and _compact_size(context) > MAX_CONTEXT_BYTES:
        errors.append(
            EventError(loc=("context",), code=TOO_LARGE, msg=f"The context is over {MAX_CONTEXT_BYTES} bytes.")
        )
    return errors


def _storable(number: float) -> bool:
    """Tell whether a JSON number can be stored and hashed exactly as decoded.

    Args:
        number: A decoded int or float.

    Returns:
        False for infinities, NaN, an integer outside the IEEE 754 safe range, a float whose
        magnitude is 2**53 or more, more than 38 significant digits, or a magnitude outside
        1e-130 to 1e126. A float that large is written by RFC 8785 as an integer, which reads
        back after a round trip as an int the canonical form refuses.
    """
    if isinstance(number, float) and (not math.isfinite(number) or abs(number) >= FLOAT_EXACT_LIMIT):
        return False
    if isinstance(number, int) and abs(number) > MAX_SAFE_INTEGER:
        return False
    decimal = Decimal(str(number)) if isinstance(number, float) else Decimal(number)
    significant = len("".join(map(str, decimal.as_tuple().digits)).rstrip("0"))
    if significant == 0:
        return True
    return significant <= MAX_NUMBER_DIGITS and MIN_NUMBER_EXPONENT <= decimal.adjusted() <= MAX_NUMBER_EXPONENT


def _number_errors(value: object, loc: tuple[str | int, ...] = ()) -> list[EventError]:
    """Find every number in a decoded event that DynamoDB would refuse to store.

    Args:
        value: A decoded JSON value.
        loc: Where `value` sits in the event.

    Returns:
        An `invalid_number` error at each such number.
    """
    if isinstance(value, dict):
        return [error for key, item in value.items() for error in _number_errors(item, (*loc, str(key)))]
    if isinstance(value, list):
        return [error for index, item in enumerate(value) for error in _number_errors(item, (*loc, index))]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and not _storable(value):
        return [
            EventError(
                loc=loc,
                code=INVALID_NUMBER,
                msg=(
                    "A number must be finite, with at most 38 significant digits, and no smaller than 1e-130; "
                    "its magnitude must be below 2**53."
                ),
            )
        ]
    return []


def _string_errors(value: object, loc: tuple[str | int, ...] = ()) -> list[EventError]:
    """Find every string or key in a decoded event that is not valid Unicode text.

    JSON may escape a lone surrogate, which decodes to a string UTF-8 cannot encode, so it
    could be neither measured, hashed nor stored.

    Args:
        value: A decoded JSON value.
        loc: Where `value` sits in the event.

    Returns:
        An `invalid_string` error at each such string or key.
    """
    error = EventError(loc=loc, code=INVALID_STRING, msg="A string must not contain an unpaired surrogate.")
    if isinstance(value, str):
        return [error] if _SURROGATE.search(value) else []
    if isinstance(value, dict):
        errors: list[EventError] = []
        for key, item in value.items():
            name = str(key)
            if _SURROGATE.search(name):
                errors.append(
                    EventError(
                        loc=(*loc, name.encode("utf-8", "backslashreplace").decode()),
                        code=INVALID_STRING,
                        msg=error.msg,
                    )
                )
                continue
            errors.extend(_string_errors(item, (*loc, name)))
        return errors
    if isinstance(value, list):
        return [found for index, item in enumerate(value) for found in _string_errors(item, (*loc, index))]
    return []


def _kind_warnings(event: EventIn) -> tuple[EventError, ...]:
    """Note every actor kind outside `KNOWN_ACTOR_KINDS`.

    Args:
        event: The parsed event.

    Returns:
        One warning per unknown kind.
    """
    kinds: list[tuple[tuple[str | int, ...], str]] = [(("actor", "kind"), event.actor.kind)]
    if event.actor.on_behalf_of is not None:
        kinds.append((("actor", "on_behalf_of", "kind"), event.actor.on_behalf_of.kind))
    return tuple(
        EventError(loc=loc, code="unknown_actor_kind", msg=f"Actor kind {kind!r} is not one the server knows.")
        for loc, kind in kinds
        if kind not in KNOWN_ACTOR_KINDS
    )


def _unreadable(raw: object) -> list[EventError]:
    """Find what stops an event being validated at all: not an object, or text that is not Unicode.

    Args:
        raw: The decoded JSON value submitted at one index of the batch.

    Returns:
        The errors, empty when the event can be validated field by field.
    """
    if not isinstance(raw, dict):
        return [EventError(loc=(), code="model_type", msg="An event must be a JSON object.")]
    return _string_errors(raw)


def validate_event(raw: object, *, received_at: datetime) -> ValidatedEvent | list[EventError]:
    """Validate one submitted event against wire v1.

    Args:
        raw: The decoded JSON value submitted at one index of the batch.
        received_at: When the batch arrived, which bounds `occurred_at`.

    Returns:
        The accepted event, or every error found in it.
    """
    unreadable = _unreadable(raw)
    if unreadable or not isinstance(raw, dict):
        return unreadable
    event_object: dict[str, object] = {str(key): value for key, value in raw.items()}
    errors = _size_errors(event_object) + _number_errors(event_object)
    try:
        event = EventIn.model_validate(event_object)
    except ValidationError as error:
        return errors + [_from_pydantic(detail) for detail in error.errors(include_url=False)]
    if errors:
        return errors
    occurred = event.occurred_at.astimezone(UTC)
    if occurred < received_at - MAX_PAST or occurred > received_at + MAX_FUTURE:
        return [
            EventError(
                loc=("occurred_at",),
                code="out_of_range",
                msg="occurred_at must be at most 7 days before and 5 minutes after receipt.",
            )
        ]
    try:
        context = (
            {} if event.context is None else _REDACTION.apply(event.context.model_dump(mode="json", exclude_none=True))
        )
    except ValueError as error:
        return [EventError(loc=("context",), code="too_deep", msg=str(error))]
    return ValidatedEvent(event=event, context=context, warnings=_kind_warnings(event))


def request_body_schema() -> dict[str, object]:
    """Build the OpenAPI schema of the batch body, with every reference inlined.

    The route reads its body itself so one invalid event cannot fail the whole batch, so
    FastAPI cannot derive the schema; this documents it for the generated SDKs.

    Returns:
        A self-contained JSON schema for `{"events": [...]}`.
    """
    event_schema = EventIn.model_json_schema()
    definitions = event_schema.pop("$defs", {})
    inlined = _inline(event_schema, definitions)
    return {
        "type": "object",
        "required": ["events"],
        "additionalProperties": False,
        "properties": {"events": {"type": "array", "minItems": 1, "maxItems": 100, "items": inlined}},
    }


_REF: Final = re.compile(r"^#/\$defs/(?P<name>.+)$")


def _inline(node: object, definitions: dict[str, object]) -> object:
    """Replace every `$ref` into `definitions` with the definition itself.

    Args:
        node: A JSON schema node.
        definitions: The `$defs` the node's references point into.

    Returns:
        The node with no references left.
    """
    if isinstance(node, dict):
        reference = node.get("$ref")
        if isinstance(reference, str) and (match := _REF.match(reference)):
            return _inline(definitions[match["name"]], definitions)
        return {key: _inline(value, definitions) for key, value in node.items()}
    if isinstance(node, list):
        return [_inline(item, definitions) for item in node]
    return node
