"""Reading the staging test tenants' API keys from SSM, under the e2e role."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final, Protocol

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr
from webbpulse.e2e.masking import mask_in_runner_log

from e2e.isolation_tenants import STAGING_SSM_PREFIX

if TYPE_CHECKING:
    from collections.abc import Mapping

STAGING_ONLY_REASON: Final = (
    "Only staging has isolation test tenants: production's events can never be deleted, so nothing is seeded there."
)
"""Why the suite skips anywhere but staging."""


class TenantCredential(BaseModel):
    """One test tenant's credential, as stored in SSM.

    Attributes:
        tenant_id: The tenant the key belongs to, a canonical ULID.
        api_key: The tenant's admin API key.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    tenant_id: str
    api_key: SecretStr


class SsmReader(Protocol):
    """The part of a boto3 SSM client the suite reads with."""

    def get_parameter(self, *, Name: str, WithDecryption: bool) -> Mapping[str, Mapping[str, object]]:  # noqa: N803
        """Read one parameter.

        Args:
            Name: The parameter's full name.
            WithDecryption: Whether to decrypt a SecureString.

        Returns:
            The response, whose `Parameter.Value` is the value.
        """
        ...


def ssm_prefix() -> str:
    """Return the SSM path of the test tenants' credentials, or skip outside staging.

    Returns:
        The prefix, without a trailing slash.
    """
    if os.environ.get("E2E_ENVIRONMENT", "").strip().lower() != "staging":
        pytest.skip(STAGING_ONLY_REASON)
    return STAGING_SSM_PREFIX


def read_credential(ssm: SsmReader, name: str) -> TenantCredential:
    """Read and validate one tenant's credential, and hide its key from the run's public log.

    Args:
        ssm: A boto3 SSM client.
        name: The parameter's full name.

    Returns:
        The credential.
    """
    response = ssm.get_parameter(Name=name, WithDecryption=True)
    credential = TenantCredential.model_validate_json(str(response["Parameter"]["Value"]))
    mask_in_runner_log(credential.api_key.get_secret_value())
    return credential
