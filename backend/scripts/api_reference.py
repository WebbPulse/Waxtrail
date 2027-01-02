"""Write the public API reference the console serves, built from the app's own OpenAPI schema.

    uv run python -m scripts.api_reference

The live API publishes no schema. This one is built ahead of time and holds only what a
customer needs: a route appears once `OPERATIONS` describes it, or is named in `INTERNAL`,
and one in neither stops the build, so a new route never becomes public by accident.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from pydantic import JsonValue

from waxtrail.wiring import build_app

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import FastAPI

type Node = dict[str, JsonValue]
"""One JSON object of a schema."""

TARGET: Final = Path(__file__).resolve().parents[2] / "frontend" / "public" / "openapi.json"
"""Where the committed reference lives, served with the console's static files."""

SERVER: Final = "https://api.waxtrail.dev"
"""The production API."""

SECURITY_SCHEME: Final = "bearer"
"""The name of the one security scheme."""

READ: Final = "events:read"
"""The scope that reads events."""

WRITE: Final = "events:write"
"""The scope that records events."""

MANAGE: Final = "org:manage"
"""The scope that manages keys and workload identities."""

SCOPES: Final = (READ, WRITE, MANAGE)
"""Every scope a key can hold."""

NO_CREDENTIAL: Final = "The key is missing, unknown, revoked or expired."
"""The 401 of every route that takes a key."""

MALFORMED: Final = "The request is not valid. `details` names each field that is wrong."
"""The usual 422."""

SHREDDED: Final = "the account's data was permanently erased"
"""What a 403 says once an account's encryption key is destroyed."""

NOT_READER: Final = f"The key lacks `{READ}`, or {SHREDDED}."
"""The 403 of the routes that read."""

NOT_MANAGER: Final = f"The key lacks `{MANAGE}`."
"""The 403 of the routes that manage access."""

UNRECORDED: Final = "The change could not be recorded in your audit trail, so it was not made. Try again."
"""The 503 of a change that is itself audited."""


@dataclass(frozen=True, slots=True)
class Operation:
    """What the reference says about one route.

    Attributes:
        title: What the route does, as a short instruction.
        text: How to use it.
        errors: Every error status it can answer with, and why.
        scopes: The scopes a key needs. Empty when any valid key will do, None when no key is needed.
        success: What a successful answer holds.
    """

    title: str
    text: str
    errors: Mapping[int, str]
    scopes: tuple[str, ...] | None = (READ,)
    success: str = "The request succeeded."


SIGN_IN: Final = frozenset(
    {
        ("get", "/v1/identity/oauth/providers"),
        ("get", "/v1/identity/passkeys/availability"),
        ("get", "/v1/identity/sessions"),
        ("post", "/v1/identity/login"),
        ("post", "/v1/identity/logout"),
        ("post", "/v1/identity/logout-all"),
        ("post", "/v1/identity/password"),
        ("post", "/v1/identity/refresh"),
        ("post", "/v1/identity/register"),
        ("post", "/v1/identity/sessions/revoke-others"),
        ("post", "/v1/identity/step-up"),
        ("delete", "/v1/identity/sessions/{family_id}"),
    }
)
"""Routes that sign people in to the console, which no API key reaches."""

INTERNAL: Final = frozenset({("get", "/"), ("get", "/health")}) | SIGN_IN
"""Routes that serve our own monitoring and console, and stay out of the reference."""

