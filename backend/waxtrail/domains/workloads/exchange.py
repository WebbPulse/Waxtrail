"""Check that a caller is the workload an identity trusts.

`webbpulse.identity.workload` proves who is calling. This module decides whether that is who
the tenant registered. The proof is a credential, so it is never logged or put in an error.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Final

from webbpulse.identity.workload import AwsWorkloadVerifier, OidcWorkloadVerifier, WorkloadIdentityUnavailable

from waxtrail.domains.workloads.store import AwsRole, OidcSubject
from waxtrail.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import Mapping

    from waxtrail.domains.workloads.store import WorkloadIdentity

STS_REGIONS: Final = ("us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1", "ap-southeast-2")
"""The regions whose STS endpoint a workload may sign for, whichever region it runs in."""


class NotRegisteredError(Exception):
    """The caller proved who it is, and that is not who the identity trusts."""


@lru_cache(maxsize=1)
def aws_verifier() -> AwsWorkloadVerifier | None:
    """Return the process-wide AWS verifier, a dependency tests can override.

    Returns:
        The verifier for this deployment's audience, or None when it names none and so
        cannot tell whom an AWS proof was signed for.
    """
    audience = get_settings().workload_audience
    return None if audience is None else AwsWorkloadVerifier(audience=audience, regions=STS_REGIONS)


@lru_cache(maxsize=1)
def oidc_verifier() -> OidcWorkloadVerifier:
    """Return the process-wide OIDC verifier, which caches each issuer's keys.

    Returns:
        The verifier.
    """
    return OidcWorkloadVerifier()


def prove_aws(verifier: AwsWorkloadVerifier | None, identity: WorkloadIdentity, headers: Mapping[str, str]) -> None:
    """Check a signed STS request against an identity.

    Args:
        verifier: The AWS verifier, or None where no audience is configured.
        identity: The identity the caller named.
        headers: The signed request's headers.

    Raises:
        NotRegisteredError: The identity trusts another role, or no role at all.
        WorkloadIdentityRejected: The proof is bad.
        WorkloadIdentityUnavailable: STS could not be asked, or no audience is configured.
    """
    if verifier is None:
        msg = "WORKLOAD_AUDIENCE is not set, so AWS proofs cannot be checked"
        raise WorkloadIdentityUnavailable(msg)
    if not isinstance(identity.trust, AwsRole) or not verifier.verify(headers).has_role(identity.trust.role_arn):
        raise NotRegisteredError


def prove_oidc(verifier: OidcWorkloadVerifier, identity: WorkloadIdentity, token: str) -> None:
    """Check an OIDC token against an identity.

    Args:
        verifier: The OIDC verifier.
        identity: The identity the caller named.
        token: The JWT.

    Raises:
        NotRegisteredError: The identity trusts no issuer, or a claim it requires differs.
        WorkloadIdentityRejected: The token is bad or is for another audience or subject.
        WorkloadIdentityUnavailable: The issuer's keys could not be fetched.
    """
    if not isinstance(identity.trust, OidcSubject):
        raise NotRegisteredError
    claims = verifier.verify(token, identity.trust.trust).claims
    if any(claims.get(name) != value for name, value in identity.trust.claims.items()):
        raise NotRegisteredError
