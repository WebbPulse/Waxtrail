"""Waxtrail's settings, on top of the shared package's base.

Nothing here is a secret, so constructing the settings reads no AWS.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from webbpulse.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Waxtrail's settings, read from the environment case-insensitively.

    Attributes:
        dynamodb_table_prefix: The prefix every physical table name starts with.
        dynamodb_endpoint_url: A DynamoDB Local endpoint, or None to reach AWS.
        ingest_rate_limit: How many ingest requests one tenant may make per window.
        ingest_rate_window_seconds: The length of the ingest rate limit window.
        tenant_kms_key_id: The environment's shared KMS key that wraps every tenant KEK,
            or None off a deployment, where KEKs are wrapped in memory instead.
        checkpoint_bucket: The Object Lock bucket checkpoints and daily roots are anchored in.
        root_signing_key_id: The asymmetric KMS key that signs each daily Merkle root.
        export_bucket: The bucket exports and their files are kept in for a day.
        export_function_name: The function that produces an export's file.
        export_rate_limit: How many exports one tenant may start per window.
        export_rate_window_seconds: The length of the export rate limit window.
        verify_run_rate_limit: How many recorded chain checks one tenant may start per window.
        verify_run_rate_window_seconds: The length of that window.
        workload_audience: The URL an AWS workload signs its proof for, so a proof meant for
            another service or environment is refused. None refuses every AWS proof.
        token_rate_limit: How many token exchanges one address may attempt per window.
        token_rate_window_seconds: The length of the token exchange rate limit window.
        export_url_seconds: How long an export's download URL works for.
        webhook_queue_url: The queue that holds each event still to be sent to a webhook
            destination, set on the two webhook workers only.
    """

    dynamodb_table_prefix: str = "waxtrail-local"
    dynamodb_endpoint_url: str | None = None
    ingest_rate_limit: int = Field(default=600, ge=1)
    ingest_rate_window_seconds: int = Field(default=60, ge=1)
    tenant_kms_key_id: str | None = None
    checkpoint_bucket: str | None = None
    root_signing_key_id: str | None = None
    export_bucket: str | None = None
    export_function_name: str | None = None
    export_rate_limit: int = Field(default=20, ge=1)
    export_rate_window_seconds: int = Field(default=3600, ge=1)
    verify_run_rate_limit: int = Field(default=60, ge=1)
    verify_run_rate_window_seconds: int = Field(default=3600, ge=1)
    workload_audience: str | None = None
    token_rate_limit: int = Field(default=60, ge=1)
    token_rate_window_seconds: int = Field(default=60, ge=1)
    export_url_seconds: int = Field(default=900, ge=1, le=3600)
    webhook_queue_url: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings, built on first use rather than at import.

    Returns:
        The cached settings instance.
    """
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached settings, for tests that change the environment."""
    get_settings.cache_clear()
