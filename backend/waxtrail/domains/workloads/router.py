"""`POST /v1/auth/token` and `/v1/workload-identities`: machine access with no stored key.

A tenant admin registers an IAM role or an OIDC subject. That workload then sends the
identity's id with a fresh proof and gets a token that lasts 15 minutes and carries only the
identity's scopes. The caller names the identity, so another tenant that registers the same
role never receives this caller's token.

An identity cannot be given `org:manage`: a short-lived token that could mint API keys would
outlive itself.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Final, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from starlette.concurrency import run_in_threadpool
from webbpulse.http import client_ip
from webbpulse.identity.workload import (
    AwsWorkloadVerifier,
    OidcTrust,
    OidcWorkloadVerifier,
    WorkloadIdentityRejected,
    WorkloadIdentityUnavailable,
)
from webbpulse.messages import forbidden, rate_limited
from webbpulse.ratelimit import RateLimiter, rate_limit_headers
from webbpulse.tenancy import OrgShredded

from waxtrail.domains.events.auth import Principal, require_manage, workload_store
from waxtrail.domains.events.router import TENANT_SHREDDED, event_store
from waxtrail.domains.events.store import EventStore  # noqa: TC001
from waxtrail.domains.workloads.changes import register, remove
from waxtrail.domains.workloads.exchange import (
    NotRegisteredError,
    aws_verifier,
    oidc_verifier,
    prove_aws,
    prove_oidc,
)
from waxtrail.domains.workloads.store import (
    TOKEN_LIFETIME,
    AwsRole,
    OidcSubject,
    Trust,
    WorkloadIdentity,
    WorkloadStore,
    new_identity_id,
)
from waxtrail.settings import get_settings

_LOG: Final = logging.getLogger(__name__)

MAX_IDENTITIES: Final = 100
"""The most live identities one tenant may have."""

RATE_LIMIT_NAMESPACE: Final = "workload-token"
"""The rate limiter namespace for exchanges, counted per calling address."""

REFUSED: Final = "The proof is not valid for this identity."
"""The 401 detail of every refused exchange, the same for a bad proof as for an unknown identity.

The log says whether the proof was bad or the identity unknown, removed or trusting someone else.
"""

CLOUDFRONT_HEADER: Final = "x-amz-cf-id"
"""The header CloudFront puts on every request it sends to an origin, which a viewer cannot remove."""

NOT_DIRECT: Final = "Tokens are not issued here. Send this request to the API's own address."
"""The 403 detail of an exchange sent through the console's address."""

NO_SUCH_IDENTITY: Final = "There is no such workload identity."
"""The 404 detail, the same for another tenant's identity as for none."""

GITHUB_ISSUER: Final = "https://token.actions.githubusercontent.com"
"""GitHub Actions' issuer, whose subjects name repositories that can be renamed and reused."""

GITHUB_ID_CLAIMS: Final = frozenset({"repository_id", "repository_owner_id"})
"""The claims that name a GitHub repository or owner for good."""

RETRY_SECONDS: Final = 5
"""The `Retry-After` sent when STS or the issuer could not be asked."""

type WorkloadScope = Literal["events:read", "events:write"]
"""The scopes an identity may carry."""

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
"""An identity's label."""

RoleArn = Annotated[
    str, StringConstraints(max_length=700, pattern=r"^arn:aws:iam::[0-9]{12}:role/([!-~]+/)?[A-Za-z0-9_+=,.@-]{1,64}$")
]
"""An IAM role's ARN."""

ClaimText = Annotated[str, StringConstraints(min_length=1, max_length=500)]
"""A claim's name or value."""

router = APIRouter(prefix="/v1", tags=["workload-identities"])


class AwsTrustBody(BaseModel):
    """Trust one IAM role.

    Attributes:
        role_arn: The role's ARN.
    """

    model_config = ConfigDict(extra="forbid")

    role_arn: RoleArn


class OidcTrustBody(BaseModel):
    """Trust an OIDC issuer's tokens for a subject, where `*` matches anything, `/` and `:` included.

    Attributes:
        issuer: The issuer's URL, exactly as its tokens state it.
        audience: The audience its tokens must be for.
        subject: The subject its tokens must have.
        claims: Other claims its tokens must have. GitHub Actions needs `repository_id` or
            `repository_owner_id`.
    """

    model_config = ConfigDict(extra="forbid")

    issuer: ClaimText
    audience: ClaimText
    subject: ClaimText
    claims: dict[ClaimText, ClaimText] = Field(default_factory=dict, max_length=10)

    @model_validator(mode="after")
    def _is_a_usable_trust(self) -> Self:
        """Refuse a trust the verifier would refuse to build.

        Returns:
            The body.

        Raises:
            ValueError: The issuer, audience or subject is unusable, or a GitHub trust names
                its repository only by a name that someone else could later take.
        """
        self.trust()
        if self.issuer.startswith(GITHUB_ISSUER) and GITHUB_ID_CLAIMS.isdisjoint(self.claims):
            msg = "a GitHub trust needs a repository_id or repository_owner_id claim"
            raise ValueError(msg)
        return self

    def trust(self) -> OidcTrust:
        """Build the verifier's trust.

        Returns:
            The trust.

        Raises:
            ValueError: The issuer, audience or subject is unusable.
        """
        return OidcTrust(issuer=self.issuer, audience=self.audience, subject=self.subject)


