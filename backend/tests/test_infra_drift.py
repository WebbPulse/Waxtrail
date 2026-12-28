"""The Terraform for the event table matches the keys, indexes and items the code writes.

`terraform test` overrides `module.dynamodb` and cannot see the Python side, so the blocks
are read straight out of `infra/` instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.e2e.isolation import fastapi_routes
from webbpulse.identity.users import USERS_TABLE_SPEC
from webbpulse.ratelimit import FAILED_CLOSED_METRIC, FAILED_OPEN_METRIC

from waxtrail.db import DIRECTORY_TABLE_SPEC, MAIN_TABLE, MEMBERS_TABLE_SPEC
from waxtrail.domains.events.router import rate_limiter
from waxtrail.domains.events.store import DIRTY_PREFIX, StreamHead, dirty_item, stream_pk
from waxtrail.domains.events.verify_runs_router import verify_run_limiter
from waxtrail.domains.exports.router import export_limiter
from waxtrail.domains.workloads.router import token_limiter
from waxtrail.wiring import build_app

if TYPE_CHECKING:
    from webbpulse.dynamodb import TableSpec

INFRA: Final = Path(__file__).resolve().parents[2] / "infra"

DYNAMODB_TF: Final = INFRA / "dynamodb.tf"

CHECKPOINTS_TF: Final = INFRA / "checkpoints.tf"

IDENTITY_TF: Final = INFRA / "identity.tf"
IDENTITY_EMAIL_TF: Final = INFRA / "identity_email.tf"

ADDRESS_CHANGE: Final = {"POST /v1/identity/email/change", "POST /v1/identity/email/change/confirm"}
"""Routes the issuer serves wherever it can send mail, but which no console page offers yet."""

ISSUER_HEALTH: Final = "GET /v1/identity/health"
"""The issuer's own health route, which nothing calls because `GET /health` covers the function."""

_STRING: Final = re.compile(r'"([^"]*)"')


@dataclass(frozen=True, slots=True)
class TerraformIndex:
    """One `global_secondary_indexes` entry as written in Terraform.

    Attributes:
        name: The index name.
        hash_key: The index partition key.
        range_key: The index sort key, or None.
        projection: The projection type.
        non_key_attributes: The attributes an `INCLUDE` projection copies.
    """

    name: str
    hash_key: str
    range_key: str | None
    projection: str
    non_key_attributes: tuple[str, ...]


def _balanced(text: str, start: int, opening: str, closing: str) -> str:
    """Return the bracketed span that opens at `start`, brackets included.

    Args:
        text: The HCL source.
        start: The index of the opening bracket.
        opening: The opening bracket.
        closing: The matching closing bracket.

    Returns:
        The span from the opening bracket to its match.

    Raises:
        ValueError: When the bracket never closes.
    """
    depth = 0
    for index in range(start, len(text)):
        if text[index] == opening:
            depth += 1
        elif text[index] == closing:
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    msg = f"unbalanced {opening} at {start}"
    raise ValueError(msg)


def _block(text: str, header: str, opening: str, closing: str) -> str:
    """Find a `header = {` or `header = [` block and return its bracketed body.

    Args:
        text: The HCL source to search.
        header: The attribute name before ` = `.
        opening: The bracket that opens its value.
        closing: The bracket that closes it.

    Returns:
        The block.

    Raises:
        ValueError: When the block is absent.
    """
    match = re.search(rf"(?m)^\s*{re.escape(header)}\s*=\s*{re.escape(opening)}", text)
    if match is None:
        msg = f"no {header} block"
        raise ValueError(msg)
    return _balanced(text, match.end() - 1, opening, closing)


def _field(block: str, name: str) -> str | None:
    """Read one string attribute of a block.

    Args:
        block: The block's source.
        name: The attribute name.

    Returns:
        Its value, or None when the block does not set it.
    """
    match = re.search(rf'(?m)^\s*{re.escape(name)}\s*=\s*"([^"]*)"', block)
    return None if match is None else match.group(1)


