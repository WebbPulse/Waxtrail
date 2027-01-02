"""Waxtrail's domain registry and the builder every composition root goes through.

The descriptor, the builder and the entrypoint pair come from `webbpulse.composition`.
What stays here is the registry and the middleware Waxtrail adds to every app.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse import composition
from webbpulse.http import TrailingSlashMiddleware

from waxtrail.settings import Settings, get_settings
from waxtrail.version import VERSION

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi import APIRouter, FastAPI

SERVICE_NAME_TEMPLATE: Final = "waxtrail-{domain}"
"""Service name pattern, matching the `SERVICE_NAME` Terraform sets on the function."""


def _status_routers() -> Sequence[APIRouter]:
    """Import and return the status domain's routers.

    Returns:
        The status domain's routers.
    """
    from waxtrail.domains.status.router import router  # noqa: PLC0415

    return [router]


def _events_routers() -> Sequence[APIRouter]:
    """Import and return the events domain's routers.

    Returns:
        The events domain's routers.
    """
    from waxtrail.domains.events.facets_router import router as facets_router  # noqa: PLC0415
    from waxtrail.domains.events.proof_router import router as proof_router  # noqa: PLC0415
    from waxtrail.domains.events.query_router import router as query_router  # noqa: PLC0415
    from waxtrail.domains.events.router import router  # noqa: PLC0415
    from waxtrail.domains.events.verify_router import router as verify_router  # noqa: PLC0415
    from waxtrail.domains.events.verify_runs_router import router as verify_runs_router  # noqa: PLC0415

    return [router, query_router, facets_router, verify_router, verify_runs_router, proof_router]


def _identity_routers() -> Sequence[APIRouter]:
    """Import and return the identity domain's routers.

    Returns:
        The identity domain's routers.
    """
    from waxtrail.domains.identity.issuer import build_issuer_routers  # noqa: PLC0415
    from waxtrail.domains.identity.router import router  # noqa: PLC0415

    return [router, *build_issuer_routers(get_settings())]


def _exports_routers() -> Sequence[APIRouter]:
    """Import and return the exports domain's routers.

    Returns:
        The exports domain's routers.
    """
    from waxtrail.domains.exports.router import router  # noqa: PLC0415

    return [router]


def _api_keys_routers() -> Sequence[APIRouter]:
    """Import and return the API keys domain's routers.

    Returns:
        The API keys domain's routers.
    """
    from waxtrail.domains.api_keys.router import build_router  # noqa: PLC0415

    return [build_router()]


def _workloads_routers() -> Sequence[APIRouter]:
    """Import and return the workloads domain's routers.

    Returns:
        The workloads domain's routers.
    """
    from waxtrail.domains.workloads.router import router  # noqa: PLC0415

    return [router]


def _webhooks_routers() -> Sequence[APIRouter]:
    """Import and return the webhooks domain's routers.

    Returns:
        The webhooks domain's routers.
    """
    from waxtrail.domains.webhooks.router import router  # noqa: PLC0415

    return [router]


DOMAINS: Final = composition.DomainRegistry(
    [
        composition.Domain(
            name="status",
            title="Waxtrail status",
            load_routers=_status_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main",),
        ),
        composition.Domain(
            name="events",
            title="Waxtrail events",
            load_routers=_events_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main", "api-keys", "rate-limits", "tenant-keys"),
        ),
        composition.Domain(
            name="identity",
            title="Waxtrail identity",
            load_routers=_identity_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main", "api-keys"),
        ),
        composition.Domain(
            name="exports",
            title="Waxtrail exports",
            load_routers=_exports_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main", "api-keys", "rate-limits", "tenant-keys"),
        ),
        composition.Domain(
            name="api_keys",
            title="Waxtrail API keys",
            load_routers=_api_keys_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main", "api-keys", "tenant-keys"),
        ),
        composition.Domain(
            name="workloads",
            title="Waxtrail workload identities",
            load_routers=_workloads_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main", "api-keys", "rate-limits", "tenant-keys"),
        ),
        composition.Domain(
            name="webhooks",
            title="Waxtrail webhooks",
            load_routers=_webhooks_routers,
            service_name_template=SERVICE_NAME_TEMPLATE,
            repositories=("main", "api-keys", "tenant-keys"),
        ),
    ]
)


def _add_routing_middleware(app: FastAPI, domains: Sequence[composition.Domain]) -> None:
    """Add trailing slash handling, the outermost middleware, once every router is in.

    Args:
        app: The application being built.
        domains: The domains it serves, unused.
    """
    _ = domains
    app.add_middleware(TrailingSlashMiddleware, router=app.router)


def build_app(
    domains: Sequence[composition.Domain] | None = None,
    *,
    settings: Settings | None = None,
    title: str = "Waxtrail API",
) -> FastAPI:
    """Build one application serving the given domains, every domain by default.

    Args:
        domains: The domains to serve, or None for every registered domain.
        settings: The settings to build with, or None for the process-wide settings.
        title: The OpenAPI title.

    Returns:
        The built FastAPI application.
    """
    resolved = settings if settings is not None else get_settings()
    return composition.build_domain_app(
        list(domains) if domains is not None else list(DOMAINS.values()),
        registry=DOMAINS,
        settings=resolved,
        title=title,
        service_name="waxtrail-api",
        after_routers=[_add_routing_middleware],
        instrument=True,
        version=VERSION,
        redirect_slashes=False,
        error_envelope="detailed",
        include_health=False,
    )