class CreateIdentityRequest(BaseModel):
    """Register a workload by its IAM role or its OIDC subject, exactly one of the two.

    Attributes:
        name: A label to recognise the workload by.
        scopes: What its tokens may do. Your key must hold these scopes too.
        aws: The IAM role to trust.
        oidc: The OIDC subject to trust.
    """

    model_config = ConfigDict(extra="forbid")

    name: Name
    scopes: list[WorkloadScope] = Field(min_length=1, max_length=2)
    aws: AwsTrustBody | None = None
    oidc: OidcTrustBody | None = None

    @model_validator(mode="after")
    def _names_one_trust(self) -> Self:
        """Require exactly one trust.

        Returns:
            The body.

        Raises:
            ValueError: Both or neither of `aws` and `oidc` were given.
        """
        if (self.aws is None) == (self.oidc is None):
            msg = "give exactly one of aws and oidc"
            raise ValueError(msg)
        return self

    def trust(self) -> Trust:
        """Build what the workload must prove.

        Returns:
            The trust.

        Raises:
            ValueError: Neither `aws` nor `oidc` was given, which validation rules out.
        """
        if self.aws is not None:
            return AwsRole(role_arn=self.aws.role_arn)
        if self.oidc is not None:
            return OidcSubject(trust=self.oidc.trust(), claims=self.oidc.claims)
        msg = "give exactly one of aws and oidc"
        raise ValueError(msg)


class IdentityResponse(BaseModel):
    """A workload identity.

    Attributes:
        identity_id: The identity's id, which the workload sends to get a token.
        name: The identity's label.
        scopes: What its tokens may do.
        aws: The IAM role it trusts.
        oidc: The OIDC subject it trusts.
        created_at: When it was created.
        created_by: The id of the API key that created it, or `user:` and the person's id.
    """

    identity_id: str
    name: str
    scopes: list[str]
    aws: AwsTrustBody | None = None
    oidc: OidcTrustBody | None = None
    created_at: str
    created_by: str


class IdentitiesResponse(BaseModel):
    """Every live identity of the tenant, oldest first.

    Attributes:
        items: The identities.
    """

    items: list[IdentityResponse]


class AwsProofBody(BaseModel):
    """The headers of a signed STS `GetCallerIdentity` request, which the server replays.

    Attributes:
        headers: The signed request's headers.
    """

    model_config = ConfigDict(extra="forbid")

    headers: dict[str, str] = Field(min_length=1, max_length=10)


class TokenRequest(BaseModel):
    """The identity being claimed and one proof of it.

    Attributes:
        identity_id: The identity to get a token for.
        aws_sigv4: Proof for an identity that trusts an IAM role.
        oidc_jwt: Proof for an identity that trusts an OIDC subject: the issuer's token.
    """

    model_config = ConfigDict(extra="forbid")

    identity_id: Annotated[str, StringConstraints(max_length=100)]
    aws_sigv4: AwsProofBody | None = None
    oidc_jwt: Annotated[str, StringConstraints(min_length=1, max_length=16_384)] | None = None

    @model_validator(mode="after")
    def _carries_one_proof(self) -> Self:
        """Require exactly one proof.

        Returns:
            The body.

        Raises:
            ValueError: Both or neither proof was given.
        """
        if (self.aws_sigv4 is None) == (self.oidc_jwt is None):
            msg = "give exactly one of aws_sigv4 and oidc_jwt"
            raise ValueError(msg)
        return self


class TokenResponse(BaseModel):
    """A bearer token for the event routes.

    Attributes:
        access_token: The token. Send it as a bearer token, like an API key.
        token_type: Always `Bearer`.
        expires_in: How many seconds the token works for.
        scopes: What the token may do.
    """

    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105
    expires_in: int
    scopes: list[str]


def token_limiter() -> RateLimiter:
    """Return the exchange rate limiter, a dependency tests can override.

    Returns:
        The limiter over the `rate-limits` table.
    """
    settings = get_settings()
    return RateLimiter(
        namespace=RATE_LIMIT_NAMESPACE,
        prefix=settings.dynamodb_table_prefix,
        endpoint_url=settings.dynamodb_endpoint_url,
        on_error="closed",
    )


