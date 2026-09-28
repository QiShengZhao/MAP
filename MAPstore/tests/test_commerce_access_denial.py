"""The Commerce auth runtime owns its Redis denial-marker reader."""
import ast
import asyncio
from pathlib import Path

from MAPstore.runtime import access_denial


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_auth_does_not_import_thor_access_denial_or_package_it():
    auth = ast.parse((ROOT / "MAPstore/runtime/auth.py").read_text())
    imports = [node.module for node in ast.walk(auth)
               if isinstance(node, ast.ImportFrom)]
    assert "thor.security.access_denial" not in imports
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "thor/security/access_denial.py" not in dockerfile
    assert "COPY MAPstore/runtime /srv/backend/MAPstore/runtime" in dockerfile


def test_commerce_reader_preserves_shared_identity_revocation_keys():
    calls = []

    class Redis:
        async def exists(self, key):
            calls.append(key)
            return key.endswith("user:user-7")

    redis = Redis()
    assert asyncio.run(access_denial.is_user_denied(redis, "user-7"))
    assert not asyncio.run(access_denial.is_platform_admin_denied(redis, "user-7"))
    assert calls == ["auth:deny:user:user-7", "auth:deny:padm:user-7"]
