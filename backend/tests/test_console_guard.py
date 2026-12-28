"""The console browser's write guard, registered through Playwright's own handler wrapping."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

import pytest
from playwright._impl._impl_to_api_mapping import ImplToApiMapping

from e2e.console_page import API_PREFIX, STAGING_CONSOLE_ORIGIN, console_origin, refuse_writes

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.sync_api import BrowserContext


@dataclass(frozen=True)
class SentRequest:
    """The parts of a request the guard reads.

    Attributes:
        method: The HTTP method.
        url: The request URL.
    """

    method: str
    url: str


@dataclass
class RecordedRoute:
    """A route that remembers what the guard did with it.

    Attributes:
        request: The intercepted request.
        outcomes: What the guard did, in order.
    """

    request: SentRequest
    outcomes: list[str] = field(default_factory=list)

    def continue_(self) -> None:
        """Record that the request was let through."""
        self.outcomes.append("continued")

    def abort(self, error_code: str) -> None:
        """Record that the request was refused.

        Args:
            error_code: The reason given to the page.
        """
        self.outcomes.append(error_code)


class WrappingContext:
    """A browser context that wraps what it is given exactly as Playwright's sync API does."""

    def __init__(self) -> None:
        """Start with nothing registered."""
        self._mapping = ImplToApiMapping()
        self._routes: list[tuple[Callable[..., object], Callable[..., object]]] = []

    def route(self, url: Callable[..., object], handler: Callable[..., object]) -> None:
        """Register a matcher and its handler.

        Args:
            url: Decides whether a URL is intercepted.
            handler: Handles an intercepted request.
        """
        self._routes.append((self._mapping.wrap_handler(url), self._mapping.wrap_handler(handler)))

    def send(self, method: str, url: str) -> list[str]:
        """Send one request through the registered routes.

        Args:
            method: The HTTP method.
            url: The request URL.

        Returns:
            What the handlers did with it, empty when none intercepted it.
        """
        route = RecordedRoute(SentRequest(method, url))
        for matches, handle in self._routes:
            if matches(url):
                handle(route)
        return route.outcomes


@pytest.mark.parametrize(
    ("method", "url", "outcomes"),
    [
        ("GET", f"{API_PREFIX}events", ["continued"]),
        ("POST", f"{API_PREFIX}events", ["blockedbyclient"]),
        ("DELETE", f"{API_PREFIX}api-keys/key", ["blockedbyclient"]),
        ("POST", "https://elsewhere.example/v1/events", []),
    ],
)
def test_the_console_browser_reads_the_api_and_never_writes(method: str, url: str, outcomes: list[str]) -> None:
    """A read passes, a write is aborted, and another origin is left alone."""
    context = WrappingContext()
    refuse_writes(cast("BrowserContext", context))
    assert context.send(method, url) == outcomes


@pytest.mark.parametrize(
    ("url", "outcomes"),
    [
        (f"{API_PREFIX}identity/register", []),
        (f"{API_PREFIX}events", ["blockedbyclient"]),
        (f"{API_PREFIX}api-keys", ["blockedbyclient"]),
        (f"{API_PREFIX}identity-lookalike", ["blockedbyclient"]),
    ],
)
def test_an_account_case_writes_to_the_identity_routes_only(url: str, outcomes: list[str]) -> None:
    """Managing an account is let through; events and keys stay read-only."""
    context = WrappingContext()
    refuse_writes(cast("BrowserContext", context), allow_account=True)
    assert context.send("POST", url) == outcomes


@pytest.mark.parametrize(
    ("environment", "origin"),
    [
        ({}, STAGING_CONSOLE_ORIGIN),
        ({"E2E_WEB_BASE_URL": ""}, STAGING_CONSOLE_ORIGIN),
        ({"E2E_WEB_BASE_URL": "http://127.0.0.1:5173/"}, "http://127.0.0.1:5173"),
    ],
)
def test_the_guard_follows_the_console_under_test(environment: dict[str, str], origin: str) -> None:
    """The run's own web address decides which origin is guarded, and staging is the default."""
    assert console_origin(environment) == origin
