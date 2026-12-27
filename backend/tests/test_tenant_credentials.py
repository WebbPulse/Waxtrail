"""Reading a test tenant's stored key, over a stand-in for SSM."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from e2e.tenant_credentials import read_credential

if TYPE_CHECKING:
    from collections.abc import Mapping

STORED_KEY = "stored-admin-key"
"""The made-up key the stand-in answers with."""

PARAMETER = "/test/tenant"
"""The parameter the stand-in holds."""


class OneParameter:
    """An SSM client that holds one encrypted parameter."""

    def __init__(self, value: str) -> None:
        """Hold a value.

        Args:
            value: The parameter's decrypted value.
        """
        self.value = value

    def get_parameter(self, *, Name: str, WithDecryption: bool) -> Mapping[str, Mapping[str, object]]:  # noqa: N803
        """Read the parameter.

        Args:
            Name: The parameter's full name.
            WithDecryption: Whether to decrypt it.

        Returns:
            The response.
        """
        assert (Name, WithDecryption) == (PARAMETER, True)
        return {"Parameter": {"Value": self.value}}


def test_the_stored_key_is_hidden_from_the_public_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner is told to mask the key, and nothing else, before a case is given it."""
    masked: list[str] = []
    monkeypatch.setattr("e2e.tenant_credentials.mask_in_runner_log", masked.append)

    credential = read_credential(
        OneParameter(json.dumps({"tenant_id": "tenant", "api_key": STORED_KEY})),
        PARAMETER,
    )

    assert masked == [STORED_KEY]
    assert credential.api_key.get_secret_value() == STORED_KEY


def test_an_unreadable_parameter_does_not_quote_the_key() -> None:
    """A stored value missing a field fails without printing the ones it has."""
    with pytest.raises(ValidationError) as failure:
        read_credential(OneParameter(json.dumps({"api_key": STORED_KEY})), PARAMETER)

    assert STORED_KEY not in str(failure.value)