OPERATIONS: Final[Mapping[tuple[str, str], Operation]] = {
    ("post", "/v1/events"): Operation(
        title="Record events",
        text=(
            "Records 1 to 100 events. Each event gets its own result, so one bad event does not stop the others. "
            "Check every result: the answer is 200 as long as one event was valid. Send an event marked "
            "`stream_busy` again with the same `idempotency_key`.\n\n"
            "The body may be up to 1 MiB and each event up to 32 KiB."
        ),
        scopes=(WRITE,),
        success="One result for each event, in the order you sent them.",
        errors={
            403: f"The key lacks `{WRITE}`, or {SHREDDED}.",
            413: "The body is over 1 MiB.",
            422: "Every event was invalid, in which case the body holds their results, or the body is not a list "
            "of 1 to 100 events.",
            429: "You sent more than 600 requests in a minute. Wait for the seconds in `Retry-After`.",
        },
    ),
    ("get", "/v1/events"): Operation(
        title="List events",
        text="Lists one organization's events, newest first. Filters narrow the list and can be combined.",
        success="One page of events.",
        errors={
            400: "The cursor belongs to a different listing.",
            403: NOT_READER,
            409: "A listed event failed its integrity check. Verify the organization's chain to find out more.",
            422: "A filter is not valid, `target_id` was sent without `target_type`, or `from` is not before `to`.",
        },
    ),
    ("get", "/v1/events/{seq}"): Operation(
        title="Read an event",
        text="Reads one event by its place in its organization's chain.",
        success="The event.",
        errors={
            403: NOT_READER,
            404: "The organization has no event at that place.",
            409: "The event failed its integrity check. Verify the organization's chain to find out more.",
            422: MALFORMED,
        },
    ),
    ("get", "/v1/facets"): Operation(
        title="List actions and target types",
        text="Lists the actions and target types an organization's events have used, in alphabetical order. "
        "Each list holds at most 500 values.",
        success="Both lists.",
        errors={403: NOT_READER, 422: MALFORMED},
    ),
    ("get", "/v1/verify"): Operation(
        title="Verify a chain",
        text=(
            "Recomputes the hashes of one organization's events and compares them with what is stored. A long "
            "chain is checked a page at a time: while `next_from_seq` is present, call again with it as `from_seq`."
        ),
        success="What was checked, and the first broken link if there is one.",
        errors={403: NOT_READER, 422: "The range is not valid, or `to_seq` is below `from_seq`."},
    ),
    ("post", "/v1/verify-runs"): Operation(
        title="Run a recorded check",
        text=(
            "Verifies an organization's whole chain and keeps the result. Each call checks one page. While `status` "
            "is `unfinished`, call again with its `run_id`. Only the key that started a run can continue it.\n\n"
            "A finished run is recorded as an event in your own `waxtrail` organization."
        ),
        success="How the run stands.",
        errors={
            403: NOT_READER,
            404: "The organization has no events, or there is no such run.",
            409: "Another request is continuing the run.",
            422: MALFORMED,
            429: "You started more than 60 runs in an hour. Wait for the seconds in `Retry-After`.",
            503: "The result could not be recorded yet. Try again.",
        },
    ),
    ("get", "/v1/verify-runs"): Operation(
        title="List recorded checks",
        text="Lists an organization's recorded checks, newest first.",
        success="One page of runs.",
        errors={403: NOT_READER, 422: MALFORMED},
    ),
    ("get", "/v1/streams/{organization_id}/proof"): Operation(
        title="Get a daily proof",
        text=(
            "Proves that an organization's chain was part of a day's signed root. Keep the answer to show later that "
            "events up to `leaf.seq` have not changed since that day."
        ),
        success="The proof, the signed root and its signature.",
        errors={
            403: f"The key lacks `{READ}`.",
            404: f"There is no signed root for that day, the organization is not part of it, or {SHREDDED}.",
            422: MALFORMED,
            503: "Proofs are not available right now.",
        },
    ),
    ("get", "/v1/me"): Operation(
        title="Describe your key",
        text="Says what the calling key may do. Any valid key may ask, and a key that can read events also gets the "
        "organizations it can read.",
        scopes=(),
        success="The key's details.",
        errors={400: "The cursor belongs to a different listing.", 422: MALFORMED},
    ),
    ("post", "/v1/exports"): Operation(
        title="Start an export",
        text=(
            "Writes one organization's events to a CSV or JSON Lines file, newest first. It takes the same filters as "
            "listing events. The export runs in the background: read it until `status` is no longer `pending`.\n\n"
            "Values are written exactly as they were recorded. A spreadsheet can run a value that starts with `=`, "
            "`+`, `-` or `@` as a formula, so treat a CSV you open in one as untrusted."
        ),
        success="The export has started.",
        errors={
            403: NOT_READER,
            422: MALFORMED,
            429: "You started more than 20 exports in an hour. Wait for the seconds in `Retry-After`.",
            503: "The export could not be started. Try again.",
        },
    ),
    ("get", "/v1/exports/{export_id}"): Operation(
        title="Read an export",
        text="Says how an export stands. Once it is complete, each read gives a new download link that works for "
        "15 minutes.",
        success="The export.",
        errors={
            403: NOT_READER,
            404: "There is no such export.",
            422: MALFORMED,
            503: "Exports are not available right now.",
        },
    ),
    ("post", "/v1/api-keys"): Operation(
        title="Create an API key",
        text="Creates a key. The answer is the only time the key itself is shown, so store it somewhere safe.",
        scopes=(MANAGE,),
        success="The new key.",
        errors={
            403: f"The key lacks `{MANAGE}` or a scope it tried to grant.",
            422: "A scope is unknown, the expiry is in the past, or another field is not valid.",
            503: UNRECORDED,
        },
    ),
    ("get", "/v1/api-keys"): Operation(
        title="List API keys",
        text="Lists your account's keys, oldest first. The keys themselves are never shown again.",
        scopes=(MANAGE,),
        success="One page of keys.",
        errors={403: NOT_MANAGER, 422: MALFORMED},
    ),
    ("post", "/v1/api-keys/{key_id}/rotate"): Operation(
        title="Rotate an API key",
        text="Replaces a key with a new one that has the same name and scopes. The old key stops working at once, "
        "or after `grace_seconds` so you have time to switch.",
        scopes=(MANAGE,),
        success="The replacement key.",
        errors={
            403: f"The key lacks `{MANAGE}` or a scope the rotated key has.",
            404: "There is no such key, or it no longer works.",
            409: "The key has already been rotated.",
            422: "`grace_seconds` is over 7 days, or another field is not valid.",
            503: UNRECORDED,
        },
    ),
    ("delete", "/v1/api-keys/{key_id}"): Operation(
        title="Revoke an API key",
        text="Stops a key from working. This also revokes every key it created, and removes every workload identity "
        "and webhook destination those keys made.",
        scopes=(MANAGE,),
        success="The key no longer works.",
        errors={403: NOT_MANAGER, 404: "There is no such key.", 422: MALFORMED, 503: UNRECORDED},
    ),
    ("get", "/v1/workload-identities"): Operation(
        title="List workload identities",
        text="Lists the workloads your account trusts, oldest first.",
        scopes=(MANAGE,),
        success="The identities.",
        errors={403: NOT_MANAGER, 422: MALFORMED},
    ),
    ("post", "/v1/workload-identities"): Operation(
        title="Trust a workload",
        text=(
            "Lets an AWS IAM role or an OIDC subject, such as a GitHub Actions workflow, get short-lived tokens "
            "instead of storing an API key. Send exactly one of `aws` and `oidc`. An account can have up to 100 "
            "identities."
        ),
        scopes=(MANAGE,),
        success="The new identity.",
        errors={
            403: f"The key lacks `{MANAGE}` or a scope it tried to grant, or {SHREDDED}.",
            409: "Your account already has 100 identities.",
            422: MALFORMED,
            503: UNRECORDED,
        },
    ),
    ("delete", "/v1/workload-identities/{identity_id}"): Operation(
        title="Stop trusting a workload",
        text="Removes an identity. Every token it holds stops working.",
        scopes=(MANAGE,),
        success="The identity is gone.",
        errors={403: NOT_MANAGER, 404: "There is no such identity.", 422: MALFORMED, 503: UNRECORDED},
    ),
    ("get", "/v1/webhook-destinations"): Operation(
        title="List webhook destinations",
        text="Lists where your events are sent, oldest first. Signing secrets are never shown again.",
        scopes=(MANAGE,),
        success="The destinations.",
        errors={403: f"The key lacks `{MANAGE}`, or {SHREDDED}.", 422: MALFORMED},
    ),
    ("post", "/v1/webhook-destinations"): Operation(
        title="Send events to an address",
        text=(
            "Posts every event recorded from now on to an HTTPS address on the public internet: all your "
            "organizations' events, and the ones we record about changes to your account. The body is the event as "
            "`GET /v1/events/{seq}` returns it.\n\n"
            "To check that a request came from us, compute the HMAC-SHA256 of the `X-Webhook-Timestamp` header, a "
            "full stop and the raw body, keyed with the signing secret. The `X-Webhook-Signature` header is `sha256=` "
            "followed by that value in hex. Refuse old timestamps.\n\n"
            "Answer with any 2xx status within 10 seconds. Anything else counts as a failure, redirects included, and "
            "each event is tried up to 8 times over about 10 hours. An event can arrive more than once or out of "
            "order, so use its `id` to spot repeats."
        ),
        scopes=(MANAGE,),
        success="The new destination, with its signing secret.",
        errors={
            403: f"The key lacks `{MANAGE}`, or {SHREDDED}.",
            409: "Your account already has 10 webhook destinations.",
            422: "The address is not a public HTTPS URL, or another field is not valid.",
            503: UNRECORDED,
        },
    ),
    ("post", "/v1/webhook-destinations/{destination_id}/rotate-secret"): Operation(
        title="Rotate a signing secret",
        text="Replaces a destination's signing secret. The old one stops being used at once.",
        scopes=(MANAGE,),
        success="The new signing secret.",
        errors={
            403: f"The key lacks `{MANAGE}`, or {SHREDDED}.",
            404: "There is no such destination.",
            409: "The destination was changed or removed at the same time.",
            422: MALFORMED,
            503: UNRECORDED,
        },
    ),
    ("delete", "/v1/webhook-destinations/{destination_id}"): Operation(
        title="Stop sending events to an address",
        text="Removes a destination. Events still waiting to be sent to it are dropped.",
        scopes=(MANAGE,),
        success="The destination is gone.",
        errors={403: NOT_MANAGER, 404: "There is no such destination.", 422: MALFORMED, 503: UNRECORDED},
    ),
    ("post", "/v1/auth/token"): Operation(
        title="Get a token for a workload",
        text=(
            "Exchanges proof of a workload's identity for a token that works for 15 minutes. It needs no API key. "
            "Send exactly one of `aws_sigv4` and `oidc_jwt`."
        ),
        scopes=None,
        success="The token.",
        errors={
            401: "The proof is not valid, or no identity trusts it. The answer does not say which.",
            403: "The request came through the console's address. Send it to the API's own address.",
            422: MALFORMED,
            429: "This address made more than 60 requests in a minute. Wait for the seconds in `Retry-After`.",
            503: "The proof could not be checked. Try again.",
        },
    ),
}
"""Every public route, in the order the reference shows them."""

