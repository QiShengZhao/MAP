"""Historical human-token RPC contract; excluded from current Thor acceptance.

Current Commerce integration authenticates through MCP assertions instead;
thor/tests/test_commerce_connector_service_auth.py covers that active contract.
"""
import time

import jwt
import pytest
from fastapi import HTTPException

from thor.core.config import settings
from thor.platform.api.routes_internal import (
    LegacyTokenVerificationIn, internal_verify_legacy_token)


@pytest.mark.asyncio
async def test_thor_legacy_auth_rpc_verifies_signature_and_expiration(monkeypatch):
    secret = "thor-test-auth-rpc-key-32-bytes-minimum"
    monkeypatch.setattr(settings, "JWT_KEYS", {"test": secret})
    monkeypatch.setattr(settings, "JWT_ACTIVE_KID", "test")
    claims = {"sub": "u-1", "tid": "t-1", "jti": "j-1",
              "typ": "access", "role": "owner", "exp": int(time.time()) + 60}
    token = jwt.encode(claims, secret, algorithm="HS256", headers={"kid": "test"})
    verified = await internal_verify_legacy_token(
        LegacyTokenVerificationIn(token=token))
    assert verified["sub"] == "u-1"
    assert verified["tid"] == "t-1"
    with pytest.raises(HTTPException) as error:
        await internal_verify_legacy_token(
            LegacyTokenVerificationIn(token=token + "broken"))
    assert error.value.status_code == 401
