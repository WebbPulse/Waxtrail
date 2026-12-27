"""The status domain's router: `GET /` and `GET /health`, unprefixed and public."""

from __future__ import annotations

from functools import cache
from typing import Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from webbpulse.http import deployed_commit
from webbpulse.isolation_markers import isolation_public

from waxtrail.db import repository
from waxtrail.settings import get_settings
from waxtrail.version import VERSION

router = APIRouter()

DatabaseStatus = Literal["healthy", "unavailable"]


class RootResponse(BaseModel):
    """The service name and version."""

    service: str
    version: str


class HealthResponse(BaseModel):
    """Liveness, the state of the DynamoDB table and the deployed git commit."""

    status: Literal["healthy"]
    database: DatabaseStatus
    version: str
    commit: str | None


@cache
def running_commit() -> str | None:
    """Read the deployed git commit once per process, since it cannot change while one runs.

    Returns:
        The 40 character commit sha, or None when the build carries none.
    """
    return deployed_commit()


def database_status() -> DatabaseStatus:
    """Describe the single table and report whether it can be reached.

    Returns:
        `healthy` when the table describes as active, otherwise `unavailable`.
    """
    try:
        table_status = repository(get_settings()).table.table_status
    except (BotoCoreError, ClientError):
        return "unavailable"
    return "healthy" if table_status == "ACTIVE" else "unavailable"


@router.get("/", openapi_extra=isolation_public())
async def root() -> RootResponse:
    """Return the service name and version, for a quick reachability check.

    Returns:
        The service name and version.
    """
    return RootResponse(service="waxtrail", version=VERSION)


@router.get(
    "/health",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": HealthResponse}},
    openapi_extra=isolation_public(),
)
def health(response: Response) -> HealthResponse:
    """Report liveness, the table's state and the deployed commit, answering 503 when the table is unreachable.

    Args:
        response: The outgoing response, whose status code drops to 503 on failure.

    Returns:
        The liveness, database status, version and deployed commit.
    """
    database = database_status()
    if database != "healthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status="healthy", database=database, version=VERSION, commit=running_commit())
