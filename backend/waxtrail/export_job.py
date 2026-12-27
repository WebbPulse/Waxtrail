"""The export worker: page through one export's listing into a file, then mark the job done.

The API invokes it asynchronously with a tenant and an export id. Everything else comes from
the job the API stored, so the payload cannot widen what is read. A rerun of a finished job
does nothing, and a rerun after a crash starts the file again.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from tempfile import TemporaryFile
from typing import TYPE_CHECKING, Final, Protocol

from pydantic import BaseModel
from webbpulse.tenancy import OrgShredded

from waxtrail.db import repository
from waxtrail.domains.events.query import MAX_LIMIT, EventQuery, UnreadableEventError
from waxtrail.domains.exports.formats import formatter
from waxtrail.domains.exports.router import s3_client
from waxtrail.domains.exports.store import ExportStore
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import IO

    from waxtrail.domains.exports.store import ExportError, ExportJob

MAX_FILE_BYTES: Final = 400 * 1024 * 1024
"""The largest file one export may produce, inside the function's 512 MB of scratch space."""

RESERVED_MILLISECONDS: Final = 60_000
"""How much of the function's time is kept back to upload the file and record the outcome."""

logger = logging.getLogger(__name__)


class ExportTooLargeError(RuntimeError):
    """The listing does not fit in one file or one run; the caller must narrow it."""


class Clock(Protocol):
    """The part of the Lambda context the worker reads."""

    def get_remaining_time_in_millis(self) -> int:
        """Say how long the invocation has left.

        Returns:
            The milliseconds left.
        """
        ...


class ExportInvocation(BaseModel):
    """The payload the API invokes the worker with."""

    tenant_id: str
    export_id: str


class Exporter:
    """Runs one export at a time."""

    def __init__(self, query: EventQuery, store: ExportStore, *, max_file_bytes: int = MAX_FILE_BYTES) -> None:
        """Bind the exporter to its listing and its store.

        Args:
            query: The same event query `GET /v1/events` serves.
            store: The export store.
            max_file_bytes: The largest file to produce.
        """
        self._query = query
        self._store = store
        self._max_file_bytes = max_file_bytes

    def run(self, tenant_id: str, export_id: str, clock: Clock) -> ExportJob:
        """Produce an export's file and record the outcome.

        Args:
            tenant_id: The tenant.
            export_id: The export.
            clock: The invocation's remaining time.

        Returns:
            The finished job, complete or failed for a reason the caller can act on.

        Raises:
            LookupError: When the tenant has no such export.
            Exception: Any unexpected failure, after the job is marked failed, so that
                Lambda retries it and the alarm sees it.
        """
        job = self._store.load(tenant_id, export_id)
        if job is None:
            message = f"no export {export_id}"
            raise LookupError(message)
        if job.status == "complete":
            return job
        try:
            with TemporaryFile() as file:
                events = self._write(tenant_id, job, file, clock)
                file.seek(0)
                self._store.upload(tenant_id, job, file)
        except ExportTooLargeError:
            return self._finish(tenant_id, job, error="too_large")
        except UnreadableEventError:
            return self._finish(tenant_id, job, error="unreadable_event")
        except OrgShredded:
            return self._finish(tenant_id, job, error="tenant_shredded")
        except Exception:
            self._finish(tenant_id, job, error="internal")
            raise
        return self._finish(tenant_id, job, events=events)

    def _write(self, tenant_id: str, job: ExportJob, file: IO[bytes], clock: Clock) -> int:
        """Page through the listing into the file.

        Args:
            tenant_id: The tenant.
            job: The job.
            file: Where to write.
            clock: The invocation's remaining time.

        Returns:
            How many events were written.

        Raises:
            ExportTooLargeError: When the file or the time runs out.
        """
        rendered = formatter(job.request.format)
        filters = job.request.filters()
        size = file.write(rendered.header())
        events = 0
        cursor: str | None = None
        while True:
            page = self._query.list_events(tenant_id, filters, limit=MAX_LIMIT, cursor=cursor)
            for record in page.events:
                size += file.write(rendered.record(record))
            events += len(page.events)
            if size > self._max_file_bytes:
                message = "the export is over the file size limit"
                raise ExportTooLargeError(message)
            if page.cursor is None:
                return events
            if clock.get_remaining_time_in_millis() < RESERVED_MILLISECONDS:
                message = "the export did not finish in one run"
                raise ExportTooLargeError(message)
            cursor = page.cursor

    def _finish(
        self, tenant_id: str, job: ExportJob, *, events: int | None = None, error: ExportError | None = None
    ) -> ExportJob:
        """Record a job's outcome.

        Args:
            tenant_id: The tenant.
            job: The job.
            events: How many events the file holds, for a complete export.
            error: Why the export failed, or None when it is complete.

        Returns:
            The finished job.
        """
        finished = job.model_copy(
            update={
                "status": "complete" if error is None else "failed",
                "completed_at": datetime.now(UTC),
                "events": events,
                "error": error,
            }
        )
        self._store.save(tenant_id, finished)
        return finished


def handler(event: Mapping[str, object], context: Clock) -> dict[str, object]:
    """Run one export, as the worker Lambda's entrypoint.

    Args:
        event: The payload, an `ExportInvocation`.
        context: The Lambda context.

    Returns:
        The export's id, status and event count, which land in the function's logs.

    Raises:
        RuntimeError: When no exports bucket is configured.
    """
    settings = get_settings()
    if settings.export_bucket is None:
        message = "EXPORT_BUCKET must be set for the export job."
        raise RuntimeError(message)
    invocation = ExportInvocation.model_validate(event)
    exporter = Exporter(
        EventQuery(repository(settings), get_keyring()), ExportStore(s3_client(), settings.export_bucket)
    )
    job = exporter.run(invocation.tenant_id, invocation.export_id, context)
    outcome: dict[str, object] = {"export_id": job.export_id, "status": job.status, "events": job.events}
    logger.info("export finished", extra=outcome)
    return outcome
