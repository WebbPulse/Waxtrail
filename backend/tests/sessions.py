"""Sign people in for tests, with the local issuer's signer in place of KMS."""

from __future__ import annotations

from typing import TYPE_CHECKING

from webbpulse.e2e.identity import mint
from webbpulse.identity.local_signer import LocalSigner
from webbpulse.tenancy.store import DynamoOrgDirectory

from waxtrail.db import DIRECTORY_TABLE, MEMBERS_TABLE, repository
from waxtrail.domains.identity.issuer import (
    LOCAL_AUDIENCE,
    LOCAL_ISSUER,
    LOCAL_SIGNING_KEY_ARN,
    build_identity_settings,
)
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping


def session_token(
    user_id: str,
    *,
    audience: str = LOCAL_AUDIENCE,
    issuer: str = LOCAL_ISSUER,
    seed: str | None = None,
    extra_claims: Mapping[str, object] | None = None,
) -> str:
    """Sign an access token as the local issuer does when a person signs in.

    Args:
        user_id: The person.
        audience: The audience it names.
        issuer: The issuer it names.
        seed: Another signer's seed, to forge a token, or None for the issuer's own.
        extra_claims: Claims beyond the standard ones.

    Returns:
        The token.
    """
    identity = build_identity_settings(get_settings())
    return mint(
        kms_client=LocalSigner(seed=seed or identity.local_signer_seed_value, environment=identity.environment),
        key_id=LOCAL_SIGNING_KEY_ARN,
        environment=identity.environment,
        issuer=issuer,
        audience=audience,
        subject=user_id,
        extra_claims=dict(extra_claims or {}),
    )


def directory() -> DynamoOrgDirectory:
    """Open the org directory to set up tenants and members, which no API route does.

    Returns:
        The directory over the mocked tables.
    """
    settings = get_settings()
    return DynamoOrgDirectory(repository(settings, DIRECTORY_TABLE), repository(settings, MEMBERS_TABLE))
