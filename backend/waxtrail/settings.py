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
    """

    dynamodb_table_prefix: str = "waxtrail-local"
    dynamodb_endpoint_url: str | None = None
    ingest_rate_limit: int = Field(default=600, ge=1)
    ingest_rate_window_seconds: int = Field(default=60, ge=1)
    tenant_kms_key_id: str | None = None
    checkpoint_bucket: str | None = None
    root_signing_key_id: str | None = None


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
