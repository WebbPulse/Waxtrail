"""`waxtrail verify` against the real API through a test client: exit codes, paging and errors."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from webbpulse.identity.api_keys import API_KEYS_TABLE, DynamoApiKeyStore, mint

from waxtrail.cli import API_KEY_ENV, API_URL_ENV, EXIT_BROKEN, EXIT_ERROR, EXIT_OK, CliError, main
from waxtrail.db import repository
from waxtrail.domains.events.verify import ChainVerifier
from waxtrail.sealing import get_keyring
from waxtrail.settings import get_settings

from .tenants import TENANT_A
from .test_events_verify import app_client, events, item_at, seed, use_verifier

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table

__all__ = ["app_client"]

BASE = "https://waxtrail.test"


def read_key(tenant_id: str = TENANT_A) -> str:
    """Mint a read key and return its plaintext.

    Args:
        tenant_id: The tenant.

    Returns:
        The key.
    """
    store = DynamoApiKeyStore(repository(get_settings(), API_KEYS_TABLE))
    return mint(user_id="svc-cli", tenant_id=tenant_id, scopes=("events:read",), kind="service", store=store).plaintext


def through(client: TestClient, calls: list[str]) -> Callable[[str, Mapping[str, str]], tuple[int, bytes]]:
    """Send the CLI's requests to the test client instead of the network.

    Args:
        client: The test client.
        calls: Collects each URL requested.

    Returns:
        A fetch function.
    """

    def fetch(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        calls.append(url)
        response = client.get(url.removeprefix(BASE), headers=dict(headers))
        return response.status_code, response.content

    return fetch


def run(
    client: TestClient, *argv: str, key: str | None = None, url: str | None = BASE
) -> tuple[int, str, str, list[str]]:
    """Run `waxtrail verify` for organization `ws_1`.

    Args:
        client: The test client.
        *argv: Extra arguments.
        key: The API key, or None for none.
        url: The base URL in the environment, or None for none.

    Returns:
        The exit code, standard output, standard error and the URLs requested.
    """
    env = {name: value for name, value in ((API_KEY_ENV, key), (API_URL_ENV, url)) if value is not None}
    out, err, calls = io.StringIO(), io.StringIO(), []
    code = main(
        ["verify", "--organization", "ws_1", *argv], fetch=through(client, calls), environ=env, out=out, err=err
    )
    return code, out.getvalue(), err.getvalue(), calls


def test_an_intact_stream_exits_zero(app_client: TestClient) -> None:
    """An intact chain prints OK with how many events were checked."""
    seed(app_client, 3)

    code, out, _, _ = run(app_client, key=read_key())

    assert code == EXIT_OK
    assert out.startswith("OK: 3 events")


def test_a_broken_stream_exits_one_and_names_the_break(app_client: TestClient, table: Table) -> None:
    """A tampered event makes the command fail, naming the sequence and both hashes."""
    seed(app_client, 3)
    table.put_item(Item={**item_at(table, 2), "hash": "f" * 64})

    code, out, _, _ = run(app_client, key=read_key())

    assert code == EXIT_BROKEN
    assert out.startswith("BROKEN at seq 2")
    assert "f" * 64 in out


def test_the_command_follows_pages_to_the_end(app_client: TestClient, table: Table) -> None:
    """Each page's `next_from_seq` is requested in turn, and a break on a later page still fails."""
    seed(app_client, 5)
    use_verifier(app_client, ChainVerifier(events(), get_keyring(), None, page_size=2))

    code, out, _, calls = run(app_client, key=read_key())

    assert (code, len(calls)) == (EXIT_OK, 3)
    assert out.startswith("OK: 5 events")
    assert all("to_seq=5" in call for call in calls[1:])

    table.put_item(Item={**item_at(table, 5), "hash": "e" * 64})
    assert run(app_client, key=read_key())[0] == EXIT_BROKEN


def test_a_refused_key_is_an_error_not_a_break(app_client: TestClient) -> None:
    """A key the API refuses exits two, with the API's answer on standard error."""
    seed(app_client, 1)

    code, out, err, _ = run(app_client, key="wt_not_a_key")

    assert (code, out) == (EXIT_ERROR, "")
    assert "401" in err


def test_missing_configuration_is_an_error(app_client: TestClient) -> None:
    """No key, no URL, a plain-http remote URL or a backwards range exits two without a request."""
    assert run(app_client, key=None)[0] == EXIT_ERROR
    assert run(app_client, key="k", url=None)[0] == EXIT_ERROR
    insecure = run(app_client, key="k", url="http://waxtrail.example")
    assert (insecure[0], insecure[3]) == (EXIT_ERROR, [])
    assert run(app_client, "--from-seq", "3", "--to-seq", "2", key="k")[0] == EXIT_ERROR
    assert main(["verify"], environ={}, err=io.StringIO()) == EXIT_ERROR


def test_an_unreachable_api_is_an_error() -> None:
    """A fetch that cannot connect exits two."""

    def unreachable(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        _ = headers
        message = f"could not reach {url}"
        raise CliError(message)

    err = io.StringIO()
    code = main(
        ["verify", "--organization", "ws_1"],
        fetch=unreachable,
        environ={API_KEY_ENV: "k", API_URL_ENV: "http://localhost:8000"},
        err=err,
    )

    assert code == EXIT_ERROR
    assert "could not reach http://localhost:8000/v1/verify" in err.getvalue()