SECTIONS: Final[Mapping[str, str]] = {
    "events": "Events",
    "verify": "Verification",
    "proof": "Verification",
    "identity": "Your key",
    "exports": "Exports",
    "api-keys": "API keys",
    "workload-identities": "Workload identities",
    "webhooks": "Webhooks",
}
"""The heading each of the app's tags appears under."""

PARAMETERS: Final[Mapping[str, str]] = {
    "organization_id": "The organization, by the id you record its events with.",
    "actor": "Only events by this actor id.",
    "action": "Only events of this action.",
    "target_type": "Only events on targets of this type.",
    "target_id": "Only events on this target id. Needs `target_type`.",
    "from": "Only events that occurred at or after this time.",
    "to": "Only events that occurred before this time.",
    "cursor": "The `next_cursor` of the page before.",
    "limit": "The most items on a page.",
    "include_total": "Also count the matching events. This makes the request slower.",
    "seq": "The event's place in its organization's chain, from 1.",
    "from_seq": "The first sequence to check.",
    "to_seq": "The last sequence to check. Leave it out to check to the end.",
    "date": "The UTC day, as `YYYY-MM-DD`.",
    "export_id": "The export's id.",
    "key_id": "The key's id, which is not the key itself.",
    "identity_id": "The identity's id.",
    "destination_id": "The destination's id.",
}
"""What each path and query parameter means. A name means the same on every route."""

