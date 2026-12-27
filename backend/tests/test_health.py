"""The public status surface, exercised through HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pytest

from waxtrail.domains.status.router import running_commit
from waxtrail.version import VERSION

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import DynamoDBServiceResource, Table


COMMIT: Final = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def unstamped_build(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start every test from a build that carries no commit.

    Args:
        monkeypatch: The pytest monkeypatch fixture.

    Yields:
        Nothing; the cached commit is dropped on either side of the test.
    """
    monkeypatch.delenv("DEPLOY_COMMIT_SHA", raising=False)
    monkeypatch.delenv("LAMBDA_TASK_ROOT", raising=False)
    running_commit.cache_clear()
    yield
    running_commit.cache_clear()


def test_health_reports_healthy_when_the_table_exists(client: TestClient, table: Table) -> None:
    """A reachable table answers 200 with a healthy database."""
    _ = table
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "healthy", "version": VERSION, "commit": None}


def test_health_reports_the_commit_the_package_was_built_from(
    client: TestClient, table: Table, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The commit stamped into the Lambda zip is the one `/health` answers, which the e2e gate compares."""
    _ = table
    (tmp_path / "DEPLOY_COMMIT_SHA").write_text(f"{COMMIT}\n")
    monkeypatch.setenv("LAMBDA_TASK_ROOT", str(tmp_path))

    assert client.get("/health").json()["commit"] == COMMIT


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