def direct_caller(request: Request) -> None:
    """Refuse an exchange that came through CloudFront, whose address many callers share.

    Exchanges are limited per calling address. Through the console's distribution that address
    is an edge's, so one caller could use up the limit of every other caller on it. Nothing
    needs that route: the console never exchanges tokens.

    Args:
        request: The request.

    Raises:
        HTTPException: 403 when CloudFront forwarded the request.
    """
    if CLOUDFRONT_HEADER in request.headers:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_DIRECT)


def limited_caller(request: Request, limiter: Annotated[RateLimiter, Depends(token_limiter)]) -> None:
    """Count an exchange against the calling address, before anything is looked up or fetched.

    Args:
        request: The request.
        limiter: The exchange rate limiter.

    Raises:
        HTTPException: 429 with `Retry-After` when the address is over its limit.
    """
    settings = get_settings()
    decision = limiter.check(
        client_ip(request),
        limit=settings.token_rate_limit,
        window_seconds=settings.token_rate_window_seconds,
    )
    if not decision.allowed:
        headers = rate_limit_headers(decision, policy_name=RATE_LIMIT_NAMESPACE)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=rate_limited(retry_after=decision.reset_after),
            headers={**headers, "Retry-After": str(decision.reset_after)},
        )


def _exchange(
    body: TokenRequest, workloads: WorkloadStore, aws: AwsWorkloadVerifier | None, oidc: OidcWorkloadVerifier
) -> TokenResponse:
    """Check a proof against the identity it claims and mint a token.

    Args:
        body: The claim and its proof.
        workloads: The identity store.
        aws: The AWS verifier, or None where no audience is configured.
        oidc: The OIDC verifier.

    Returns:
        The token.

    Raises:
        NotRegisteredError: The identity is unknown, removed or trusts someone else.
        WorkloadIdentityRejected: The proof is bad.
        WorkloadIdentityUnavailable: STS or the issuer could not be asked.
    """
    identity = workloads.find(body.identity_id)
    if identity is None:
        raise NotRegisteredError
    if body.oidc_jwt is not None:
        prove_oidc(oidc, identity, body.oidc_jwt)
    elif body.aws_sigv4 is not None:
        prove_aws(aws, identity, body.aws_sigv4.headers)
    token = workloads.issue(identity, datetime.now(UTC))
    _LOG.info(
        "Exchanged a workload identity for a token.",
        extra={"tenant_id": identity.tenant_id, "identity_id": identity.identity_id},
    )
    return TokenResponse(
        access_token=token.plaintext,
        expires_in=int(TOKEN_LIFETIME.total_seconds()),
        scopes=list(identity.scopes),
    )


@router.post(
    "/auth/token",
    dependencies=[Depends(direct_caller), Depends(limited_caller)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "description": "The proof is bad, or no such identity trusts the caller. Which one is not said."
        },
        status.HTTP_403_FORBIDDEN: {"description": "The request did not come straight to the API."},
        status.HTTP_429_TOO_MANY_REQUESTS: {"description": "Too many exchanges from this address."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The proof could not be checked. Retry it."},
    },
)
async def exchange_token(
    body: TokenRequest,
    response: Response,
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
    aws: Annotated[AwsWorkloadVerifier | None, Depends(aws_verifier)],
    oidc: Annotated[OidcWorkloadVerifier, Depends(oidc_verifier)],
) -> TokenResponse:
    """Trade a proof of identity for a 15-minute bearer token.

    Args:
        body: The identity being claimed and one proof of it.
        response: The response, marked as not to be cached.
        workloads: The identity store.
        aws: The AWS verifier, or None where no audience is configured.
        oidc: The OIDC verifier.

    Returns:
        The token, with the identity's scopes.

    Raises:
        HTTPException: 401 when the proof is bad or no such identity trusts the caller, and 503
            when the proof could not be checked.
    """
    try:
        token = await run_in_threadpool(_exchange, body, workloads, aws, oidc)
    except WorkloadIdentityRejected as error:
        _LOG.warning("Refused a workload proof.", extra={"identity_id": body.identity_id, "reason": error.reason})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=REFUSED) from None
    except NotRegisteredError:
        _LOG.warning("Refused an unregistered workload.", extra={"identity_id": body.identity_id})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=REFUSED) from None
    except WorkloadIdentityUnavailable:
        _LOG.exception("Could not check a workload proof.", extra={"identity_id": body.identity_id})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The proof could not be checked. Retry it.",
            headers={"Retry-After": str(RETRY_SECONDS)},
        ) from None
    response.headers["Cache-Control"] = "no-store"
    return token


