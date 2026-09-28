"""The Support schema release belongs to Commerce, not Thor."""

import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_support_schema_release_uses_commerce_module_and_image():
    entry = ROOT / "MAPstore/services/shop_support/schema_release.py"
    assert entry.is_file()
    assert not (ROOT / "thor/scripts/support_schema_release.py").exists()

    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "COPY thor/scripts/support_schema_release.py" not in dockerfile
    assert "COPY MAPstore/services/shop_support MAPstore/services/shop_support" in dockerfile
    assert "MAPstore/core/database.py" in dockerfile

    compose = yaml.safe_load((ROOT / "docker-compose.shop.yml").read_text())
    services = compose["services"]
    command = services["catalog-support-schema-release"]["command"]
    assert command == ["python", "-m", "MAPstore.scripts.commerce_release",
                       "apply-and-verify", "--owners", "catalog", "support"]
    assert services["shop-support"]["depends_on"]["catalog-support-schema-release"] == {
        "condition": "service_completed_successfully"}
    assert "support-schema-release" not in services


def test_support_schema_release_cli_help_from_commerce_package():
    result = subprocess.run(
        [sys.executable, "-m", "MAPstore.services.shop_support.schema_release", "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
    )
    assert result.returncode == 0, result.stderr
    assert "apply-and-verify" in result.stdout
    assert "verify" in result.stdout


@pytest.mark.asyncio
async def test_support_schema_release_refuses_missing_owner_admin_url(monkeypatch):
    from MAPstore.services.shop_support.schema_release import run

    monkeypatch.delenv("SUPPORT_DATABASE_ADMIN_URL", raising=False)
    with pytest.raises(ValueError, match="dedicated SUPPORT_DATABASE_ADMIN_URL"):
        await run(apply=True)


@pytest.mark.asyncio
async def test_support_schema_release_rejects_foreign_credentials_and_database(monkeypatch):
    from MAPstore.services.shop_support.schema_release import run

    monkeypatch.setenv("SUPPORT_DATABASE_ADMIN_URL",
                       "postgresql+asyncpg://owner:ignored@localhost/shop_support")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://other:ignored@localhost/identity")
    with pytest.raises(ValueError, match="only a dedicated"):
        await run(apply=True)

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SUPPORT_DATABASE_ADMIN_URL", "sqlite+aiosqlite:///support.db")
    with pytest.raises(ValueError, match="dedicated Support PostgreSQL"):
        await run(apply=True)
