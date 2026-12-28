"""Recorded checks of a whole hash chain, kept as evidence that it was verified over time.

`GET /v1/verify` only reads, so a client may poll it. A run is the deliberate check: it walks
the stream from its first event to its head, a page per request, and its row keeps who asked,
how far it got and what it found. The row is written before the first page is read, so a run
that dies or is abandoned stays `unfinished` and is never mistaken for a pass.

A run that ends is appended to the tenant's own `waxtrail` stream before its row says so,
like the API key events, so the evidence is itself chained, sealed and checkpointed. The row
settles the result before the append, so a retry records that result rather than a new one.

The event is the permanent evidence, so the row expires after `RUN_RETENTION`. A shred cannot
seal what a row holds, so it names the credential by id alone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal

from boto3.dynamodb.conditions import Attr, Key
from pydantic import BaseModel
from webbpulse.dynamodb import ConditionFailed, new_ulid
from webbpulse.tenancy import OrgKeyMissing, OrgShredded

from waxtrail.db import TTL_ATTRIBUTE
from waxtrail.domains.api_keys.audit import SYSTEM_ORGANIZATION_ID, AuditEventRejectedError, credential_actor
from waxtrail.domains.events.schema import ValidatedEvent, validate_event
from waxtrail.domains.events.store import read_head
from waxtrail.domains.events.verify import ChainBreak, CheckpointMatch
from waxtrail.sealing import UnreadableTenantKeyError

if TYPE_CHECKING:
    from pydantic import JsonValue
    from webbpulse.dynamodb import Repository

    from waxtrail.domains.events.auth import Principal
    from waxtrail.domains.events.store import EventStore
    from waxtrail.domains.events.verify import ChainVerifier, Verification
    from waxtrail.sealing import SealingKeyring

_LOG: Final = logging.getLogger(__name__)

RUN_PREFIX: Final = "V#"
"""The partition key prefix of an organization's runs, whose sort key is the run's id."""

RUN_RETENTION: Final = timedelta(days=400)
"""How long after it started a run's row is kept, which covers a yearly audit with a month to spare."""

COMPLETED_ACTION: Final = "waxtrail.chain_verification.completed"
"""The action of the audit event an ended run leaves in the tenant's own stream."""

TARGET_TYPE: Final = "event_stream"
"""The target type of that event; its target id is the verified organization."""

STREAM_SHRANK: Final = "the stream ends before an event this run already verified"
"""The reason a run breaks when the head falls behind what an earlier page proved."""

type RunStatus = Literal["unfinished", "passed", "failed"]
"""How a run stands. `unfinished` covers one still going, one that died and one abandoned."""

type RunResult = Literal["passed", "failed"]
"""How a run ended."""


class NothingToVerifyError(Exception):
    """The organization has no events, so there is no chain to check."""


class RunNotFoundError(Exception):
    """The caller's key started no such run for this organization."""


class RunMovedError(Exception):
    """Another request continued the same run at the same time."""


class RunUnrecordedError(Exception):
    """The run ended but the tenant's audit stream was too busy to record it."""


class VerifyRun(BaseModel):
    """One recorded check of an organization's whole chain.

    Attributes:
        run_id: The run's id, a ULID, so ids sort by when runs started.
        organization_id: The organization whose stream is checked.
        status: How the run stands.
        started_at: When it was asked for.
        updated_at: When its last page was checked.
        key_id: The id of the API key or workload identity that asked.
        to_seq: The last sequence proved so far, 0 before the first page.
        checked: How many events were walked.
        head_seq: The stream's head when the last page was checked.
        checkpoint: The newest checkpoint compared against, if any.
        chain_break: Where the chain broke, if it did.
        settled: The result of a run whose last page is done but whose audit event may not be
            recorded yet, which keeps its status `unfinished`.
    """

    run_id: str
    organization_id: str
    status: RunStatus = "unfinished"
    started_at: datetime
    updated_at: datetime
    key_id: str
    to_seq: int = 0
    checked: int = 0
    head_seq: int
    checkpoint: CheckpointMatch | None = None
    chain_break: ChainBreak | None = None
    settled: RunResult | None = None


@dataclass(frozen=True, slots=True)
class RunPage:
    """One page of an organization's runs, newest first.

    Attributes:
        runs: The runs.
        next_cursor: What continues the listing, or None at its end.
    """

    runs: list[VerifyRun]
    next_cursor: str | None = None


