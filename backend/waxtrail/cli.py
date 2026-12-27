"""The Waxtrail command line, a thin client over the public API.

`python -m waxtrail.cli verify --organization ws_1 [--from-seq N] [--to-seq M]` verifies one
stream through `GET /v1/verify`, following `next_from_seq` page by page, and exits 0 when
the range is intact, 1 at the first broken link and 2 when it could not verify at all. The
API key is read from `WAXTRAIL_API_KEY` and never from an argument, so it stays out of shell
history and process listings; the base URL comes from `--url` or `WAXTRAIL_API_URL`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode, urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from typing import TextIO

EXIT_OK: Final = 0
"""The range is intact."""

EXIT_BROKEN: Final = 1
"""The chain is broken somewhere in the range."""

EXIT_ERROR: Final = 2
"""Verification could not run: bad arguments, a refused key or an unreachable API."""

API_KEY_ENV: Final = "WAXTRAIL_API_KEY"
"""The environment variable holding the API key."""

API_URL_ENV: Final = "WAXTRAIL_API_URL"
"""The environment variable holding the API's base URL, when `--url` is not given."""

TIMEOUT_SECONDS: Final = 30.0
"""How long one request may take."""

LOCAL_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})
"""Hosts plain `http` is allowed to, for a local server."""

type Fetch = Callable[[str, Mapping[str, str]], tuple[int, bytes]]
"""Sends a GET to a URL with headers and returns the status and body."""


class CliError(Exception):
    """Verification could not run; the message says why."""


@dataclass(frozen=True, slots=True)
class VerifyArgs:
    """The parsed `verify` arguments.

    Attributes:
        url: The API's base URL.
        organization: The organization whose stream is verified.
        from_seq: The first sequence.
        to_seq: The last sequence, or None for the head as of the first page.
    """

    url: str
    organization: str
    from_seq: int
    to_seq: int | None


def urllib_fetch(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
    """Send a GET with the standard library.

    Args:
        url: The full URL, already checked to be `https` or local `http`.
        headers: The request headers.

    Returns:
        The status code and the body, for error statuses too.

    Raises:
        CliError: When the API cannot be reached.
    """
    request = urllib.request.Request(url, headers=dict(headers), method="GET")  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
            return int(response.status), bytes(response.read())
    except urllib.error.HTTPError as error:
        return int(error.code), bytes(error.read())
    except (urllib.error.URLError, TimeoutError) as error:
        message = f"could not reach {url}: {error}"
        raise CliError(message) from error


def _base_url(url: str) -> str:
    """Check the API base URL and strip any trailing slash.

    Args:
        url: The base URL.

    Returns:
        The URL without a trailing slash.

    Raises:
        CliError: When it is not `https`, or plain `http` to a host other than this machine.
    """
    parts = urlsplit(url)
    if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL_HOSTS):
        return url.rstrip("/")
    message = f"the API URL must be https (or http to localhost), got {url!r}"
    raise CliError(message)


def _parser() -> argparse.ArgumentParser:
    """Build the argument parser.

    Returns:
        The parser, with one subcommand per operation.
    """
    parser = argparse.ArgumentParser(prog="waxtrail", description="Waxtrail audit log command line.")
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="Verify a stream's hash chain; exits 1 on any break.")
    verify.add_argument("--organization", required=True, help="The organization whose stream to verify.")
    verify.add_argument("--from-seq", type=int, default=1, help="The first sequence to verify (default 1).")
    verify.add_argument("--to-seq", type=int, default=None, help="The last sequence to verify (default the head).")
    verify.add_argument("--url", default=None, help=f"The API base URL (default ${API_URL_ENV}).")
    return parser


