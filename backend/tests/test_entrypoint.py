"""The Lambda entrypoint serves every domain on one application."""

from __future__ import annotations

from waxtrail.lambda_api import API, build


def test_entrypoint_builds_every_route() -> None:
    """The deployed build carries the root and health routes."""
    paths = set(build().openapi()["paths"])

    assert paths == {"/", "/health"}


def test_entrypoint_service_name() -> None:
    """Logs and traces carry the service name Terraform sets."""
    assert API.service_name == "waxtrail-api"
