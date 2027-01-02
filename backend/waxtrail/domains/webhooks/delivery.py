"""Send one event to one webhook destination, once.

The message names ids only. The event, the address and the secret are read afresh for every
attempt, so a removed destination, a rotated secret or a shredded tenant takes effect on
deliveries already queued. Logs carry ids, the status and the kind of error, never the
address, the secret, the event or what the receiver answered.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel
from webbpulse.events.webhooks import HttpxWebhookSender, RetryPolicy, WebhookDispatcher
from webbpulse.http.safe_client import safe_client
from webbpulse.tenancy import OrgShredded

from waxtrail.domains.webhooks.store import open_endpoints

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from waxtrail.domains.events.query import EventQuery
    from waxtrail.domains.webhooks.store import DestinationStore
    from waxtrail.sealing import SealingKeyring

TIMEOUT_SECONDS: Final = 10.0
"""How long a receiver has to answer, connecting included."""

EVENT_NAME: Final = "event.recorded"
"""The `X-Webhook-Event` header of every delivery."""

USER_AGENT: Final = "Waxtrail-Webhooks/1"
"""The `User-Agent` header of every delivery."""

type Outcome = Literal["delivered", "dropped"]
"""What became of a delivery that needs no other attempt."""

_LOG: Final = logging.getLogger(__name__)


class DeliveryMessage(BaseModel):
    """One queued delivery.

    Attributes:
        tenant_id: The tenant whose event it is.
        organization_id: The organization whose stream holds the event.
        seq: The event's sequence in that stream.
        destination_id: The destination to send it to.
    """

    tenant_id: str
    organization_id: str
    seq: int
    destination_id: str


class DeliveryFailedError(RuntimeError):
    """A destination did not accept an event; the delivery is due another attempt."""

    def __init__(self, status_code: int, error: str | None) -> None:
        """Keep what may be logged about the failure.

        Args:
            status_code: What the destination answered, or 0 when it did not.
            error: The kind of transport error, or None when it answered.
        """
        super().__init__(f"status {status_code}, error {error}")
        self.status_code = status_code
        self.error = error


def silence_request_log() -> None:
    """Stop `httpx` logging each request, because its line holds the whole address."""
    logging.getLogger("httpx").setLevel(logging.WARNING)


def public_client() -> httpx.Client:
    """Build a client that reaches public addresses only and follows no redirect.

    Returns:
        A client for one delivery, so nothing a receiver sets reaches another tenant's.
    """
    return safe_client(deadline_seconds=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT})


class Deliverer:
    """Makes one attempt at a queued delivery."""

    def __init__(
        self,
        destinations: DestinationStore,
        query: EventQuery,
        keyring: SealingKeyring,
        *,
        client: Callable[[], httpx.Client] = public_client,
    ) -> None:
        """Bind the deliverer to where it reads from and how it sends.

        Args:
            destinations: The destination store.
            query: The event query `GET /v1/events/{seq}` serves.
            keyring: The tenant keyring.
            client: Builds the HTTP client of one delivery.
        """
        self._destinations = destinations
        self._query = query
        self._keyring = keyring
        self._client = client

    def attempt(self, message: DeliveryMessage) -> Outcome:
        """Send an event to a destination.

        Args:
            message: Which event, and to which destination.

        Returns:
            `delivered`, or `dropped` when the destination, the event or the tenant's key is
            gone and there is nothing left to send.

        Raises:
            DeliveryFailedError: When the destination did not answer with a 2xx in time.
            UnreadableEventError: When the event fails its integrity check.
        """
        destination = self._destinations.find(message.tenant_id, message.destination_id)
        if destination is None:
            return "dropped"
        try:
            event = self._query.read_event(message.tenant_id, message.organization_id, message.seq)
            [endpoint] = open_endpoints(self._keyring, message.tenant_id, [destination])
        except OrgShredded:
            return "dropped"
        if event is None:
            return "dropped"
        with self._client() as client:
            dispatcher = WebhookDispatcher(
                HttpxWebhookSender(client=client),
                endpoint.secret,
                policy=RetryPolicy(attempts=1, timeout=TIMEOUT_SECONDS),
            )
            response = dispatcher.send(endpoint.url, event, event=EVENT_NAME).last_response
        if response is None or not response.delivered:
            raise DeliveryFailedError(*(0, None) if response is None else (response.status_code, response.error))
        _LOG.info("Delivered an event.", extra={**message.model_dump(), "status": response.status_code})
        return "delivered"