def _get_page(fetch: Fetch, url: str, api_key: str, params: Mapping[str, str]) -> dict[str, object]:
    """Fetch one verification page.

    Args:
        fetch: How to send the request.
        url: The API base URL.
        api_key: The API key.
        params: The query parameters.

    Returns:
        The decoded response body.

    Raises:
        CliError: When the API refuses the request or answers with something other than JSON.
    """
    status, body = fetch(
        f"{url}/v1/verify?{urlencode(params)}",
        {"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    if status != 200:  # noqa: PLR2004
        message = f"the API answered {status}: {body.decode(errors='replace')[:500]}"
        raise CliError(message)
    try:
        decoded: object = json.loads(body)
    except ValueError as error:
        message = "the API answered with something other than JSON"
        raise CliError(message) from error
    if not isinstance(decoded, dict):
        message = "the API answered with something other than a JSON object"
        raise CliError(message)
    return {str(name): value for name, value in decoded.items()}


def _int(page: Mapping[str, object], name: str) -> int | None:
    """Read an optional integer field of a page.

    Args:
        page: The decoded page.
        name: The field.

    Returns:
        The integer, or None when absent or not an integer.
    """
    value = page.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _describe_break(broken: object) -> str:
    """Render a broken link for the terminal.

    Args:
        broken: The page's `broken_link` object.

    Returns:
        One line naming where and why the chain breaks.
    """
    if not isinstance(broken, dict):
        return "BROKEN: the API reported a break it did not describe"
    line = f"BROKEN at seq {broken.get('seq')}: {broken.get('reason')}"
    if broken.get("event_id") is not None:
        line += f" (event {broken.get('event_id')})"
    if broken.get("expected_hash") is not None or broken.get("actual_hash") is not None:
        line += f"; expected hash {broken.get('expected_hash')}, actual {broken.get('actual_hash')}"
    return line


def run_verify(args: VerifyArgs, api_key: str, fetch: Fetch, out: TextIO) -> int:
    """Verify a range page by page until it is done or broken.

    Args:
        args: The parsed arguments.
        api_key: The API key.
        fetch: How to send each request.
        out: Where the result is written.

    Returns:
        `EXIT_OK` or `EXIT_BROKEN`.

    Raises:
        CliError: When a page cannot be fetched or does not advance.
    """
    from_seq = args.from_seq
    to_seq = args.to_seq
    checked = 0
    while True:
        params = {"organization_id": args.organization, "from_seq": str(from_seq)}
        if to_seq is not None:
            params["to_seq"] = str(to_seq)
        page = _get_page(fetch, args.url, api_key, params)
        checked += _int(page, "checked") or 0
        if page.get("ok") is not True:
            out.write(_describe_break(page.get("broken_link")) + "\n")
            return EXIT_BROKEN
        head = page.get("head")
        head_seq = _int(head, "seq") if isinstance(head, dict) else None
        if to_seq is None:
            to_seq = head_seq
        next_from = _int(page, "next_from_seq")
        if next_from is None:
            out.write(
                f"OK: {checked} events of {args.organization} verified from seq {args.from_seq} "
                f"to {page.get('to_seq')} (head {head_seq})\n"
            )
            return EXIT_OK
        if next_from <= from_seq:
            message = f"the API did not advance past seq {from_seq}"
            raise CliError(message)
        from_seq = next_from


def _verify_args(parsed: argparse.Namespace, env: Mapping[str, str]) -> tuple[VerifyArgs, str]:
    """Check the `verify` arguments and environment.

    Args:
        parsed: The parsed command line.
        env: The environment.

    Returns:
        The checked arguments and the API key.

    Raises:
        CliError: When the key or URL is missing, or the range is malformed.
    """
    api_key = env.get(API_KEY_ENV)
    if not api_key:
        message = f"set {API_KEY_ENV} to an API key holding events:read"
        raise CliError(message)
    url: str | None = parsed.url or env.get(API_URL_ENV)
    if not url:
        message = f"pass --url or set {API_URL_ENV}"
        raise CliError(message)
    from_seq: int = parsed.from_seq
    to_seq: int | None = parsed.to_seq
    if from_seq < 1 or (to_seq is not None and to_seq < from_seq):
        message = "--from-seq must be at least 1 and --to-seq at least --from-seq"
        raise CliError(message)
    organization: str = parsed.organization
    return VerifyArgs(url=_base_url(url), organization=organization, from_seq=from_seq, to_seq=to_seq), api_key


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch: Fetch = urllib_fetch,
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Run the command line.

    Args:
        argv: The arguments, without the program name; the process's by default.
        fetch: How to send requests.
        environ: The environment; the process's by default.
        out: Where results go; standard output by default.
        err: Where errors go; standard error by default.

    Returns:
        The exit code.
    """
    stdout = sys.stdout if out is None else out
    stderr = sys.stderr if err is None else err
    env = os.environ if environ is None else environ
    try:
        parsed = _parser().parse_args(argv)
    except SystemExit as exit_:
        return EXIT_OK if exit_.code == 0 else EXIT_ERROR
    try:
        args, api_key = _verify_args(parsed, env)
        return run_verify(args, api_key, fetch, stdout)
    except CliError as error:
        stderr.write(f"waxtrail: {error}\n")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