KEY_FIELDS: Final[Mapping[str, str]] = {
    "key_id": "The key's id. Use it to rotate or revoke the key.",
    "name": "The key's label.",
    "prefix": "The start of the key, to tell two keys apart.",
    "key_format": "The key's format.",
    "scopes": "What the key may do.",
    "owner_id": "Who in your account the key belongs to.",
    "created_by": "Who created it, or made it by rotating another key: the `key_id` of an API key, `user:` and a "
    "person's id, or `svc-` and your account's id for a key Waxtrail issued. Null when it was not recorded.",
    "kind": "The kind of key. Always `service`.",
    "created_at": "When it was created.",
    "expires_at": "When it stops working. Null when it never expires.",
    "last_used_at": "When it was last used. Empty when it never was.",
    "revoked_at": "When it was revoked. Empty while it works.",
}
"""The fields of an API key."""

BATCH: Final = "Batch"
"""The name `FIELDS` gives the one request body that has no model."""

FIELDS: Final[Mapping[str, Mapping[str, str]]] = {
    BATCH: {"events": "The events, 1 to 100 of them."},
    "ApiKeyView": KEY_FIELDS,
    "ApiKeyCreatedResponse": {**KEY_FIELDS, "secret": "The key itself. It is never shown again."},
    "ApiKeyCreateRequest": {
        "scopes": f"What the key may do: any of `{READ}`, `{WRITE}` and `{MANAGE}`. Your key must hold them too.",
        "expires_at": "When the key stops working. Leave it out for a key that never expires.",
        "key_format": "Leave this out. Only the standard format works with this API.",
    },
    "ApiKeyPage": {
        "items": "The keys.",
        "next_cursor": "Send this as `cursor` to read the next page. Null on the last page.",
    },
    "ApiKeyRotateRequest": {
        "grace_seconds": "How many seconds the old key keeps working, up to 7 days. 0 stops it at once.",
    },
    "AwsProofBody": {
        "headers": "The headers of a signed STS `GetCallerIdentity` request. Sign an `x-webbpulse-audience` header "
        f"into it with the value `{SERVER}`.",
    },
    "ErrorResponse": {
        "status": "The HTTP status.",
        "message": "What went wrong, as a sentence.",
        "request_id": "The request's id, also sent in the `X-Request-ID` header. Quote it when you ask for help.",
        "error_code": "What went wrong, as a stable code such as `NOT_FOUND`.",
        "details": "What is wrong with each field. Only on a 422.",
    },
    "ExportRequest": {"from": PARAMETERS["from"], "to": PARAMETERS["to"]},
    "ManifestLeaf": {
        "tenant_id": "Your account's id.",
        "organization_id": "The organization.",
        "seq": "The last sequence the day's root covers.",
        "hash": "The hash of the event at that sequence.",
        "shredded": "Whether the account's data was permanently erased.",
    },
    "ValidationErrorDetail": {
        "field": "The path to the field, or `_root` for the body itself.",
        "message": "What is wrong, as a sentence.",
        "type": "What is wrong, as a stable code such as `missing`.",
    },
    "RootSignature": {"algorithm": "The signing algorithm.", "key_id": "The id of the signing key."},
    "RootStatement": {
        "manifest_key": "The name of the day's manifest.",
        "manifest_sha256": "The SHA-256 of the day's manifest, hex.",
        "previous_root_hash": "The root of the day before, hex. Null when there was none.",
    },
}
"""Public wording for the fields whose docstring is missing or is written for us."""

