"""The Lambda entrypoint serves every domain on one application."""

from __future__ import annotations

from waxtrail.lambda_api import API, build


def test_entrypoint_builds_every_route() -> None:
    """The deployed build carries every public route."""
    paths = set(build().openapi()["paths"])

    assert paths == {
        "/",
        "/health",
        "/v1/events",
        "/v1/events/{seq}",
        "/v1/facets",
        "/v1/me",
        "/v1/auth/token",
        "/v1/workload-identities",
        "/v1/workload-identities/{identity_id}",
        "/v1/verify",
        "/v1/verify-runs",
        "/v1/streams/{organization_id}/proof",
        "/v1/exports",
        "/v1/exports/{export_id}",
        "/v1/api-keys",
        "/v1/api-keys/{key_id}",
        "/v1/api-keys/{key_id}/rotate",
        "/v1/webhook-destinations",
        "/v1/webhook-destinations/{destination_id}",
        "/v1/webhook-destinations/{destination_id}/rotate-secret",
    }


def test_entrypoint_service_name() -> None:
    """Logs and traces carry the service name Terraform sets."""
    assert API.service_name == "waxtrail-api"
