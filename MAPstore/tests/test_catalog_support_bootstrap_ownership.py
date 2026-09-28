"""Catalog/Support bootstrap must be built and executed by Commerce only."""

from pathlib import Path
import os
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_catalog_and_support_bootstrap_metadata_covers_every_owned_table():
    from MAPstore.core.db_bindings import CATALOG, SUPPORT, tables_of
    from MAPstore.scripts.catalog_support_schema_release import _owned_tables

    assert _owned_tables(CATALOG) == tables_of(CATALOG)
    assert _owned_tables(SUPPORT) == tables_of(SUPPORT)


def test_support_bootstrap_allows_only_the_known_thor_legacy_table():
    from MAPstore.core.db_bindings import SUPPORT, tables_of
    from MAPstore.scripts.catalog_support_schema_release import unexpected_extra_tables

    support_tables = set(tables_of(SUPPORT))
    assert unexpected_extra_tables(
        SUPPORT, support_tables | {"report_subscriptions"}) == ()
    assert unexpected_extra_tables(
        SUPPORT, support_tables | {"unowned_foreign_table"}) == (
            "unowned_foreign_table",)


def test_catalog_support_bootstrap_uses_commerce_owned_image_and_command():
    compose = yaml.safe_load((ROOT / "docker-compose.shop.yml").read_text())
    service = compose["services"]["catalog-support-schema-release"]

    assert service["build"]["dockerfile"] == "MAPstore/scripts/Dockerfile.catalog-support"
    command = service["command"]
    assert command == [
        "python", "-m", "MAPstore.scripts.commerce_release",
        "apply-and-verify", "--owners", "catalog", "support",
    ]
    assert service["environment"]["PYTHONPATH"] == "/srv/commerce"
    assert service["environment"]["DATABASE_URL"] == ""
    assert service["environment"]["AGENT_CONTROL_DATABASE_URL"] == ""


def test_catalog_runtime_public_scope_is_commerce_owned():
    catalog_sources = (
        ROOT / "MAPstore/services/shop_catalog/api.py",
        ROOT / "MAPstore/services/shop_catalog/content_products_api.py",
    )
    for path in catalog_sources:
        assert "thor.platform.infra.public_catalog" not in path.read_text()


def test_catalog_support_schema_image_contains_no_thor_sources():
    dockerfile = (ROOT / "MAPstore/scripts/Dockerfile.catalog-support").read_text()
    assert "thor/" not in dockerfile
    assert "thor.core/" not in dockerfile
    assert "COPY MAPstore/scripts /srv/commerce/MAPstore/scripts" in dockerfile
    for name in ("commerce_release", "commerce_migrate", "catalog_support_schema_release"):
        assert (ROOT / "MAPstore/scripts" / f"{name}.py").is_file()
    assert "MAPstore/services/shop_catalog/schema_security.py" in dockerfile


def test_catalog_support_schema_release_cli_is_importable_without_thor():
    script = (
        "import sys; "
        "import MAPstore.scripts.catalog_support_schema_release; "
        "assert not any(name == 'thor' or name.startswith('thor.') "
        "or name == 'thor.core' or name.startswith('thor.core.') "
        "for name in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, capture_output=True,
        text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
    )
    assert result.returncode == 0, result.stderr
