"""Independent Commerce access JWT contract.

Only a trusted Commerce identity service may call ``issue_access`` after
checking a current user and membership. This module neither performs that
check nor provides a legacy Thor-token fallback.
"""

from __future__ import annotations

import hmac
import json
import os
import time
import uuid

import jwt


ISSUER = "commerce"
AUDIENCE = "commerce-api"
ACCESS_TTL_SECONDS = 900


class CommerceTokenConfigError(RuntimeError):
    """Commerce JWT signing authority is missing or not isolated."""


def _thor_secrets() -> set[str]:
    secrets = {os.environ.get("JWT_SECRET", "")}
    raw = os.environ.get("JWT_KEYS", "")
    if raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise CommerceTokenConfigError("legacy JWT key configuration is invalid") from exc
        if not isinstance(parsed, dict) or not all(
                isinstance(value, str) for value in parsed.values()):
            raise CommerceTokenConfigError("legacy JWT key configuration is invalid")
        secrets.update(parsed.values())
    return secrets - {""}


def _keyring() -> tuple[str, dict[str, str]]:
    raw = os.environ.get("COMMERCE_JWT_KEYS", "")
    active = os.environ.get("COMMERCE_JWT_ACTIVE_KID", "")
    try:
        keys = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise CommerceTokenConfigError("Commerce JWT keyring is invalid") from exc
    if (not isinstance(keys, dict) or not keys or not active
            or active not in keys):
        raise CommerceTokenConfigError("Commerce JWT keyring is invalid")
    legacy = _thor_secrets()
    for kid, secret in keys.items():
        if (not isinstance(kid, str) or not kid or not isinstance(secret, str)
                or len(secret.encode("utf-8")) < 32):
            raise CommerceTokenConfigError("Commerce JWT keyring is invalid")
        if any(hmac.compare_digest(secret, old) for old in legacy):
            raise CommerceTokenConfigError("Commerce JWT key overlaps legacy authority")
    if len(set(keys.values())) != len(keys):
        raise CommerceTokenConfigError("Commerce JWT keyring contains duplicate keys")
    return active, keys


def validate_signing_configuration() -> None:
    """Fail readiness before serving when the Commerce signing authority is absent."""
    _keyring()


def issue_access(user_id: str, tenant_id: str, role: str, *,
                 commerce_admin: bool = False) -> str:
    """Sign a short-lived token from already-authorized Commerce identity facts."""
    if any(not isinstance(value, str) or not value.strip()
           for value in (user_id, tenant_id, role)):
        raise ValueError("Commerce identity claims are required")
    active, keys = _keyring()
    now = int(time.time())
    return jwt.encode(
        {"iss": ISSUER, "aud": AUDIENCE, "typ": "access",
         "sub": user_id, "tid": tenant_id, "role": role,
         "commerce_admin": commerce_admin,
         "iat": now, "nbf": now, "exp": now + ACCESS_TTL_SECONDS,
         "jti": uuid.uuid4().hex},
        keys[active], algorithm="HS256", headers={"kid": active},
    )


def verify_access(token: str) -> dict:
    """Verify only Commerce access tokens, never a Thor or refresh token."""
    _active, keys = _keyring()
    try:
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if (header.get("alg") != "HS256" or not isinstance(kid, str)
                or kid not in keys):
            raise jwt.InvalidTokenError("invalid commerce token")
        claims = jwt.decode(
            token, keys[kid], algorithms=["HS256"],
            audience=AUDIENCE, issuer=ISSUER,
            options={"require": ["iss", "aud", "typ", "sub", "tid", "role",
                                 "commerce_admin",
                                 "iat", "nbf", "exp", "jti"]},
        )
        if (claims.get("aud") != AUDIENCE or claims.get("typ") != "access"
                or not isinstance(claims.get("commerce_admin"), bool) or any(
                not isinstance(claims.get(name), str) or not claims[name].strip()
                for name in ("sub", "tid", "role", "jti"))):
            raise jwt.InvalidTokenError("invalid commerce token")
        return claims
    except jwt.InvalidTokenError as exc:
        raise jwt.InvalidTokenError("invalid commerce token") from exc
