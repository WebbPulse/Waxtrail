"""Waxtrail's settings, on top of the shared package's base.

Nothing here is a secret, so constructing the settings reads no AWS.
"""

from __future__ import annotations

from functools import lru_cache

from webbpulse.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Waxtrail's settings, read from the environment case-insensitively.

    Attributes:
        dynamodb_table_prefix: The prefix every physical table name starts with.
        dynamodb_endpoint_url: A DynamoDB Local endpoint, or None to reach AWS.
    """

    dynamodb_table_prefix: str = "waxtrail-local"
    dynamodb_endpoint_url: str | None = None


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
