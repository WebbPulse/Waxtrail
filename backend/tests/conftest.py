"""Shared fixtures: a mocked AWS environment and a client over the whole surface."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from botocore.exceptions import EndpointConnectionError
from fastapi.testclient import TestClient
from webbpulse.dynamodb import create_tables
from webbpulse.identity.glue import create_identity_tables
from webbpulse.ratelimit import RateLimiter

from waxtrail.db import TABLES
from waxtrail.domains.events.facets import reset_remembered_facets
from waxtrail.domains.identity.membership import token_service
from waxtrail.domains.workloads.exchange import aws_verifier, oidc_verifier
from waxtrail.sealing import reset_keyring_cache
from waxtrail.settings import get_settings, reset_settings_cache
from waxtrail.wiring import build_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table

pytest_plugins = ["webbpulse.testing", "webbpulse.e2e.isolation"]

TEST_ENVIRONMENT = {
    "TESTING": "1",
    "DYNAMODB_TABLE_PREFIX": "waxtrail-test",
    "ENVIRONMENT": "test",
    "LOG_LEVEL": "WARNING",
}


@pytest.fixture(autouse=True)
def test_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point the settings at the test prefix and away from any local endpoint.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Yields:
        Nothing; the settings, keyring, facet and verifier caches are reset on either side of the test.
    """
    for name, value in TEST_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    for name in (
        "APP_SECRETS_ARN",
        "DYNAMODB_ENDPOINT_URL",
        "TENANT_KMS_KEY_ID",
        "CHECKPOINT_BUCKET",
        "ROOT_SIGNING_KEY_ID",
        "EXPORT_BUCKET",
        "EXPORT_FUNCTION_NAME",
        "WORKLOAD_AUDIENCE",
        "IDENTITY_ISSUER",
    ):
        monkeypatch.delenv(name, raising=False)
    reset_settings_cache()
    reset_keyring_cache()
    reset_remembered_facets()
    aws_verifier.cache_clear()
    oidc_verifier.cache_clear()
    token_service.cache_clear()
    yield
    reset_settings_cache()
    reset_keyring_cache()
    reset_remembered_facets()
    aws_verifier.cache_clear()
    oidc_verifier.cache_clear()
    token_service.cache_clear()


@pytest.fixture
def unreachable_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every count in the `rate-limits` table fails."""

    def fail(*_args: object, **_kwargs: object) -> None:
        """Fail as DynamoDB does when it cannot be reached."""
        raise EndpointConnectionError(endpoint_url="https://dynamodb.invalid")

    monkeypatch.setattr(RateLimiter, "update", fail)


@pytest.fixture
def table(dynamodb_resource: DynamoDBServiceResource) -> Table:
    """Create every table in the package's mocked AWS and return the event table.

    Args:
        dynamodb_resource: The mocked DynamoDB service resource.

    Returns:
        The event table resource.
    """
    prefix = get_settings().dynamodb_table_prefix
    create_tables(dynamodb_resource.meta.client, TABLES, prefix, wait=False, allow_aws=True)
    return dynamodb_resource.Table(TABLES[0].table_name(prefix))


@pytest.fixture
def identity_tables(dynamodb_resource: DynamoDBServiceResource) -> None:
    """Create the issuer's tables and the users table in the package's mocked AWS.

    Args:
        dynamodb_resource: The mocked DynamoDB service resource.
    """
    create_identity_tables(dynamodb_resource.meta.client, get_settings().dynamodb_table_prefix)


@pytest.fixture
def client(aws_credentials: None) -> Iterator[TestClient]:
    """Serve every domain in one process.

    Args:
        aws_credentials: The package fixture that sets fake credentials and mocks AWS.

    Yields:
        A test client over the whole surface.
    """
    _ = aws_credentials
    with TestClient(build_app()) as test_client:
        yield test_client
