"""The webhook delivery worker: attempt a queued delivery, and space out its retries.

A failed delivery goes back to the queue and is hidden for longer after each attempt. The
queue moves it to its dead letter queue once it has been received `MAX_ATTEMPTS` times.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final, Protocol

import boto3
from webbpulse.events import batch_item_failures, event_records, record_id

from waxtrail.db import repository
from waxtrail.domains.events.query import EventQuery
from waxtrail.domains.webhooks.delivery import Deliverer, DeliveryFailedError, DeliveryMessage, silence_request_log
from waxtrail.domains.webhooks.store import DestinationStore
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

RETRY_DELAYS: Final = (30, 60, 300, 900, 3600, 10_800, 21_600)
"""How many seconds to wait after each failed attempt, about ten hours in all."""

MAX_ATTEMPTS: Final = len(RETRY_DELAYS) + 1
"""How many attempts a delivery gets, which the queue's `max_receive_count` must match."""

logger = logging.getLogger(__name__)


class HidesMessages(Protocol):
    """The part of the SQS client the worker uses."""

    def change_message_visibility(
        self,
        *,
        QueueUrl: str,  # noqa: N803
        ReceiptHandle: str,  # noqa: N803
        VisibilityTimeout: int,  # noqa: N803
    ) -> object:
        """Hide a received message for a while.

        Args:
            QueueUrl: The queue.
            ReceiptHandle: The receipt of the message.
            VisibilityTimeout: For how many seconds.

        Returns:
            Nothing of use.
        """
        ...


def retry_delay(attempts: int) -> int:
    """Say how long to wait before a delivery is received again.

    Args:
        attempts: How many attempts it has had.

    Returns:
        The seconds, or 0 after the last attempt, so the queue sets it aside at once.
    """
    return RETRY_DELAYS[attempts - 1] if attempts <= len(RETRY_DELAYS) else 0


def deliver(
    event: Mapping[str, Any], deliverer: Deliverer, sqs: HidesMessages, queue_url: str
) -> dict[str, list[dict[str, str]]]:
    """Attempt each queued delivery of a batch.

    Args:
        event: The queue batch.
        deliverer: What makes the attempts.
        sqs: The SQS client.
        queue_url: The delivery queue.

    Returns:
        The messages to keep on the queue, as `ReportBatchItemFailures` expects.
    """
    failures: list[str] = []
    for record in event_records(event):
        attempts = int(record["attributes"]["ApproximateReceiveCount"])
        about: dict[str, object] = {"message_id": record_id(record), "attempt": attempts}
        try:
            message = DeliveryMessage.model_validate_json(record["body"])
            about |= message.model_dump()
            if deliverer.attempt(message) == "dropped":
                logger.info("Dropped a delivery with nothing left to send.", extra=about)
            continue
        except DeliveryFailedError as failed:
            logger.warning(
                "A destination did not accept an event.",
                extra={**about, "status": failed.status_code, "error": failed.error},
            )
        except Exception:
            logger.exception("A delivery could not be attempted.", extra=about)
        failures.append(record_id(record))
        _hide(sqs, queue_url, str(record["receiptHandle"]), attempts)
    return batch_item_failures(failures)


def _hide(sqs: HidesMessages, queue_url: str, receipt_handle: str, attempts: int) -> None:
    """Hide a failed delivery until its next attempt, or for the queue's default if that fails.

    Args:
        sqs: The SQS client.
        queue_url: The delivery queue.
        receipt_handle: The message's receipt.
        attempts: How many attempts it has had.
    """
    try:
        sqs.change_message_visibility(
            QueueUrl=queue_url, ReceiptHandle=receipt_handle, VisibilityTimeout=retry_delay(attempts)
        )
    except Exception:
        logger.exception("A failed delivery's wait could not be set.")


def handler(event: Mapping[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Attempt queued deliveries, as the worker Lambda's entrypoint.

    Args:
        event: The queue batch.
        context: The Lambda context, unused.

    Returns:
        The messages to keep on the queue.

    Raises:
        RuntimeError: When no delivery queue is configured.
    """
    _ = context
    settings = get_settings()
    if settings.webhook_queue_url is None:
        message = "WEBHOOK_QUEUE_URL must be set for the webhook delivery job."
        raise RuntimeError(message)
    silence_request_log()
    events = repository(settings)
    keyring = get_keyring()
    deliverer = Deliverer(DestinationStore(events), EventQuery(events, keyring), keyring)
    sqs = boto3.client("sqs", region_name=settings.aws_region)
    return deliver(event, deliverer, sqs, settings.webhook_queue_url)