STORED_EVENT: Final = "StoredEvent"
"""The component that describes an event as it is read back."""

SERVER_FIELDS: Final[Mapping[str, Node]] = {
    "id": {"type": "string", "description": "The event's id, given by Waxtrail."},
    "seq": {"type": "integer", "minimum": 1, "description": "The event's place in its organization's chain, from 1."},
    "received_at": {"type": "string", "format": "date-time", "description": "When Waxtrail received it."},
    "tenant_id": {"type": "string", "description": "Your account's id."},
    "schema_version": {"type": "integer", "description": "The version of the event's format."},
    "prev_hash": {"type": "string", "description": "The hash of the event before it."},
    "hash": {"type": "string", "description": "The event's own hash, which covers `prev_hash`."},
}
"""The fields Waxtrail adds to an event."""

OPTIONAL_STORED: Final = frozenset({"idempotency_key", "target", "payload", "before", "after", "reason"})
"""The fields a stored event leaves out when they were not sent."""

_ATTRIBUTE: Final = re.compile(r"^ {4}(?P<name>\w+): (?P<text>.+)$")
_REFERENCE: Final = re.compile(r"^#/components/schemas/(?P<name>.+)$")


class UndescribedError(Exception):
    """Something would be published without a description, or published without being chosen."""


@dataclass(slots=True)
class _Components:
    """The schemas the public routes reach.

    Attributes:
        source: Every schema of the app.
        used: The schemas reached so far, cleaned.
    """

    source: Node
    used: Node = field(default_factory=dict)


