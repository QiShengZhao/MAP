"""Pure T12 quote identity and migration ownership contracts."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from MAPstore.services.shop_order.api import (
    _landed_cost_quote_id, _quote_snapshot, _quote_snapshot_id,
    _snapshot_money_is_well_formed,
)


def _zone(**overrides):
    values = {
        "id": "zone-1", "name": "US west", "countries": ["US"],
        "base_fee_cents": 1000, "addl_item_fee_cents": 0,
        "brokerage_fee_cents": 0, "per_kg_fee_cents": 0, "free_weight_g": 0,
        "free_shipping_threshold_cents": 0, "free_shipping_max_weight_g": 0,
        "handling_business_days": 1, "transit_min_business_days": 2,
        "transit_max_business_days": 4, "currency": "USD", "warehouse": "LAX",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_quote_snapshot_is_self_verifying_and_brokerage_is_in_total():
    product = SimpleNamespace(id="parent", name="Bundle", price_cents=10000,
                              weight_g=0, currency="USD")
    tax = {"status": "confirmed", "source": "server", "tax_cents": 1100,
           "duty_cents": 0, "payable_cents": 1100, "taxable_base_cents": 11000,
           "rate_bps": 1000, "duty_rate_bps": 0, "incoterm": "DDP",
           "kind": "vat", "tax_included_in_price": False,
           "duty_free_under_de_minimis": True, "tax_id": "tax-1"}
    bundle = {
        "bundle_version": 4, "composition_version": "comp-4",
        "components": [{"product_id": "child", "variant_id": "sku-1",
                        "sku": "SKU-1", "component_qty": 2, "qty": 2,
                        "expanded_qty": 2, "unit_price_cents": 5000,
                        "currency": "USD", "weight_g": 100, "zone_id": ""}],
        "lines": [{"product_id": "child", "variant_id": "sku-1",
                   "sku": "SKU-1", "component_qty": 2, "qty": 2,
                   "expanded_qty": 2, "unit_price_cents": 5000,
                   "currency": "USD", "weight_g": 100, "zone_id": ""}],
    }
    snapshot = _quote_snapshot(
        country="US", currency="USD", shop_id="shop-1",
        quoted=[(product, None, 1)], zone=_zone(), subtotal_cents=10000,
        shipping_fee_cents=1000, total_weight_g=200, tax=tax,
        brokerage={"status": "confirmed", "source": "shipping_zone",
                   "amount_cents": 250, "currency": "USD"},
        bundle_snapshots={"parent": bundle})

    assert snapshot["total_cents"] == 12350
    assert snapshot["brokerage_fee_cents"] == 250
    assert snapshot["bundles"][0]["bundle_version"] == 4
    assert snapshot["bundles"][0]["lines"][0]["variant_id"] == "sku-1"
    assert _quote_snapshot_id(snapshot) == snapshot["quote_id"]


def test_not_quoted_brokerage_is_not_serialized_as_zero():
    product = SimpleNamespace(id="p", name="Item", price_cents=100,
                              weight_g=0, currency="USD")
    tax = {"status": "confirmed", "source": "server", "tax_cents": 0,
           "duty_cents": 0, "payable_cents": 0}
    snapshot = _quote_snapshot(
        country="US", currency="USD", shop_id="shop-1",
        quoted=[(product, None, 1)], zone=_zone(), subtotal_cents=100,
        shipping_fee_cents=10, total_weight_g=0, tax=tax,
        brokerage={"status": "not_quoted", "source": "none",
                   "amount_cents": None, "currency": "USD"})
    assert snapshot["brokerage_fee_cents"] is None
    assert snapshot["total_cents"] == 110
    assert snapshot["fee_quote_complete"] is False
    tampered = dict(snapshot, brokerage_fee_cents=0)
    assert not _snapshot_money_is_well_formed(tampered)


def test_quote_fingerprint_includes_unit_price_delivery_and_bundle_identity():
    base = dict(country="US", currency="USD", shop_id="shop-1",
                lines=[("p", "v", 1)], subtotal_cents=100,
                shipping_fee_cents=10,
                tax={"status": "confirmed", "source": "server", "tax_cents": 0,
                     "duty_cents": 0, "payable_cents": 0},
                brokerage={"status": "confirmed", "source": "shipping_zone",
                           "amount_cents": 0, "currency": "USD"})
    line = [{"product_id": "p", "variant_id": "v", "qty": 1,
             "unit_price_cents": 100}]
    bundle = [{"parent_id": "p", "requested_qty": 1, "bundle_version": 1,
               "composition_version": "a", "components": [], "lines": []}]
    original = _landed_cost_quote_id(**base, line_snapshots=line,
                                     zone_identity={"zone_id": "z", "warehouse": "A",
                                                    "service_level": "tracked"},
                                     bundle_snapshots=bundle)
    price_changed = _landed_cost_quote_id(
        **{**base, "lines": [("p", "v", 2)]}, line_snapshots=[
            {**line[0], "qty": 2, "unit_price_cents": 50}],
        zone_identity={"zone_id": "z", "warehouse": "A", "service_level": "tracked"},
        bundle_snapshots=bundle)
    warehouse_changed = _landed_cost_quote_id(
        **base, line_snapshots=line,
        zone_identity={"zone_id": "z", "warehouse": "B", "service_level": "tracked"},
        bundle_snapshots=bundle)
    bundle_changed = _landed_cost_quote_id(
        **base, line_snapshots=line,
        zone_identity={"zone_id": "z", "warehouse": "A", "service_level": "tracked"},
        bundle_snapshots=[{**bundle[0], "bundle_version": 2}])
    assert len({original, price_changed, warehouse_changed, bundle_changed}) == 4


def test_0207_downgrade_fails_closed_for_preexisting_same_named_objects(tmp_path):
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260912_0207_shop_quote_snapshot.py"
    spec = importlib.util.spec_from_file_location("shop_quote_0207", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path}/quote.db")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE products (id VARCHAR(36) PRIMARY KEY, bundle_version INTEGER)")
        conn.exec_driver_sql(
            "CREATE TABLE product_bundle_items (id VARCHAR(36) PRIMARY KEY, "
            "tenant_id VARCHAR(36), parent_id VARCHAR(36), child_id VARCHAR(36), "
            "variant_id VARCHAR(36), qty INTEGER, CONSTRAINT "
            "uq_product_bundle_items_tenant_parent_child UNIQUE "
            "(tenant_id,parent_id,child_id,variant_id))")
        conn.exec_driver_sql(
            "CREATE TABLE shipping_zones (id VARCHAR(36) PRIMARY KEY, brokerage_fee_cents INTEGER)")
        conn.exec_driver_sql(
            "CREATE TABLE orders (id VARCHAR(36) PRIMARY KEY, brokerage_fee_cents INTEGER, "
            "quote_id VARCHAR(64), quote_snapshot JSON)")
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
            with pytest.raises(RuntimeError, match="pre-existing same-named objects"):
                migration.downgrade()
        assert {c["name"] for c in inspect(conn).get_columns("orders")} == {
            "id", "brokerage_fee_cents", "quote_id", "quote_snapshot"}
        assert {c["name"] for c in inspect(conn).get_columns("products")} == {
            "id", "bundle_version"}
        assert inspect(conn).get_unique_constraints("product_bundle_items")[0]["column_names"] == [
            "tenant_id", "parent_id", "child_id", "variant_id"]
    engine.dispose()


def test_0207_adds_quote_objects_and_replays(tmp_path):
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260912_0207_shop_quote_snapshot.py"
    spec = importlib.util.spec_from_file_location("shop_quote_0207_fresh", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path}/fresh-quote.db")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE products (id VARCHAR(36) PRIMARY KEY)")
        conn.exec_driver_sql(
            "CREATE TABLE product_bundle_items (id VARCHAR(36) PRIMARY KEY, "
            "tenant_id VARCHAR(36), parent_id VARCHAR(36), child_id VARCHAR(36), qty INTEGER)")
        conn.exec_driver_sql("CREATE TABLE shipping_zones (id VARCHAR(36) PRIMARY KEY)")
        conn.exec_driver_sql("CREATE TABLE orders (id VARCHAR(36) PRIMARY KEY)")
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            migration.upgrade()
        assert "quote_snapshot" in {c["name"] for c in inspect(conn).get_columns("orders")}
        assert "quote_id" in {c["name"] for c in inspect(conn).get_columns("orders")}
        assert "brokerage_fee_cents" in {c["name"] for c in inspect(conn).get_columns("shipping_zones")}
        assert "variant_id" in {c["name"] for c in inspect(conn).get_columns("product_bundle_items")}
        assert "bundle_version" in {c["name"] for c in inspect(conn).get_columns("products")}
        assert "ix_orders_quote_id" in {i["name"] for i in inspect(conn).get_indexes("orders")}
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
        assert "quote_snapshot" not in {c["name"] for c in inspect(conn).get_columns("orders")}
        assert "quote_id" not in {c["name"] for c in inspect(conn).get_columns("orders")}
        assert not inspect(conn).has_table("shop_quote_snapshot_0207_objects")
    engine.dispose()