def run_pk(tenant_id: str, organization_id: str) -> str:
    """Build the partition key of one organization's runs.

    Args:
        tenant_id: The tenant.
        organization_id: The organization.

    Returns:
        `V#<tenant>#<org>`.
    """
    return f"{RUN_PREFIX}{tenant_id}#{organization_id}"


def _after(run: VerifyRun, page: Verification, now: datetime) -> VerifyRun:
    """Work out where a run stands once one more page of it was verified.

    Args:
        run: The run before the page.
        page: The page, which starts after the run's last proved sequence.
        now: When it was verified.

    Returns:
        The run after the page, with its result settled when that was the last one.
    """
    chain_break = page.chain_break
    if chain_break is None and page.head.seq < run.to_seq:
        chain_break = ChainBreak(seq=page.head.seq + 1, reason=STREAM_SHRANK)
    settled: RunResult | None = None
    if chain_break is not None:
        settled = "failed"
    elif page.next_from_seq is None:
        settled = "passed"
    return run.model_copy(
        update={
            "settled": settled,
            "updated_at": now,
            "to_seq": page.to_seq if chain_break is None else min(page.to_seq, chain_break.seq - 1),
            "checked": run.checked + page.checked,
            "head_seq": page.head.seq,
            "checkpoint": page.checkpoint or run.checkpoint,
            "chain_break": chain_break,
        }
    )


def _completed_event(run: VerifyRun) -> ValidatedEvent:
    """Build the audit event of an ended run.

    Args:
        run: The ended run.

    Returns:
        The validated event. Its idempotency key is the run's id, so a run is recorded once.

    Raises:
        AuditEventRejectedError: When the built event does not pass wire v1 validation.
    """
    payload: dict[str, JsonValue] = {
        "run_id": run.run_id,
        "result": run.status,
        "to_seq": run.to_seq,
        "checked": run.checked,
        "checkpoint_seq": None if run.checkpoint is None else run.checkpoint.checkpoint.seq,
    }
    if run.chain_break is not None:
        payload |= {"broken_seq": run.chain_break.seq, "reason": run.chain_break.reason}
    raw: dict[str, JsonValue] = {
        "idempotency_key": f"chain_verification.completed:{run.run_id}",
        "organization_id": SYSTEM_ORGANIZATION_ID,
        "action": COMPLETED_ACTION,
        "occurred_at": run.updated_at.isoformat(),
        "actor": credential_actor(run.key_id),
        "target": {"type": TARGET_TYPE, "id": run.organization_id},
        "payload": payload,
    }
    validated = validate_event(raw, received_at=run.updated_at)
    if not isinstance(validated, ValidatedEvent):
        message = f"The event for verification run {run.run_id} failed validation: {validated}"
        raise AuditEventRejectedError(message)
    return validated