def _node(value: JsonValue) -> Node:
    """Narrow a JSON value to an object.

    Args:
        value: The value.

    Returns:
        The same value.

    Raises:
        TypeError: It is not an object.
    """
    if not isinstance(value, dict):
        message = f"expected an object, not {type(value).__name__}"
        raise TypeError(message)
    return value


def attributes(docstring: str) -> dict[str, str]:
    """Read the `Attributes:` section of a Google style docstring.

    Args:
        docstring: The docstring, dedented.

    Returns:
        Each attribute's text on one line.
    """
    _, _, section = docstring.partition("Attributes:\n")
    found: dict[str, str] = {}
    for line in section.splitlines():
        if line and not line.startswith(" "):
            break
        match = _ATTRIBUTE.match(line)
        if match is not None:
            found[match["name"]] = match["text"]
        elif found and line.strip():
            last = next(reversed(found))
            found[last] = f"{found[last]} {line.strip()}"
    return found


def _clean_object(schema: Node, name: str, components: _Components) -> Node:
    """Describe an object's fields and drop the text written for us.

    Args:
        schema: The object's schema.
        name: The schema's name.
        components: The schemas reached so far.

    Returns:
        The public schema.

    Raises:
        UndescribedError: A field has no description.
    """
    documented = {**attributes(str(schema.get("description", ""))), **FIELDS.get(name, {})}
    fields: Node = {}
    for key, value in _node(schema["properties"]).items():
        field_schema = _node(value)
        text = documented.get(key, field_schema.get("description"))
        if not isinstance(text, str) or "Attributes:" in text:
            message = f"{name}.{key} has no description"
            raise UndescribedError(message)
        fields[key] = {**_node(_clean(field_schema, key, components)), "description": text}
    kept = {key: value for key, value in schema.items() if key not in {"title", "description", "properties"}}
    return {**kept, "properties": fields}


def _clean(value: JsonValue, name: str, components: _Components) -> JsonValue:
    """Make a schema public, following every reference it holds.

    Args:
        value: The schema, or a part of one.
        name: The name of the schema or field it belongs to.
        components: The schemas reached so far, added to.

    Returns:
        The public schema.
    """
    if isinstance(value, list):
        return [_clean(item, name, components) for item in value]
    if not isinstance(value, dict):
        return value
    if "properties" in value:
        return _clean_object(value, str(value.get("title", name)), components)
    reference = value.get("$ref")
    match = _REFERENCE.match(reference) if isinstance(reference, str) else None
    if match is not None and match["name"] not in components.used:
        components.used[match["name"]] = {}
        components.used[match["name"]] = _clean(components.source[match["name"]], match["name"], components)
    return {
        key: item if key in {"default", "const", "enum"} else _clean(item, name, components)
        for key, item in value.items()
        if key not in {"title", "description"}
    }


def _error(status: int, text: str, declared: Node, components: _Components) -> Node:
    """Describe one error answer.

    Args:
        status: The status.
        text: When it is sent.
        declared: The app's own responses for the route.
        components: The schemas reached so far.

    Returns:
        The response object, whose body is the shared error unless the route says otherwise.
    """
    shared: Node = {"$ref": "#/components/schemas/ErrorResponse"}
    content = _node(declared.get(str(status), {})).get("content")
    own = shared if content is None else _node(_node(_node(content)["application/json"])["schema"])
    schema: Node = shared if own == shared else {"anyOf": [own, shared]}
    return {"description": text, "content": {"application/json": {"schema": _clean(schema, "", components)}}}


def _parameters(route: Node) -> list[JsonValue]:
    """Describe a route's parameters.

    Args:
        route: The app's operation.

    Returns:
        The parameters.

    Raises:
        UndescribedError: One is not in `PARAMETERS`.
    """
    described: list[JsonValue] = []
    for item in cast("list[JsonValue]", route.get("parameters", [])):
        parameter = _node(item)
        name = str(parameter["name"])
        if name not in PARAMETERS:
            message = f"the parameter {name} has no description"
            raise UndescribedError(message)
        schema = {key: value for key, value in _node(parameter["schema"]).items() if key != "title"}
        described.append(
            {
                "name": name,
                "in": parameter["in"],
                "required": parameter.get("required", False),
                "description": PARAMETERS[name],
                "schema": schema,
            }
        )
    return described