def _described(identity: WorkloadIdentity) -> IdentityResponse:
    """Describe an identity to its tenant.

    Args:
        identity: The identity.

    Returns:
        The response body.
    """
    described = IdentityResponse(
        identity_id=identity.identity_id,
        name=identity.name,
        scopes=list(identity.scopes),
        created_at=identity.created_at,
        created_by=identity.created_by,
    )
    if isinstance(identity.trust, AwsRole):
        described.aws = AwsTrustBody(role_arn=identity.trust.role_arn)
    else:
        trust = identity.trust.trust
        described.oidc = OidcTrustBody(
            issuer=trust.issuer, audience=trust.audience, subject=trust.subject, claims=dict(identity.trust.claims)
        )
    return described


def _create(
    body: CreateIdentityRequest, principal: Principal, workloads: WorkloadStore, events: EventStore
) -> WorkloadIdentity:
    """Register an identity in the caller's tenant.

    Args:
        body: The workload to trust.
        principal: The admin key.
        workloads: The identity store.
        events: The event store.

    Returns:
        The identity.

    Raises:
        HTTPException: 409 when the tenant has as many identities as it may.
    """
    if len(workloads.live(principal.tenant_id)) >= MAX_IDENTITIES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A tenant may have at most {MAX_IDENTITIES} workload identities.",
        )
    identity = WorkloadIdentity(
        identity_id=new_identity_id(principal.tenant_id),
        tenant_id=principal.tenant_id,
        name=body.name,
        scopes=tuple(sorted(set(body.scopes))),
        trust=body.trust(),
        created_at=datetime.now(UTC).isoformat(),
        created_by=principal.key_id,
    )
    register(workloads, events, identity)
    return identity


@router.post(
    "/workload-identities",
    status_code=status.HTTP_201_CREATED,
    response_model_exclude_none=True,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage` or a scope it tried to grant."},
        status.HTTP_409_CONFLICT: {"description": "The tenant has as many identities as it may."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The change could not be recorded. Retry it."},
    },
)
async def create_identity(
    body: CreateIdentityRequest,
    principal: Annotated[Principal, Depends(require_manage)],
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
    events: Annotated[EventStore, Depends(event_store)],
) -> IdentityResponse:
    """Trust an IAM role or an OIDC subject to act for the caller's tenant.

    Args:
        body: The workload to trust and the scopes its tokens carry.
        principal: The caller, holding `org:manage`.
        workloads: The identity store.
        events: The event store the change is recorded in.

    Returns:
        The identity.

    Raises:
        HTTPException: 403 when the caller lacks a scope it tried to grant or its tenant was
            shredded.
    """
    if not principal.grantable.issuperset(body.scopes):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=forbidden("grant", "scopes you do not hold"))
    try:
        return _described(await run_in_threadpool(_create, body, principal, workloads, events))
    except OrgShredded:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=TENANT_SHREDDED) from None


@router.get(
    "/workload-identities",
    response_model_exclude_none=True,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage`."},
    },
)
async def list_identities(
    principal: Annotated[Principal, Depends(require_manage)],
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
) -> IdentitiesResponse:
    """List the workloads the caller's tenant trusts.

    Args:
        principal: The caller, holding `org:manage`.
        workloads: The identity store.

    Returns:
        Every live identity, oldest first.
    """
    identities = await run_in_threadpool(workloads.live, principal.tenant_id)
    return IdentitiesResponse(items=[_described(identity) for identity in identities])


@router.delete(
    "/workload-identities/{identity_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "The key is missing, unknown, revoked or expired."},
        status.HTTP_403_FORBIDDEN: {"description": "The key lacks `org:manage`."},
        status.HTTP_404_NOT_FOUND: {"description": "The tenant has no such live identity."},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "The change could not be recorded. Retry it."},
    },
)
async def remove_identity(
    identity_id: str,
    principal: Annotated[Principal, Depends(require_manage)],
    workloads: Annotated[WorkloadStore, Depends(workload_store)],
    events: Annotated[EventStore, Depends(event_store)],
) -> None:
    """Stop trusting a workload, which also ends every token it holds.

    Args:
        identity_id: The identity.
        principal: The caller, holding `org:manage`.
        workloads: The identity store.
        events: The event store the change is recorded in.

    Raises:
        HTTPException: 404 when the caller's tenant has no such live identity.
    """
    identity = await run_in_threadpool(workloads.find, identity_id)
    if identity is None or identity.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_SUCH_IDENTITY)
    await run_in_threadpool(partial(remove, workloads, events, identity, actor_id=principal.key_id))