def _indexes(listing: str) -> list[TerraformIndex]:
    """Read every index of a `global_secondary_indexes` list.

    Args:
        listing: The list's source, brackets included.

    Returns:
        The indexes in the order they are written.
    """
    indexes: list[TerraformIndex] = []
    position = listing.find("{")
    while position != -1:
        entry = _balanced(listing, position, "{", "}")
        name = _field(entry, "name")
        hash_key = _field(entry, "hash_key")
        projection = _field(entry, "projection_type")
        assert name is not None
        assert hash_key is not None
        assert projection is not None
        non_key = re.search(r"non_key_attributes\s*=\s*\[", entry)
        attributes = () if non_key is None else tuple(_STRING.findall(_balanced(entry, non_key.end() - 1, "[", "]")))
        indexes.append(TerraformIndex(name, hash_key, _field(entry, "range_key"), projection, attributes))
        position = listing.find("{", position + len(entry))
    return indexes


@pytest.fixture(scope="module")
def main_table() -> str:
    """Read the `main` table block out of `infra/dynamodb.tf`.

    Returns:
        The block's source.
    """
    return _block(DYNAMODB_TF.read_text(), MAIN_TABLE.logical_name, "{", "}")


@pytest.fixture(scope="module")
def main_table_indexes() -> str:
    """Read the `main_table_global_secondary_indexes` local out of `infra/dynamodb.tf`.

    Returns:
        The list's source, brackets included.
    """
    return _block(DYNAMODB_TF.read_text(), "main_table_global_secondary_indexes", "[", "]")


def test_the_main_table_reads_its_indexes_from_the_local(main_table: str) -> None:
    """The `main` table takes its indexes from the local `terraform test` asserts."""
    assert re.search(
        r"(?m)^\s*global_secondary_indexes\s*=\s*local\.main_table_global_secondary_indexes\s*$", main_table
    )


def test_every_key_attribute_is_declared_with_its_type(main_table: str) -> None:
    """Terraform declares exactly the table and index key attributes the spec uses, with the same types."""
    declared = set(re.findall(r'\{\s*name\s*=\s*"([^"]+)"\s*,\s*type\s*=\s*"([SNB])"\s*\}', main_table))
    keys = [MAIN_TABLE.partition_key, *([MAIN_TABLE.sort_key] if MAIN_TABLE.sort_key else [])]
    for index in MAIN_TABLE.gsis:
        keys.extend([index.hash_key, *([index.range_key] if index.range_key else [])])

    assert declared == {(key.name, key.type) for key in keys}


def test_every_index_matches_the_spec(main_table_indexes: str) -> None:
    """Each index has the spec's name, keys and projection, and Terraform has no extra index."""
    expected = [
        TerraformIndex(
            index.name,
            index.hash_key.name,
            None if index.range_key is None else index.range_key.name,
            index.projection,
            index.non_key_attributes,
        )
        for index in MAIN_TABLE.gsis
    ]

    assert sorted(_indexes(main_table_indexes), key=lambda index: index.name) == sorted(
        expected, key=lambda index: index.name
    )


def test_the_table_keys_and_ttl_match_the_spec(main_table: str) -> None:
    """The table's own keys and TTL attribute are the spec's."""
    sort_key = MAIN_TABLE.sort_key
    head = main_table.split("global_secondary_indexes", maxsplit=1)[0]

    assert _field(head, "hash_key") == MAIN_TABLE.partition_key.name
    assert _field(head, "range_key") == (None if sort_key is None else sort_key.name)
    assert _field(head, "ttl_attribute") == MAIN_TABLE.ttl_attribute


@pytest.mark.parametrize("spec", [DIRECTORY_TABLE_SPEC, MEMBERS_TABLE_SPEC], ids=lambda spec: spec.logical_name)
def test_the_membership_tables_match_their_specs(spec: TableSpec) -> None:
    """The tables a session's tenant and role are read from have the shared package's keys."""
    block = _block(DYNAMODB_TF.read_text(), spec.logical_name, "{", "}")

    assert spec.sort_key is not None
    assert _field(block, "hash_key") == spec.partition_key.name
    assert _field(block, "range_key") == spec.sort_key.name
    assert _field(block, "ttl_attribute") == spec.ttl_attribute