class VerifyRuns:
    """Starts, continues and lists an organization's recorded chain checks."""

    def __init__(
        self, repository: Repository, keyring: SealingKeyring, verifier: ChainVerifier, events: EventStore
    ) -> None:
        """Bind the runs to their stores.

        Args:
            repository: The repository over the event table.
            keyring: Tells whether the tenant was shredded.
            verifier: Verifies one page of a stream.
            events: Records each ended run in the tenant's own stream.
        """
        self._repo = repository
        self._keyring = keyring
        self._verifier = verifier
        self._events = events

    def start(self, principal: Principal, organization_id: str) -> VerifyRun:
        """Record a new run and verify its first page.

        Args:
            principal: The caller; its tenant is the only one verified.
            organization_id: The organization.

        Returns:
            The run, `unfinished` when the chain is longer than one page.

        Raises:
            NothingToVerifyError: When the organization has no events and no checkpoint says it had.
            OrgShredded: When the tenant was shredded.
            RunUnrecordedError: When the run ended but could not be recorded yet.
        """
        head = read_head(self._repo, principal.tenant_id, organization_id)
        if head.seq == 0 and self._verifier.verify(principal.tenant_id, organization_id).ok:
            raise NothingToVerifyError
        now = datetime.now(UTC)
        run = VerifyRun(
            run_id=new_ulid(now),
            organization_id=organization_id,
            started_at=now,
            updated_at=now,
            key_id=principal.key_id,
            head_seq=head.seq,
        )
        self._repo.put(self._item(principal.tenant_id, run), condition=Attr("PK").not_exists())
        return self._advance(principal.tenant_id, run)

    def resume(self, principal: Principal, organization_id: str, run_id: str) -> VerifyRun:
        """Verify a run's next page.

        Args:
            principal: The caller, which must hold the credential that started the run.
            organization_id: The organization.
            run_id: The run.

        Returns:
            The run, unchanged when it had already ended, so a lost answer can be asked for again.

        Raises:
            RunNotFoundError: When this credential started no such run.
            OrgShredded: When the tenant was shredded.
            RunMovedError: When another request continued it first.
            RunUnrecordedError: When the run ended but could not be recorded yet.
        """
        self._keyring.require_live(principal.tenant_id)
        item = self._repo.get({"PK": run_pk(principal.tenant_id, organization_id), "SK": run_id}, consistent=True)
        run = None if item is None else VerifyRun.model_validate(item)
        if run is None or run.key_id != principal.key_id:
            raise RunNotFoundError
        if run.status != "unfinished":
            return run
        return self._advance(principal.tenant_id, run) if run.settled is None else self._end(principal.tenant_id, run)

    def page(self, tenant_id: str, organization_id: str, *, limit: int, cursor: str | None = None) -> RunPage:
        """List an organization's runs, newest first.

        Args:
            tenant_id: The tenant, from the caller's credential.
            organization_id: The organization.
            limit: The most runs on the page.
            cursor: The `next_cursor` of the previous page.

        Returns:
            The page, empty for an organization never verified.

        Raises:
            OrgShredded: When the tenant was shredded.
        """
        try:
            self._keyring.require_live(tenant_id)
        except OrgShredded:
            raise
        except OrgKeyMissing:
            return RunPage(runs=[])
        condition = Key("PK").eq(run_pk(tenant_id, organization_id))
        if cursor is not None:
            condition &= Key("SK").lt(cursor)
        found = self._repo.query(condition, limit=limit + 1, ascending=False)
        runs = [VerifyRun.model_validate(item) for item in found.items]
        return RunPage(runs=runs[:limit], next_cursor=runs[limit - 1].run_id if len(runs) > limit else None)

    @staticmethod
    def _item(tenant_id: str, run: VerifyRun) -> dict[str, object]:
        """Render a run as its table item.

        Args:
            tenant_id: The tenant.
            run: The run.

        Returns:
            The item.
        """
        return {
            "PK": run_pk(tenant_id, run.organization_id),
            "SK": run.run_id,
            TTL_ATTRIBUTE: int((run.started_at + RUN_RETENTION).timestamp()),
            **run.model_dump(mode="json", exclude_none=True),
        }

    def _advance(self, tenant_id: str, run: VerifyRun) -> VerifyRun:
        """Verify an unfinished run's next page and store where that leaves it.

        Args:
            tenant_id: The tenant.
            run: The stored run.

        Returns:
            The run as now stored.

        Raises:
            RunMovedError: When another request continued it first.
            RunUnrecordedError: When it ended but could not be recorded, which leaves it unfinished.
        """
        page = self._verifier.verify(tenant_id, run.organization_id, from_seq=run.to_seq + 1)
        advanced = _after(run, page, datetime.now(UTC))
        try:
            self._repo.put(
                self._item(tenant_id, advanced),
                condition=Attr("status").eq("unfinished")
                & Attr("to_seq").eq(run.to_seq)
                & Attr("settled").not_exists(),
            )
        except ConditionFailed as error:
            raise RunMovedError from error
        return advanced if advanced.settled is None else self._end(tenant_id, advanced)

    def _end(self, tenant_id: str, run: VerifyRun) -> VerifyRun:
        """Record a settled run's result, then end the run with it.

        Two requests ending one run append the same event, which is stored once, and write the
        same row.

        Args:
            tenant_id: The tenant.
            run: The settled run.

        Returns:
            The run as now stored.

        Raises:
            RunUnrecordedError: When it could not be recorded, which leaves it unfinished.
        """
        ended = run.model_copy(update={"status": run.settled, "settled": None})
        self._record(tenant_id, ended)
        self._repo.put(self._item(tenant_id, ended))
        return ended

    def _record(self, tenant_id: str, run: VerifyRun) -> None:
        """Append an ended run to the tenant's own stream.

        A tenant key that cannot be read is itself what a run may have found, so it does not
        keep the finding from being stored and answered.

        Args:
            tenant_id: The tenant.
            run: The ended run.

        Raises:
            RunUnrecordedError: When the stream was too busy.
        """
        try:
            result = self._events.append_batch(tenant_id, [(0, _completed_event(run))], received_at=run.updated_at)[0]
        except UnreadableTenantKeyError:
            _LOG.exception("Verification run %s ended %s without an audit event", run.run_id, run.status)
            return
        if result.status == "stream_busy":
            raise RunUnrecordedError
