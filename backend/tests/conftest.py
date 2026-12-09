"""Shared fixtures: a mocked AWS environment and a client over the whole surface."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from webbpulse.testing import create_table

from waxtrail.db import TTL_ATTRIBUTE, table_definition
from waxtrail.settings import get_settings, reset_settings_cache
from waxtrail.wiring import build_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table

pytest_plugins = ["webbpulse.testing"]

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
        Nothing; the settings cache is reset on either side of the test.
    """
    for name, value in TEST_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    for name in ("APP_SECRETS_ARN", "DYNAMODB_ENDPOINT_URL"):
        monkeypatch.delenv(name, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def table(dynamodb_resource: DynamoDBServiceResource) -> Table:
    """Create the single table in the package's mocked AWS.

    Args:
        dynamodb_resource: The mocked DynamoDB service resource.

    Returns:
        The created table resource.
    """
    definition = table_definition(get_settings().dynamodb_table_prefix)
    return create_table(
        dynamodb_resource,
        definition["TableName"],
        ttl_attribute=TTL_ATTRIBUTE,
        request=dict(definition),
    )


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
