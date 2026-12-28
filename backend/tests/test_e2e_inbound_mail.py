"""The staging mail reader: finding a run's message in S3 and taking the token from its link."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import TYPE_CHECKING, Final

import boto3
import pytest
from moto import mock_aws

from e2e.inbound_mail import (
    MAIL_DOMAIN,
    MAILBOX,
    MAX_MESSAGE_BYTES,
    OBJECT_PREFIX,
    AmbiguousLinkError,
    Inbox,
    MailNotReceivedError,
    inbound_bucket,
    link_token,
    run_address,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_s3 import S3Client

INBOUND_TF: Final = Path(__file__).resolve().parents[2] / "infra" / "staging_inbound_mail.tf"
BUCKET: Final = "waxtrail-staging-inbound-mail-123456789012"
ADDRESS: Final = "e2e-mail+run1@staging.waxtrail.dev"
PAGE: Final = "https://app.staging.waxtrail.dev/verify-email"


@pytest.fixture
def s3() -> Iterator[S3Client]:
    """Serve an empty mail bucket from moto.

    Yields:
        The client.
    """
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


@dataclass
class FakeTime:
    """A clock that only sleeping moves.

    Attributes:
        now: The current monotonic second.
        slept: Every wait asked for.
    """

    now: float = 0.0
    slept: list[float] = field(default_factory=list)

    def clock(self) -> float:
        """Return the current second.

        Returns:
            The second.
        """
        return self.now

    def sleep(self, seconds: float) -> None:
        """Move the clock on.

        Args:
            seconds: How far.
        """
        self.slept.append(seconds)
        self.now += seconds


def mail(to: str, text: str) -> EmailMessage:
    """Build a message with a plain text and an HTML part.

    Args:
        to: The `To` header.
        text: The plain text.

    Returns:
        The message.
    """
    message = EmailMessage()
    message["From"] = "no-reply@staging.waxtrail.dev"
    message["To"] = to
    message["Subject"] = "Test"
    message.set_content(text, cte="quoted-printable")
    message.add_alternative("<p>Hello</p>", subtype="html")
    return message


def store(s3: S3Client, name: str, message: EmailMessage) -> None:
    """Store one message as the receipt rule does.

    Args:
        s3: The S3 client.
        name: The object's name under the prefix.
        message: The message.
    """
    s3.put_object(Bucket=BUCKET, Key=f"{OBJECT_PREFIX}{name}", Body=message.as_bytes())


def test_the_reader_uses_the_names_terraform_gives() -> None:
    """The bucket, prefix and mailbox are the ones the staging stack creates."""
    text = INBOUND_TF.read_text()
    found = dict(re.findall(r'^  (inbound_mail_\w+)\s*= "(.+)"$', text, re.MULTILINE))
    bucket = found["inbound_mail_bucket_name"].replace("${local.prefix}", "waxtrail-staging")

    assert bucket.replace("${data.aws_caller_identity.current.account_id}", "123456789012") == BUCKET
    assert inbound_bucket("123456789012") == BUCKET
    assert found["inbound_mail_object_prefix"] == OBJECT_PREFIX
    assert found["inbound_mail_local_part"] == MAILBOX
    assert run_address("RUN1") == f"{MAILBOX}+run1@{MAIL_DOMAIN}" == ADDRESS


def test_only_the_runs_own_link_to_the_page_is_returned(s3: S3Client) -> None:
    """Someone else's mail and the run's other mail are passed over."""
    store(s3, "a", mail("e2e-mail+other@staging.waxtrail.dev", f"{PAGE}?token=someone-elses"))
    store(s3, "b", mail(ADDRESS, "Your password was changed."))
    store(s3, "c", mail(f"Someone <{ADDRESS.upper()}>", f"Confirm: {PAGE}?token=mine%2Bplus"))

    found = Inbox(s3, BUCKET, ADDRESS).wait_for_link(PAGE, timeout=0)

    assert found.get_secret_value() == "mine+plus"
    assert "mine" not in repr(found)


def test_a_late_message_is_waited_for(s3: S3Client) -> None:
    """The bucket is listed again until the message arrives."""
    time = FakeTime()

    def deliver_on_second_wait(seconds: float) -> None:
        """Store the message during the second wait.

        Args:
            seconds: How long the reader waits.
        """
        time.sleep(seconds)
        if len(time.slept) == 2:
            store(s3, "late", mail(ADDRESS, f"{PAGE}?token=late"))

    inbox = Inbox(s3, BUCKET, ADDRESS, clock=time.clock, sleep=deliver_on_second_wait)

    assert inbox.wait_for_link(PAGE, timeout=60).get_secret_value() == "late"
    assert time.slept == [5, 5]


def test_the_wait_is_bounded_and_names_only_a_count(s3: S3Client) -> None:
    """A run that gets no mail stops in time and quotes none of what it read."""
    store(s3, "a", mail(ADDRESS, "private words"))
    time = FakeTime()

    with pytest.raises(MailNotReceivedError) as raised:
        Inbox(s3, BUCKET, ADDRESS, clock=time.clock, sleep=time.sleep).wait_for_link(PAGE, timeout=20)

    assert sum(time.slept) <= 20
    assert "1 message(s)" in str(raised.value)
    assert "private words" not in str(raised.value)


def test_an_oversized_message_is_ignored(s3: S3Client) -> None:
    """A message far larger than an account email is never parsed."""
    store(s3, "big", mail(ADDRESS, f"{PAGE}?token=big" + "\n" * MAX_MESSAGE_BYTES))

    with pytest.raises(MailNotReceivedError):
        Inbox(s3, BUCKET, ADDRESS).wait_for_link(PAGE, timeout=0)


@pytest.mark.parametrize(
    "text",
    [
        "No link here",
        PAGE,
        "https://evil.example/verify-email?token=stolen",
        "http://app.staging.waxtrail.dev/verify-email?token=stolen",
        "https://app.staging.waxtrail.dev/reset-password?token=stolen",
    ],
)
def test_a_link_anywhere_else_is_not_the_page(text: str) -> None:
    """Only the console's own page, over HTTPS, counts."""
    assert link_token(mail(ADDRESS, text), PAGE) is None


def test_two_different_links_are_refused_without_naming_either() -> None:
    """A message that could mean two tokens is refused, and the error holds neither."""
    with pytest.raises(AmbiguousLinkError) as raised:
        link_token(mail(ADDRESS, f"{PAGE}?token=first-value\n{PAGE}?token=second-value"), PAGE)

    assert "value" not in str(raised.value)
