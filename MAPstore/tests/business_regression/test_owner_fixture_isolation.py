"""Business fixtures must keep all four Commerce data owners independent."""
import socket

import pytest
from sqlalchemy import inspect, select

from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.backend.domain.erp_models import ErpWarehouse
from MAPstore.backend.domain.support_models import SupportTicket
from MAPstore.core.db_base import Base as CommerceBase
from MAPstore.core.db_bindings import LOGICAL_DBS, TABLE_DB


async def test_owner_files_have_only_registered_owner_tables(db_engines):
    assert set(db_engines) == LOGICAL_DBS
    assert len({engine.url.database for engine in db_engines.values()}) == 4
    for owner, engine in db_engines.items():
        assert engine.dialect.name == "sqlite"
        async with engine.connect() as conn:
            actual = await conn.run_sync(lambda sync: set(inspect(sync).get_table_names()))
        expected = {name for name in CommerceBase.metadata.tables if TABLE_DB.get(name) == owner}
        assert actual == expected and actual
        assert not actual.intersection({"users", "tenants", "tenant_members"})
        assert not any(name.startswith("erp_agent_") for name in actual)


async def test_business_session_routes_each_model_and_rolls_back_all_owners(db_session, db_engines):
    rows = [
        Product(id="fixture-product", tenant_id="fixture-tenant", name="Fixture product"),
        Order(id="fixture-order", tenant_id="fixture-tenant", user_id="", order_no="FIXTURE-ORDER"),
        ErpWarehouse(id="fixture-warehouse", tenant_id="fixture-tenant", name="Fixture warehouse", code="FIXTURE"),
        SupportTicket(id="fixture-ticket", tenant_id="fixture-tenant", subject="Fixture ticket"),
    ]
    db_session.add_all(rows)
    await db_session.flush()
    for row in rows:
        owner = TABLE_DB[row.__tablename__]
        assert db_session.get_bind(mapper=type(row)) is db_engines[owner].sync_engine
        assert await db_session.scalar(select(type(row).id)) == row.id
    await db_session.rollback()
    for model in (Product, Order, ErpWarehouse, SupportTicket):
        assert await db_session.scalar(select(model.id)) is None


async def test_fakeredis_is_process_local_and_network_is_forbidden(fake_redis):
    await fake_redis.set("fixture-key", "fixture-value")
    assert await fake_redis.get("fixture-key") == "fixture-value"
    with pytest.raises(AssertionError, match="network"):
        socket.create_connection(("127.0.0.1", 1))
