"""The webhook fan-out worker: queue one delivery per new event and destination.

The event table's stream invokes it with the keys of each new event, never the event itself,
and each queued delivery holds ids alone. Its event source passes only inserted event rows,
which are checked again here. Lambda resends a batch from the first record that failed, so
the rest of the batch waits for that resend rather than being queued twice.
"""

from __future__ import annotations

import logging
import re
from itertools import batched
from typing import TYPE_CHECKING, Any, Final, Protocol

import boto3
from webbpulse.events import batch_item_failures, event_records, record_id

from waxtrail.db import repository
from waxtrail.domains.webhooks.delivery import DeliveryMessage
from waxtrail.domains.webhooks.store import DestinationStore
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

SEND_BATCH: Final = 10
"""The most messages SQS takes in one call."""

_EVENT_PK: Final = re.compile(r"^S#(?P<tenant_id>[^#]+)#(?P<organization_id>[^#]+)$")

_EVENT_SK: Final = re.compile(r"^E#(?P<seq>[0-9]{20})$")

logger = logging.getLogger(__name__)


class QueueFullError(RuntimeError):
    """SQS did not take every delivery of an event."""


class SendsBatches(Protocol):
    """The part of the SQS client the worker uses."""

    def send_message_batch(self, *, QueueUrl: str, Entries: Sequence[Any]) -> Mapping[str, Any]:  # noqa: N803
        """Queue up to ten messages.

        Args:
            QueueUrl: The queue.
            Entries: The messages.

        Returns:
            Which were taken, and which were not under `Failed`.
        """
        ...


def new_event(record: Mapping[str, Any]) -> tuple[str, str, int] | None:
    """Read which event a stream record adds.

    Args:
        record: The stream record, holding only its item's keys.

    Returns:
        The tenant, organization and sequence, or None when the record adds no event.
    """
    if record.get("eventName") != "INSERT":
        return None
    keys = record["dynamodb"]["Keys"]
    stream = _EVENT_PK.fullmatch(keys["PK"]["S"])
    entry = _EVENT_SK.fullmatch(keys["SK"]["S"])
    if stream is None or entry is None:
        return None
    return stream["tenant_id"], stream["organization_id"], int(entry["seq"])


class FanOut:
    """Queues the deliveries of one batch of new events."""

    def __init__(self, destinations: DestinationStore, sqs: SendsBatches, queue_url: str) -> None:
        """Bind the worker to its store and queue.

        Args:
            destinations: The destination store.
            sqs: The SQS client.
            queue_url: The delivery queue.
        """
        self._destinations = destinations
        self._sqs = sqs
        self._queue_url = queue_url
        self._live: dict[str, list[str]] = {}

    def queue(self, record: Mapping[str, Any]) -> int:
        """Queue one event's delivery to each of its tenant's destinations.

        The tenant is the message group, so SQS shares deliveries out between tenants and
        one tenant's backlog does not hold up another's.

        Args:
            record: The stream record.

        Returns:
            How many deliveries were queued.

        Raises:
            QueueFullError: When SQS refused some of them.
        """
        added = new_event(record)
        if added is None:
            return 0
        tenant_id, organization_id, seq = added
        if tenant_id not in self._live:
            self._live[tenant_id] = [found.destination_id for found in self._destinations.live(tenant_id)]
        for chunk in batched(self._live[tenant_id], SEND_BATCH, strict=False):
            entries = [
                {
                    "Id": str(position),
                    "MessageGroupId": tenant_id,
                    "MessageBody": DeliveryMessage(
                        tenant_id=tenant_id, organization_id=organization_id, seq=seq, destination_id=destination_id
                    ).model_dump_json(),
                }
                for position, destination_id in enumerate(chunk)
            ]
            if self._sqs.send_message_batch(QueueUrl=self._queue_url, Entries=entries).get("Failed"):
                raise QueueFullError
        return len(self._live[tenant_id])


def fan_out(event: Mapping[str, Any], worker: FanOut) -> dict[str, list[dict[str, str]]]:
    """Queue a batch's deliveries, stopping at the first record that fails.

    Args:
        event: The stream batch.
        worker: The worker.

    Returns:
        The record to resume from, if any, as `ReportBatchItemFailures` expects.
    """
    records = event_records(event)
    queued = 0
    for record in records:
        try:
            queued += worker.queue(record)
        except Exception:
            logger.exception("Queueing an event's deliveries failed.", extra={"record_id": record_id(record)})
            return batch_item_failures([record_id(record)])
    logger.info("Queued webhook deliveries.", extra={"records": len(records), "queued": queued})
    return batch_item_failures([])


def handler(event: Mapping[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Queue the deliveries of a batch of new events, as the worker Lambda's entrypoint.

    Args:
        event: The stream batch.
        context: The Lambda context, unused.

    Returns:
        The record to resume from, if any.

    Raises:
        RuntimeError: When no delivery queue is configured.
    """
    _ = context
    settings = get_settings()
    if settings.webhook_queue_url is None:
        message = "WEBHOOK_QUEUE_URL must be set for the webhook fan-out job."
        raise RuntimeError(message)
    sqs = boto3.client("sqs", region_name=settings.aws_region)
    return fan_out(event, FanOut(DestinationStore(repository(settings)), sqs, settings.webhook_queue_url))
