"""Commerce access-token authority may never accept a Thor JWT."""

import ast
import importlib
import json
from pathlib import Path
import time

import jwt
import pytest


COMMERCE_KEY = "commerce-test-key-at-least-32-bytes"
THOR_KEY = "thor-test-key-at-least-32-bytes-long"


def _tokens():
    return importlib.import_module("MAPstore.identity.tokens")


def _configure(monkeypatch):
    monkeypatch.setenv("COMMERCE_JWT_KEYS", json.dumps({"commerce-v1": COMMERCE_KEY}))
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "commerce-v1")
    monkeypatch.setenv("JWT_SECRET", THOR_KEY)
    monkeypatch.delenv("JWT_KEYS", raising=False)


def test_commerce_owns_token_code_and_round_trips_access(monkeypatch):
    module = _tokens()
    source = Path(module.__file__).read_text()
    imports = [node.module or "" for node in ast.walk(ast.parse(source))
               if isinstance(node, ast.ImportFrom)]
    imports += [alias.name for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.Import) for alias in node.names]
    assert not any(name == "thor" or name.startswith(("thor.", "thor.core"))
                   for name in imports)
    _configure(monkeypatch)
    token = module.issue_access("u1", "t1", "owner")
    claims = module.verify_access(token)
    assert {key: claims[key] for key in ("sub", "tid", "role", "typ", "iss", "aud")} == {
        "sub": "u1", "tid": "t1", "role": "owner", "typ": "access",
        "iss": "commerce", "aud": "commerce-api",
    }
    assert jwt.get_unverified_header(token) == {
        "alg": "HS256", "kid": "commerce-v1", "typ": "JWT",
    }
    assert claims["exp"] - claims["iat"] == 900
    assert claims["nbf"] == claims["iat"]
    assert len(claims["jti"]) >= 32


@pytest.mark.parametrize("keyring,active,thor", [
    ("", "commerce-v1", THOR_KEY),
    ("not-json", "commerce-v1", THOR_KEY),
    ("{}", "commerce-v1", THOR_KEY),
    (json.dumps({"commerce-v1": "short"}), "commerce-v1", THOR_KEY),
    (json.dumps({"commerce-v1": COMMERCE_KEY}), "missing", THOR_KEY),
    (json.dumps({"commerce-v1": THOR_KEY}), "commerce-v1", THOR_KEY),
    (json.dumps({"commerce-v1": COMMERCE_KEY,
                 "commerce-v2": COMMERCE_KEY}), "commerce-v1", THOR_KEY),
])
def test_missing_invalid_or_shared_commerce_keys_fail_closed(
        monkeypatch, keyring, active, thor):
    module = _tokens()
    monkeypatch.setenv("COMMERCE_JWT_KEYS", keyring)
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", active)
    monkeypatch.setenv("JWT_SECRET", thor)
    with pytest.raises(module.CommerceTokenConfigError) as error:
        module.issue_access("u1", "t1", "owner")
    assert COMMERCE_KEY not in str(error.value)
    assert THOR_KEY not in str(error.value)


def test_thor_style_access_token_is_rejected(monkeypatch):
    module = _tokens()
    _configure(monkeypatch)
    now = int(time.time())
    legacy = jwt.encode(
        {"sub": "u1", "tid": "t1", "role": "owner", "typ": "access",
         "iat": now, "exp": now + 900, "jti": "old"},
        THOR_KEY, algorithm="HS256", headers={"kid": "default"},
    )
    with pytest.raises(jwt.InvalidTokenError):
        module.verify_access(legacy)


@pytest.mark.parametrize("override,header", [
    ({"iss": "thor"}, {"kid": "commerce-v1"}),
    ({"aud": "thor-api"}, {"kid": "commerce-v1"}),
    ({"aud": ["commerce-api", "thor-api"]}, {"kid": "commerce-v1"}),
    ({"typ": "refresh"}, {"kid": "commerce-v1"}),
    ({"exp": 1}, {"kid": "commerce-v1"}),
    ({"role": ""}, {"kid": "commerce-v1"}),
    ({}, {}),
    ({}, {"kid": "unknown"}),
])
def test_invalid_commerce_claims_or_kid_are_rejected(monkeypatch, override, header):
    module = _tokens()
    _configure(monkeypatch)
    now = int(time.time())
    claims = {"iss": "commerce", "aud": "commerce-api", "typ": "access",
              "sub": "u1", "tid": "t1", "role": "owner", "iat": now,
              "nbf": now, "exp": now + 900, "jti": "j1"}
    claims.update(override)
    token = jwt.encode(claims, COMMERCE_KEY, algorithm="HS256", headers=header)
    with pytest.raises(jwt.InvalidTokenError):
        module.verify_access(token)
