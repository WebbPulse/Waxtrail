"""Reads the mail staging stores for the e2e mailbox, so a case can follow the links people are sent.

`infra/staging_inbound_mail.tf` accepts one mailbox, `e2e-mail@` the staging domain, and SES
stores what it receives in S3 for a day. SES also accepts any `+label` on that mailbox, so each
run addresses a label of its own and finds its messages by the `To` header.

Anyone can mail the mailbox, so a message is trusted only as far as its label and a link to the
console under test. Message bodies and the token in a link are secrets here: errors carry counts
alone, and the token is held as a `SecretStr`.
"""

from __future__ import annotations

import re
import time
from email import message_from_bytes, policy
from email.utils import getaddresses
from typing import TYPE_CHECKING, Final
from urllib.parse import parse_qs, urlsplit

from pydantic import SecretStr

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from email.message import EmailMessage

    from mypy_boto3_s3 import S3Client

STAGING_PREFIX: Final = "waxtrail-staging"
"""What every staging resource's name starts with."""

MAIL_DOMAIN: Final = "staging.waxtrail.dev"
"""The domain staging sends and receives mail on."""

MAILBOX: Final = "e2e-mail"
"""The local part SES accepts mail for, before the `+label`."""

OBJECT_PREFIX: Final = "inbound/"
"""The key prefix the receipt rule stores messages under."""

MAX_MESSAGE_BYTES: Final = 256 * 1024
"""The largest message read, far above an account email."""

DEFAULT_TIMEOUT: Final = 240.0
"""Seconds to wait for a message before giving up."""

INTERVAL: Final = 5.0
"""Seconds between listings."""

_LINK: Final = re.compile(r"https?://[^\s<>\"]+")


class MailNotReceivedError(Exception):
    """No stored message to the address held the wanted link in time."""


class AmbiguousLinkError(Exception):
    """One message held several different links to the wanted page."""


def inbound_bucket(account_id: str) -> str:
    """Name staging's mail bucket, as `infra/staging_inbound_mail.tf` names it.

    Args:
        account_id: The staging AWS account.

    Returns:
        The bucket's name.
    """
    return f"{STAGING_PREFIX}-inbound-mail-{account_id}"


def run_address(label: str) -> str:
    """Build the address one run is mailed at.

    Args:
        label: The run's own label.

    Returns:
        The address, in lower case as the issuer stores it.
    """
    return f"{MAILBOX}+{label}@{MAIL_DOMAIN}".lower()


def _addressed_to(message: EmailMessage, address: str) -> bool:
    """Tell whether a message names an address in its `To` header.

    Args:
        message: The message.
        address: The address, in lower case.

    Returns:
        True when it does.
    """
    headers = [str(value) for value in message.get_all("To", [])]
    return any(found.lower() == address for _, found in getaddresses(headers))


def link_token(message: EmailMessage, page: str) -> SecretStr | None:
    """Take the token out of a message's link to one console page.

    Args:
        message: The message.
        page: The page's full address, with no query.

    Returns:
        The token, or `None` when the message does not link to the page.

    Raises:
        AmbiguousLinkError: When it holds several links to the page with different tokens.
    """
    part = message.get_body(preferencelist=("plain",))
    text = str(part.get_content()) if part is not None else ""
    wanted = urlsplit(page)
    links = [urlsplit(link) for link in _LINK.findall(text)]
    tokens = {
        token
        for link in links
        if (link.scheme, link.netloc, link.path) == (wanted.scheme, wanted.netloc, wanted.path)
        for token in parse_qs(link.query).get("token", [])
    }
    if len(tokens) > 1:
        msg = f"Expected one link to the page, found {len(tokens)}."
        raise AmbiguousLinkError(msg)
    return SecretStr(tokens.pop()) if tokens else None


class Inbox:
    """The messages staging stored for one address, each read once.

    Attributes:
        address: The address the messages are for, in lower case.
    """

    def __init__(
        self,
        s3: S3Client,
        bucket: str,
        address: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Watch the bucket for one address.

        Args:
            s3: A boto3 S3 client.
            bucket: The mail bucket.
            address: The run's address.
            clock: Returns monotonic seconds.
            sleep: Waits for a number of seconds.
        """
        self.address = address.lower()
        self._s3 = s3
        self._bucket = bucket
        self._clock = clock
        self._sleep = sleep
        self._seen: set[str] = set()

    def wait_for_link(self, page: str, *, timeout: float = DEFAULT_TIMEOUT) -> SecretStr:
        """Poll until a message to the address links to a page.

        The bucket is listed at least once, and never again after the timeout. Messages without
        the link are passed over, so a notice that arrives first does not end the wait.

        Args:
            page: The page's full address, with no query.
            timeout: Seconds to wait.

        Returns:
            The token in the link.

        Raises:
            MailNotReceivedError: When none arrived in time.
        """
        deadline = self._clock() + timeout
        while True:
            for message in self._new_messages():
                token = link_token(message, page)
                if token is not None:
                    return token
            if self._clock() + INTERVAL > deadline:
                msg = f"No link in this run's mail after {timeout:.0f}s; {len(self._seen)} message(s) were read."
                raise MailNotReceivedError(msg)
            self._sleep(INTERVAL)

    def _new_messages(self) -> Iterator[EmailMessage]:
        """Read every message stored since the last listing.

        Yields:
            Each message to the address, skipping any larger than an account email.
        """
        for page in self._s3.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=OBJECT_PREFIX):
            for item in page.get("Contents", []):
                key = item.get("Key", "")
                if not key or key in self._seen:
                    continue
                self._seen.add(key)
                with self._s3.get_object(Bucket=self._bucket, Key=key)["Body"] as body:
                    raw = body.read(MAX_MESSAGE_BYTES + 1)
                if len(raw) > MAX_MESSAGE_BYTES:
                    continue
                message = message_from_bytes(raw, policy=policy.default)
                if _addressed_to(message, self.address):
                    yield message
