"""Authoritative Catalog/ERP facts consumed by foreign-trade documents."""
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


async def _register(client, email: str, tenant: str):
    registered = (await client.post("/v1/auth/register", json={
        "email": email,
        "password": "Str0ng!Passw0rd",
        "tenant_name": tenant,
    })).json()
    token = (await client.post("/v1/auth/login", json={
        "email": email,
        "password": "Str0ng!Passw0rd",
    })).json()["access_token"]
    return registered, {"Authorization": f"Bearer {token}"}


async def test_catalog_trade_facts_round_trip_through_owner_dto(client):
    """Merchant edits survive Catalog persistence and its HTTP value DTO."""
    from thor.platform.infra.service_client import catalog_client

    registered, headers = await _register(
        client, "trade-facts-product@example.com", "trade-facts-product")
    created = await client.post("/v1/erp/products", headers=headers, json={
        "name": "Export Router",
        "active": False,
        "hs_code": "8517.13-00",
        "country_of_origin": "cn",
    })
    assert created.status_code == 200
    product_id = created.json()["id"]

    detail = await client.get(f"/v1/erp/products/{product_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["product"]["hs_code"] == "85171300"
    assert detail.json()["product"]["country_of_origin"] == "CN"

    listing = await client.get("/v1/erp/products", headers=headers)
    assert listing.status_code == 200
    row = next(item for item in listing.json()["items"]
               if item["id"] == product_id)
    assert row["hs_code"] == "85171300"
    assert row["country_of_origin"] == "CN"

    # This is the exact owner-service DTO path used by trade_documents.
    owner_rows = await catalog_client.products_brief([product_id])
    assert owner_rows[product_id].tenant_id == registered["tenant_id"]
    assert owner_rows[product_id].hs_code == "85171300"
    assert owner_rows[product_id].country_of_origin == "CN"

    invalid = await client.put(
        f"/v1/erp/products/{product_id}", headers=headers,
        json={"hs_code": "１２３４５６", "country_of_origin": "CHN"})
    assert invalid.status_code == 422
    unchanged = (await client.get(
        f"/v1/erp/products/{product_id}", headers=headers)).json()["product"]
    assert unchanged["hs_code"] == "85171300"
    assert unchanged["country_of_origin"] == "CN"

    # Empty input explicitly clears the facts to NULL; it does not manufacture
    # a country or tariff code.
    cleared = await client.put(
        f"/v1/erp/products/{product_id}", headers=headers,
        json={"hs_code": "", "country_of_origin": ""})
    assert cleared.status_code == 200
    cleared_owner = (await catalog_client.products_brief([product_id]))[product_id]
    assert cleared_owner.hs_code is None
    assert cleared_owner.country_of_origin is None

    _, other_headers = await _register(
        client, "trade-facts-product-other@example.com",
        "trade-facts-product-other")
    hidden = await client.get(
        f"/v1/erp/products/{product_id}", headers=other_headers)
    assert hidden.status_code == 404


async def test_purchase_currency_persists_and_feeds_trade_documents(client):
    """Manual PO currency is canonical, tenant-scoped, and document-readable."""
    from thor_platform import db as db_mod
    from thor_platform.db_bindings import ERP
    from MAPstore.backend.domain.erp_models import ErpPurchaseOrder
    from MAPstore.services.shop_erp.trade_documents import (
        document_payload, source_snapshot)
    from sqlalchemy import select

    registered, headers = await _register(
        client, "trade-facts-po@example.com", "trade-facts-po")
    product = await client.post("/v1/erp/products", headers=headers, json={
        "name": "Origin-labelled Tea",
        "active": False,
        "hs_code": "0902.10",
        "country_of_origin": "cn",
    })
    assert product.status_code == 200
    product_id = product.json()["id"]

    invalid = await client.post("/v1/erp/purchase/orders", headers=headers,
                                json={"currency": "EURO", "items": [{
                                    "product_id": product_id,
                                    "qty": 2,
                                    "unit_price_cents": 500,
                                }]})
    assert invalid.status_code == 422

    created = await client.post("/v1/erp/purchase/orders", headers=headers,
                                json={"currency": "eur", "items": [{
                                    "product_id": product_id,
                                    "qty": 2,
                                    "unit_price_cents": 500,
                                }]})
    assert created.status_code == 200
    assert created.json()["currency"] == "EUR"
    po_id = created.json()["id"]

    listed = await client.get("/v1/erp/purchase/orders", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["orders"][0]["currency"] == "EUR"
    detail = await client.get(
        f"/v1/erp/purchase/orders/{po_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["order"]["currency"] == "EUR"

    async with db_mod.session_maker(ERP)() as erp_db:
        stored = await erp_db.scalar(select(ErpPurchaseOrder).where(
            ErpPurchaseOrder.id == po_id,
            ErpPurchaseOrder.tenant_id == registered["tenant_id"],
        ))
        assert stored is not None and stored.currency == "EUR"
        snapshot = await source_snapshot(
            erp_db, registered["tenant_id"], "purchase_contract",
            "purchase_order", po_id)
    assert snapshot["purchase_order"]["currency"] == "EUR"
    assert snapshot["purchase_order"]["items"][0]["hs_code"] == "090210"
    assert snapshot["purchase_order"]["items"][0]["country_of_origin"] == "CN"
    assert document_payload("purchase_contract", snapshot)["currency"] == "EUR"

    # Omitted invoice currency inherits the persisted PO fact.  An explicit
    # cross-currency comparison is rejected because no FX fact was supplied.
    matched = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/reconcile", headers=headers,
        json={"invoice_no": "INV-EUR-1", "invoice_amount_cents": 1000})
    assert matched.status_code == 200
    assert matched.json()["currency"] == "EUR"
    mismatch = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/reconcile", headers=headers,
        json={"invoice_no": "INV-USD-1", "invoice_amount_cents": 1000,
              "currency": "USD"})
    assert mismatch.status_code == 409

    _, other_headers = await _register(
        client, "trade-facts-po-other@example.com", "trade-facts-po-other")
    hidden = await client.get(
        f"/v1/erp/purchase/orders/{po_id}", headers=other_headers)
    assert hidden.status_code == 404


def test_0183_trade_fact_migration_round_trip(tmp_path, monkeypatch):
    """The split owner tables upgrade without defaults and downgrade cleanly."""
    from alembic import command
    from alembic.config import Config

    db_path = tmp_path / "trade-facts-0183.db"
    url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE products (id VARCHAR(36) PRIMARY KEY)"))
            connection.execute(text(
                "CREATE TABLE erp_purchase_orders "
                "(id VARCHAR(36) PRIMARY KEY)"))
            connection.execute(text(
                "INSERT INTO products (id) VALUES ('legacy-product')"))
            connection.execute(text(
                "INSERT INTO erp_purchase_orders (id) VALUES ('legacy-po')"))
    finally:
        engine.dispose()

    backend_root = Path(__file__).resolve().parents[2] / "thor"
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    command.stamp(config, "0182")
    command.upgrade(config, "0183")

    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        product_columns = {column["name"] for column in
                           inspector.get_columns("products")}
        po_columns = {column["name"] for column in
                      inspector.get_columns("erp_purchase_orders")}
        assert {"hs_code", "country_of_origin"} <= product_columns
        assert "currency" in po_columns
        product_checks = {check["name"] for check in
                          inspector.get_check_constraints("products")}
        po_checks = {check["name"] for check in
                     inspector.get_check_constraints("erp_purchase_orders")}
        assert {"ck_products_hs_code_length",
                "ck_products_country_of_origin_alpha2"} <= product_checks
        assert "ck_erp_purchase_orders_currency_alpha3" in po_checks
        with engine.connect() as connection:
            product_row = connection.execute(text(
                "SELECT hs_code, country_of_origin FROM products "
                "WHERE id = 'legacy-product'")).one()
            po_row = connection.execute(text(
                "SELECT currency FROM erp_purchase_orders "
                "WHERE id = 'legacy-po'")).one()
        assert tuple(product_row) == (None, None)
        assert tuple(po_row) == (None,)
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(text(
                    "UPDATE erp_purchase_orders SET currency = 'eur' "
                    "WHERE id = 'legacy-po'"))
    finally:
        engine.dispose()

    command.downgrade(config, "0182")
    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        assert "hs_code" not in {
            column["name"] for column in inspector.get_columns("products")}
        assert "country_of_origin" not in {
            column["name"] for column in inspector.get_columns("products")}
        assert "currency" not in {
            column["name"] for column in
            inspector.get_columns("erp_purchase_orders")}
    finally:
        engine.dispose()
