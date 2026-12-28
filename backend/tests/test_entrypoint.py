"""The Lambda entrypoint serves every domain on one application."""

from __future__ import annotations

import pytest
from webbpulse.ratelimit import RateLimitTableUnavailableError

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
        "/v1/identity/login",
        "/v1/identity/logout",
        "/v1/identity/logout-all",
        "/v1/identity/oauth/providers",
        "/v1/identity/passkeys/availability",
        "/v1/identity/password",
        "/v1/identity/refresh",
        "/v1/identity/register",
        "/v1/identity/sessions",
        "/v1/identity/sessions/revoke-others",
        "/v1/identity/sessions/{family_id}",
        "/v1/identity/step-up",
    }


def test_entrypoint_service_name() -> None:
    """Logs and traces carry the service name Terraform sets."""
    assert API.service_name == "waxtrail-api"


@pytest.mark.usefixtures("dynamodb_resource")
def test_the_deployed_function_does_not_start_without_its_rate_limit_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing table fails the deploy rather than single requests."""
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "waxtrail-test-api")

    with pytest.raises(RateLimitTableUnavailableError):
        build()


@pytest.mark.usefixtures("table")
def test_the_deployed_function_starts_with_its_rate_limit_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check passes on the table Terraform creates."""
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "waxtrail-test-api")

    assert build().title == "Waxtrail API"
