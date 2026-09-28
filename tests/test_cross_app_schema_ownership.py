"""Cross-application registry checks live outside both application packages."""
import importlib


def test_commerce_models_do_not_register_on_thor_metadata():
    commerce_base = importlib.import_module("MAPstore.core.db_base").Base
    thor_base = importlib.import_module("thor.core.db_base").Base
    importlib.import_module("MAPstore.backend.domain.catalog_models")
    importlib.import_module("MAPstore.backend.domain.commerce_order_models")
    importlib.import_module("thor.domain.models")
    assert "products" in commerce_base.metadata.tables
    assert "orders" in commerce_base.metadata.tables
    assert "products" not in thor_base.metadata.tables
    assert "orders" not in thor_base.metadata.tables
    assert "seller_shops" not in thor_base.metadata.tables
    assert "commerce_kind" not in thor_base.metadata.tables["tenants"].c


def test_report_subscriptions_registry_owner_is_thor():
    from MAPstore.core.db_bindings import SUPPORT, tables_of
    from thor.core.db_bindings import PLATFORM, db_of

    assert "report_subscriptions" not in tables_of(SUPPORT)
    assert db_of("report_subscriptions") == PLATFORM


def test_thor_registry_has_no_shop_authority():
    from thor.core.db_bindings import TABLE_DB
    assert "seller_shops" not in TABLE_DB
