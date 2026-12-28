"""The person the sign-in cases sign in as, created for one run and deleted when it ends.

On staging the run signs itself an admin token with the issuer's own KMS key and uses it to
create one user, so signing in needs no mail. That token and the user's password stay in memory.
`test_registration.py` covers the way people really get an account.
Production mounts no route that creates one, and its deploy role may not sign.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

import pytest
from webbpulse.e2e.ephemeral import create_ephemeral_user, describe_delete_failure
from webbpulse.e2e.identity import mint

if TYPE_CHECKING:
    from collections.abc import Iterator
    from http import HTTPStatus

    import httpx
    from webbpulse.e2e import E2EEnvironment
    from webbpulse.e2e.client import E2EClient
    from webbpulse.e2e.ephemeral import Credentials
    from webbpulse.identity.tokens import KmsClient

IDENTITY_PATH: Final = "/v1/identity"
"""Where the issuer is mounted."""

LOGIN_PATH: Final = f"{IDENTITY_PATH}/login"
"""The sign-in route."""

REFRESH_PATH: Final = f"{IDENTITY_PATH}/refresh"
"""The route that trades the refresh cookie for a new access token."""

LOGOUT_PATH: Final = f"{IDENTITY_PATH}/logout"
"""The sign-out route."""

REGISTER_PATH: Final = f"{IDENTITY_PATH}/register"
"""The registration route, which mails a link before the account can be used."""

VERIFY_PATH: Final = f"{IDENTITY_PATH}/verify-email/confirm"
"""The route that confirms an address with the mailed token."""

RESET_PATH: Final = f"{IDENTITY_PATH}/reset"
"""The route that asks for a password reset link."""

RESET_CONFIRM_PATH: Final = f"{RESET_PATH}/confirm"
"""The route that sets a new password with the mailed token."""

SESSIONS_PATH: Final = f"{IDENTITY_PATH}/sessions"
"""The route that lists the caller's sessions."""

RUN_USERS_PATH: Final = f"{IDENTITY_PATH}/e2e/users"
"""The staging-only route that creates a run's user."""

ADMIN_TOKEN_LIFETIME: Final = 900
"""How many seconds the run's admin token lasts, which is longer than these cases take."""

STAGING_ONLY_REASON: Final = "Only staging lets a run create a user to sign in as."
"""Why the cases skip anywhere but staging."""


def require_staging(env: E2EEnvironment) -> None:
    """Skip outside staging, and fail on staging when the run was not told which key to sign with.

    Args:
        env: The environment under test.

    Raises:
        RuntimeError: When staging's signing key, issuer or audience is missing.
    """
    if env.environment != "staging":
        pytest.skip(STAGING_ONLY_REASON)
    if not (env.kms_key_id and env.issuer and env.audience):
        message = "The staging run needs kms-key-id, issuer and audience in e2e.yml to create its user"
        raise RuntimeError(message)


def expect(action: str, response: httpx.Response, status: HTTPStatus) -> None:
    """Fail on any other status, naming only the status so no token reaches the report.

    Args:
        action: What was tried.
        response: The answer.
        status: The status it should have.
    """
    if response.status_code != status:
        pytest.fail(f"{action} answered {response.status_code}, not {status.value}.", pytrace=False)


def sign_admin_token(env: E2EEnvironment, kms: KmsClient) -> str:
    """Sign the token that may create and delete the run's user.

    Args:
        env: The environment under test, which names the key, the issuer and the audience.
        kms: The KMS client that signs.

    Returns:
        The token.
    """
    return mint(
        kms_client=kms,
        key_id=env.kms_key_id,
        environment=env.environment,
        issuer=env.issuer,
        audience=env.audience,
        subject=f"e2e-{env.run_id}-admin",
        expires_in=ADMIN_TOKEN_LIFETIME,
        extra_claims={"roles": ["admin"]},
    )


@contextmanager
def temporary_user(client: E2EClient, *, run_id: str, admin_token: str) -> Iterator[Credentials]:
    """Hold a user that can sign in, and delete it however the block ends.

    Args:
        client: Sends requests with no credential of its own.
        run_id: The run's id, which the user's address carries.
        admin_token: The token that may create and delete the user.

    Yields:
        The user's address and password.

    Raises:
        RuntimeError: When the user was not created or not deleted. The message holds neither
            the password nor the token.
    """
    user = create_ephemeral_user(client, run_id=run_id, admin_token=admin_token, create_path=RUN_USERS_PATH)
    if user is None:
        message = f"{RUN_USERS_PATH} is not offered here, so there is no user to sign in as"
        raise RuntimeError(message)
    try:
        yield user.credentials
    finally:
        failure = describe_delete_failure(client, user, admin_token=admin_token)
        if failure:
            message = f"The run's user was not deleted: {failure}"
            raise RuntimeError(message)