def test_the_users_table_matches_the_issuers_spec() -> None:
    """The users table has the key and the email index the issuer looks people up by."""
    users = _block(IDENTITY_TF.read_text(), USERS_TABLE_SPEC.logical_name, "{", "}")
    head, indexes = users.split("global_secondary_indexes", maxsplit=1)
    (index,) = USERS_TABLE_SPEC.gsis

    assert _field(head, "hash_key") == USERS_TABLE_SPEC.partition_key.name
    assert re.findall(r'name\s*=\s*"([^"]+)",\s*hash_key\s*=\s*"([^"]+)"', indexes) == [
        (index.name, index.hash_key.name)
    ]


@pytest.mark.usefixtures("aws_credentials")
def test_the_gateway_routes_every_sign_in_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each environment routes exactly what its issuer serves, so nothing answers 404 at the gateway."""
    text = IDENTITY_TF.read_text()
    public = set(_STRING.findall(_block(text, "identity_public_routes", "[", "]")))
    staging_only = set(_STRING.findall(_block(text, "identity_ephemeral_user_routes", "[", "]")))
    mailed = set(_STRING.findall(_block(IDENTITY_EMAIL_TF.read_text(), "identity_email_routes", "[", "]")))

    def served() -> set[str]:
        """List the sign-in routes the app serves.

        Returns:
            The routes, each as its API Gateway route key.
        """
        return {f"{method} {path}" for method, path in fastapi_routes(build_app()) if path.startswith("/v1/identity/")}

    production = served()
    monkeypatch.setenv("IDENTITY_EPHEMERAL_USERS_ENABLED", "true")
    staging = served()
    monkeypatch.setenv("IDENTITY_EMAIL_FROM", "Waxtrail <no-reply@staging.waxtrail.dev>")
    with_mail = served()

    assert production - {ISSUER_HEALTH} == public
    assert staging - production - {"POST /v1/identity/e2e/users/sweep"} >= staging_only
    assert with_mail - staging - ADDRESS_CHANGE == mailed


def test_the_checkpoint_role_may_delete_exactly_dirty_marks() -> None:
    """The checkpoint role's DeleteItem LeadingKeys pattern matches dirty marks, not streams or idempotency keys."""
    patterns = _STRING.findall(_block(CHECKPOINTS_TF.read_text(), "dirty_mark_key_patterns", "[", "]"))
    head = StreamHead(seq=1, hash="0" * 64)
    mark = str(dirty_item("t_a", "ws_1", head, "2026-12-09T00:00:00Z")["PK"])
    others = [stream_pk("t_a", "ws_1"), "I#t_a#ws_1#key"]

    assert patterns == [f"{DIRTY_PREFIX}*"]
    assert mark.startswith(DIRTY_PREFIX)
    assert not any(key.startswith(DIRTY_PREFIX) for key in others)


def _tfvar(environment: str, name: str) -> str:
    """Read one top-level assignment from an environment's tfvars file.

    Args:
        environment: The tfvars file's name under infra/env, without its extension.
        name: The variable to read.

    Returns:
        The assigned value, as written.

    Raises:
        AssertionError: If the file does not assign the variable.
    """
    text = (INFRA / "env" / f"{environment}.tfvars").read_text()
    found = re.search(rf"^{name}\s*=\s*(\S+)\s*$", text, re.MULTILINE)
    assert found is not None, f"{environment}.tfvars does not set {name}"
    return found.group(1)


def test_production_checkpoints_outlive_a_year_of_history() -> None:
    """Production anchors stay locked for at least a year, so old history cannot be rewritten."""
    assert int(_tfvar("production", "checkpoint_retention_days")) >= 365


def test_every_rate_limiter_has_an_alarm_on_the_metric_it_emits() -> None:
    """Each limiter's failures alarm under its namespace, open or closed as the code decides."""
    source = (INFRA / "lambda_api.tf").read_text(encoding="utf-8")
    start = source.index("rate_limit_failure_metrics = {")
    block = _balanced(source, source.index("{", start), "{", "}")
    alarmed = dict(re.findall(r'([\w-]+)\s*=\s*"(\w+)"', block))
    limiters = [rate_limiter(), export_limiter(), verify_run_limiter(), token_limiter()]

    assert alarmed == {
        limiter.namespace: FAILED_OPEN_METRIC if limiter.on_error == "open" else FAILED_CLOSED_METRIC
        for limiter in limiters
    }
    assert [name for name, metric in alarmed.items() if metric == FAILED_OPEN_METRIC] == ["ingest"]
