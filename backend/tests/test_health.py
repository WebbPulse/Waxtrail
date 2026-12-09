"""The public status surface, exercised through HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING

from waxtrail.version import VERSION

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table


def test_health_reports_healthy_when_the_table_exists(client: TestClient, table: Table) -> None:
    """A reachable table answers 200 with a healthy database."""
    _ = table
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "healthy", "version": VERSION}


def test_health_answers_503_when_the_table_is_missing(
    client: TestClient, dynamodb_resource: DynamoDBServiceResource
) -> None:
    """An unreachable table answers 503 and names the database as unavailable."""
    _ = dynamodb_resource
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["database"] == "unavailable"


def test_root_names_the_service_and_version(client: TestClient) -> None:
    """The root route identifies the service."""
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"service": "waxtrail", "version": VERSION}


def test_unknown_path_is_not_found(client: TestClient) -> None:
    """A path no router declares answers 404."""
    assert client.get("/does-not-exist").status_code == 404
