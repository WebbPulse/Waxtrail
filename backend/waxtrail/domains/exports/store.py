"""Export jobs and their files in the exports bucket, always under the caller's own tenant prefix.

A job is one `status.json` object beside the file it produces, so exports need no table and a
lifecycle rule expires both together.
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import IO, TYPE_CHECKING, Final, Literal
from urllib.parse import quote

from botocore.exceptions import ClientError
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from waxtrail.domains.events.query import EventFilter
from waxtrail.domains.exports.formats import CONTENT_TYPES, ExportFormat

if TYPE_CHECKING:
    from typing import Self

    from mypy_boto3_s3 import S3Client

EXPORT_PREFIX: Final = "exports/"
"""The key prefix every export object is stored under."""

MISSING_OBJECT: Final = frozenset({"NoSuchKey", "404"})
"""The error codes S3 answers for an object that does not exist."""

type ExportState = Literal["pending", "complete", "failed"]

type ExportError = Literal["too_large", "unreadable_event", "tenant_shredded", "internal"]


class ExportRequest(BaseModel):
    """What to export: the filters `GET /v1/events` takes, and a file format.

    Attributes:
        format: The file format.
        organization_id: The organization whose events are exported.
        actor: Only events by this actor id.
        action: Only events of this action.
        target_type: Only events on targets of this type.
        target_id: Only events on this target id. Needs `target_type`.
        occurred_from: Only events that occurred at or after this time.
        occurred_before: Only events that occurred before this time.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)

    format: ExportFormat
    organization_id: str = Field(min_length=1, max_length=128, pattern=r"^[^#]+$")
    actor: str | None = Field(default=None, min_length=1, max_length=256)
    action: str | None = Field(default=None, min_length=1, max_length=128)
    target_type: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[^#]+$")
    target_id: str | None = Field(default=None, min_length=1, max_length=256)
    occurred_from: AwareDatetime | None = Field(default=None, alias="from")
    occurred_before: AwareDatetime | None = Field(default=None, alias="to")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """Refuse a target id without its type and an empty time range.

        Returns:
            The request.

        Raises:
            ValueError: When either rule is broken.
        """
        if self.target_id is not None and self.target_type is None:
            message = "target_id needs target_type."
            raise ValueError(message)
        if (
            self.occurred_from is not None
            and self.occurred_before is not None
            and self.occurred_before <= self.occurred_from
        ):
            message = "to must be after from."
            raise ValueError(message)
        return self

    def filters(self) -> EventFilter:
        """Return the event query's filters.

        Returns:
            The filters.
        """
        return EventFilter(
            organization_id=self.organization_id,
            actor_id=self.actor,
            action=self.action,
            target_type=self.target_type,
            target_id=self.target_id,
            occurred_from=self.occurred_from,
            occurred_before=self.occurred_before,
        )


class ExportJob(BaseModel):
    """One export's state."""

    export_id: str
    status: ExportState = "pending"
    request: ExportRequest
    created_at: datetime
    completed_at: datetime | None = None
    events: int | None = None
    error: ExportError | None = None


class ExportStore:
    """Reads and writes export jobs and files."""

    def __init__(self, s3: S3Client, bucket: str) -> None:
        """Bind the store to its bucket.

        Args:
            s3: The S3 client.
            bucket: The exports bucket.
        """
        self._s3 = s3
        self._bucket = bucket

    @staticmethod
    def _key(tenant_id: str, export_id: str, name: str) -> str:
        """Build an object key under a tenant's own prefix.

        Args:
            tenant_id: The tenant, percent-encoded so an id holding a slash stays one segment.
            export_id: The export.
            name: The object's name.

        Returns:
            `exports/<tenant>/<export>/<name>`.
        """
        return f"{EXPORT_PREFIX}{quote(tenant_id, safe='')}/{quote(export_id, safe='')}/{name}"

    def save(self, tenant_id: str, job: ExportJob) -> None:
        """Write a job's state.

        Args:
            tenant_id: The tenant.
            job: The job.
        """
        self._s3.put_object(
            Bucket=self._bucket,
            Key=self._key(tenant_id, job.export_id, "status.json"),
            Body=job.model_dump_json().encode(),
            ContentType="application/json",
        )

    def load(self, tenant_id: str, export_id: str) -> ExportJob | None:
        """Read one of a tenant's jobs.

        Args:
            tenant_id: The tenant.
            export_id: The export.

        Returns:
            The job, or None when this tenant has no such export.
        """
        try:
            answer = self._s3.get_object(Bucket=self._bucket, Key=self._key(tenant_id, export_id, "status.json"))
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in MISSING_OBJECT:
                return None
            raise
        return ExportJob.model_validate_json(answer["Body"].read())

    def upload(self, tenant_id: str, job: ExportJob, content: IO[bytes]) -> None:
        """Store an export's file.

        Args:
            tenant_id: The tenant.
            job: The job.
            content: The file, positioned at its start.
        """
        self._s3.upload_fileobj(
            content,
            self._bucket,
            self._file_key(tenant_id, job),
            ExtraArgs={"ContentType": CONTENT_TYPES[job.request.format]},
        )

    def download_url(self, tenant_id: str, job: ExportJob, *, expires_in: int) -> str:
        """Presign a download of an export's file.

        Args:
            tenant_id: The tenant.
            job: The completed job.
            expires_in: How many seconds the URL works for.

        Returns:
            The URL.
        """
        return self._s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket,
                "Key": self._file_key(tenant_id, job),
                "ResponseContentDisposition": f'attachment; filename="{job.export_id}.{job.request.format}"',
            },
            ExpiresIn=expires_in,
        )

    def _file_key(self, tenant_id: str, job: ExportJob) -> str:
        """Build the key of an export's file.

        Args:
            tenant_id: The tenant.
            job: The job.

        Returns:
            The key.
        """
        return self._key(tenant_id, job.export_id, f"events.{job.request.format}")
