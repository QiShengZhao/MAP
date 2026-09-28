"""Commerce ORM models must live on a Commerce-owned declarative registry."""
import importlib
from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine


def test_commerce_schema_release_uses_commerce_registry():
    commerce_base = importlib.import_module("MAPstore.core.db_base").Base
    release = importlib.import_module("MAPstore.scripts.commerce_schema_release")

    assert release.Base is commerce_base


def test_commerce_service_image_packages_the_owned_registry():
    dockerfile = (Path(__file__).resolve().parents[1] / "services" /
                  "Dockerfile.microservice").read_text(encoding="utf-8")
    assert "MAPstore/core/db_base.py" in dockerfile
    assert "thor.core/db_base.py" not in dockerfile


def test_commerce_schema_release_uses_its_own_table_ownership_registry():
    bindings = importlib.import_module("MAPstore.core.db_bindings")
    release = importlib.import_module("MAPstore.scripts.commerce_schema_release")
    product_types = importlib.import_module(
        "MAPstore.scripts.product_types_schema_release")

    assert "products" in bindings.tables_of(bindings.CATALOG)
    assert "orders" in bindings.tables_of(bindings.ORDER)
    assert "support_tickets" in bindings.tables_of(bindings.SUPPORT)
    assert "erp_inventory" in bindings.tables_of(bindings.ERP)
    assert "erp_agent_runs" not in bindings.TABLE_DB
    assert release.tables_of is bindings.tables_of
    assert product_types.tables_of is bindings.tables_of


async def test_commerce_metadata_can_create_an_isolated_empty_schema():
    commerce_base = importlib.import_module("MAPstore.core.db_base").Base
    importlib.import_module("MAPstore.scripts.commerce_schema_release")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(commerce_base.metadata.create_all)
            actual = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names()))
        assert {"products", "orders", "support_tickets", "erp_t15_signal_outbox"} <= actual
    finally:
        await engine.dispose()
