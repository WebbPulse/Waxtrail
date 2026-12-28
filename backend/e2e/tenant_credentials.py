"""The test tenants' API keys: read from SSM on staging, minted for the run on a local stack."""

from __future__ import annotations

import os
from functools import cache
from typing import TYPE_CHECKING, Final, Protocol

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr
from webbpulse.e2e.masking import mask_in_runner_log

from e2e.isolation_tenants import STAGING_SSM_PREFIX
from e2e.local_tenants import local_key_store, mint_tenant

if TYPE_CHECKING:
    from collections.abc import Mapping

    import boto3

NO_TENANTS_REASON: Final = (
    "Only staging and a local stack have test tenants: production's events can never be deleted, "
    "so nothing is seeded there."
)
"""Why the suite skips in production."""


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


@cache
def local_credential(parameter: str) -> TenantCredential:
    """Mint one local test tenant, once per process, and hide its key from the run's public log.

    Args:
        parameter: The name staging stores the tenant under, which tells the tenants apart.

    Returns:
        The credential.
    """
    _ = parameter
    tenant_id, api_key = mint_tenant(local_key_store())
    mask_in_runner_log(api_key.get_secret_value())
    return TenantCredential(tenant_id=tenant_id, api_key=api_key)


def tenant_credential(parameter: str, session: boto3.session.Session) -> TenantCredential:
    """Return a test tenant's credential, or skip where there are no test tenants.

    Args:
        parameter: One of `TENANT_PARAMETERS`.
        session: The plugin's boto3 session, used on staging only.

    Returns:
        The credential.
    """
    environment = os.environ.get("E2E_ENVIRONMENT", "").strip().lower()
    if environment == "local":
        return local_credential(parameter)
    if environment != "staging":
        pytest.skip(NO_TENANTS_REASON)
    return read_credential(session.client("ssm"), f"{STAGING_SSM_PREFIX}/{parameter}")
