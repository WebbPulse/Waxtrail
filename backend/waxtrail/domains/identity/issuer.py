"""Mounts the shared identity issuer: discovery, signing keys, sign-in and sessions under `/v1/identity`.

The issuer declares its own paths, so its router mounts unprefixed. Deployed functions read
the `IDENTITY_*` values Terraform sets and sign in KMS. A workstation or test run with no
`IDENTITY_ISSUER` gets a local issuer that signs in process, so the app builds with no AWS.

People may register where the deployment can email them, except in production, which stays
closed until an account has a plan and a spending cap.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Final

from webbpulse.config import DEPLOYED_ENVIRONMENTS
from webbpulse.identity import IdentitySettings, build_dynamo_router, events_path
from webbpulse.identity.email import build_email_sender
from webbpulse.identity.users import User

from waxtrail.domains.identity.hooks import WaxtrailIdentityHooks
from waxtrail.version import VERSION

if TYPE_CHECKING:
    from fastapi import APIRouter

    from waxtrail.settings import Settings

logger = logging.getLogger(__name__)

IDENTITY_SERVICE_NAME: Final = "waxtrail-identity"
"""The service name the issuer's routes report to logs and traces."""

ISSUER_ENV: Final = "IDENTITY_ISSUER"
"""The variable that configures the issuer."""

EMAIL_FROM_ENV: Final = "IDENTITY_EMAIL_FROM"
"""The variable that names the address account mail is sent from."""

LOCAL_CONSOLE: Final = "http://localhost:5173"
"""Where a local run's emailed links open."""

LOCAL_ISSUER: Final = "http://localhost:8000/v1/identity"
"""The issuer a local run serves."""

LOCAL_AUDIENCE: Final = "waxtrail-local-api"
"""The audience a local run stamps into its tokens."""

LOCAL_SIGNING_KEY_ARN: Final = "arn:aws:kms:us-west-2:000000000000:key/waxtrail-local"
"""A placeholder key id for the in-process signer, which never calls KMS."""


def issuer_configured() -> bool:
    """Tell whether this process was given an issuer to serve.

    Returns:
        True when `IDENTITY_ISSUER` holds a value.
    """
    return bool(os.environ.get(ISSUER_ENV, "").strip())


def registration_open(settings: Settings) -> bool:
    """Tell whether people may create their own accounts here.

    Production is refused whatever its environment says. Anywhere else needs an address to
    send from, since an account is of no use until its owner confirms their own address.

    Args:
        settings: The application settings naming the environment.

    Returns:
        True when registration is open.
    """
    return settings.environment != "production" and bool(os.environ.get(EMAIL_FROM_ENV, "").strip())


def build_identity_settings(settings: Settings) -> IdentitySettings:
    """Build the issuer's settings, with password sign-in as the only way in.

    The refresh cookie names no domain, so a browser returns it only to the host that set it
    and never to another subdomain.

    Args:
        settings: The application settings naming the environment.

    Returns:
        The settings read from `IDENTITY_*` when an issuer is configured, otherwise a local
        issuer's.
    """
    if issuer_configured():
        return IdentitySettings(  # pyright: ignore[reportCallIssue]
            cookie_domain="",
            registration_enabled=registration_open(settings),
            unverified_sessions=False,
            email_verification_required=True,
            passkeys_enabled=False,
            totp_enabled=False,
            oauth_providers=[],
        )
    return IdentitySettings(
        environment=settings.environment,
        issuer=LOCAL_ISSUER,
        audience=LOCAL_AUDIENCE,
        signer="local",
        signing_key_arns=[LOCAL_SIGNING_KEY_ARN],
        cookie_domain="",
        registration_enabled=registration_open(settings),
        frontend_base_url=LOCAL_CONSOLE,
        product_name="Waxtrail",
        passkeys_enabled=False,
        totp_enabled=False,
        oauth_providers=[],
    )


def build_issuer_routers(settings: Settings) -> list[APIRouter]:
    """Build the issuer over this deployment's identity and users tables.

    A deployed function without an issuer serves none, so code that ships before its
    Terraform, or an environment with no domain, keeps every other route working. The
    package's user purge route is left out: it takes no credential, and `identity_purge_job`
    does that work straight from the users table's stream.

    Args:
        settings: The application settings naming the environment, table prefix and endpoint.

    Returns:
        The issuer's router, to mount with no prefix, or nothing.
    """
    if settings.environment in DEPLOYED_ENVIRONMENTS and not issuer_configured():
        logger.warning("Sign-in is not served: %s is not set", ISSUER_ENV)
        return []
    prefix = settings.dynamodb_table_prefix
    endpoint_url = settings.dynamodb_endpoint_url
    identity = build_identity_settings(settings)
    router = build_dynamo_router(
        identity,
        WaxtrailIdentityHooks(model=User, prefix=prefix, endpoint_url=endpoint_url),
        prefix=prefix,
        endpoint_url=endpoint_url,
        email_sender=build_email_sender(identity),
        service=IDENTITY_SERVICE_NAME,
        version=VERSION,
    )
    router.routes[:] = [route for route in router.routes if getattr(route, "path", None) != events_path()]
    return [router]