def _operation(route: Node, described: Operation, components: _Components) -> Node:
    """Build the public form of one route.

    Args:
        route: The app's operation.
        described: What the reference says about it.
        components: The schemas reached so far.

    Returns:
        The operation.

    Raises:
        UndescribedError: The app declares an error the reference does not explain.
    """
    declared = _node(route["responses"])
    errors = dict(described.errors) if described.scopes is None else {401: NO_CREDENTIAL, **described.errors}
    missing = {status for status in declared if not status.startswith("2")} - {str(status) for status in errors}
    if missing:
        message = f"{described.title} does not explain {', '.join(sorted(missing))}"
        raise UndescribedError(message)
    responses: Node = {}
    for status, response in declared.items():
        if status.startswith("2"):
            content = _node(response).get("content")
            answer: Node = {"description": described.success}
            if content is not None:
                answer["content"] = _clean(content, "", components)
            responses[status] = answer
    for status, text in sorted(errors.items()):
        responses[str(status)] = _error(status, text, declared, components)
    tags = cast("list[str]", route["tags"])
    public: Node = {
        "tags": [SECTIONS[tags[0]]],
        "summary": described.title,
        "description": described.text,
        "security": [] if described.scopes is None else [{SECURITY_SCHEME: list(described.scopes)}],
        "parameters": _parameters(route),
        "responses": responses,
    }
    if "requestBody" in route:
        public["requestBody"] = _clean(route["requestBody"], BATCH, components)
    return public


def _describe_stored_events(paths: Node, components: _Components) -> None:
    """Replace the untyped event of the read routes with the fields an event really has.

    Args:
        paths: The public paths, changed in place.
        components: The schemas reached so far, changed in place.
    """
    body = _node(_node(_node(paths["/v1/events"])["post"])["requestBody"])
    batch = _node(_node(_node(body["content"])["application/json"])["schema"])
    sent = _node(_node(_node(batch["properties"])["events"])["items"])
    fields = {**SERVER_FIELDS, **_node(sent["properties"])}
    components.used[STORED_EVENT] = {
        "type": "object",
        "required": [name for name in fields if name not in OPTIONAL_STORED],
        "properties": fields,
    }
    reference: Node = {"$ref": f"#/components/schemas/{STORED_EVENT}"}
    page = _node(components.used["EventListResponse"])
    _node(_node(page["properties"])["events"])["items"] = reference
    answer = _node(_node(_node(_node(paths["/v1/events/{seq}"])["get"])["responses"])["200"])
    answer["content"] = {"application/json": {"schema": reference}}


def document(app: FastAPI) -> Node:
    """Build the public reference of an app.

    Args:
        app: The app serving every domain.

    Returns:
        An OpenAPI document of the public routes only.

    Raises:
        UndescribedError: A route is neither described nor named as internal, a described one
            is not served, or a field has no description.
    """
    full = cast("Node", app.openapi())
    routes = {
        (method, path): _node(route)
        for path, methods in _node(full["paths"]).items()
        for method, route in _node(methods).items()
    }
    unknown = routes.keys() ^ (OPERATIONS.keys() | INTERNAL)
    if unknown:
        message = f"the reference and the app disagree about {sorted(unknown)}"
        raise UndescribedError(message)
    components = _Components(source=_node(_node(full["components"])["schemas"]))
    paths: Node = {}
    for (method, path), described in OPERATIONS.items():
        _node(paths.setdefault(path, {}))[method] = _operation(routes[method, path], described, components)
    _describe_stored_events(paths, components)
    return {
        "openapi": full["openapi"],
        "info": {"title": "Waxtrail API", "version": "v1"},
        "servers": [{"url": SERVER}],
        "paths": paths,
        "components": {
            "schemas": dict(sorted(components.used.items())),
            "securitySchemes": {
                SECURITY_SCHEME: {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Send an API key or a workload's token as `Authorization: Bearer <key>`.",
                }
            },
        },
    }


def render() -> str:
    """Render the reference exactly as the committed file holds it.

    Returns:
        The JSON text, ending in a newline.
    """
    return json.dumps(document(build_app()), indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    """Write the reference to `TARGET`."""
    TARGET.write_text(render(), encoding="utf-8")


if __name__ == "__main__":
    main()
