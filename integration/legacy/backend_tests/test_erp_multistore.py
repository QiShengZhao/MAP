"""Explicit self-operated tenant classification and multi-store sessions."""
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from thor.domain.models import SellerShop, Tenant, TenantMember
from test_support_desk import account


def test_0192_backfills_platform_and_merchant_tenant_kinds():
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260909_0192_tenant_commerce_kind.py"
    spec = importlib.util.spec_from_file_location("tenant_kind_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY, slug VARCHAR(64) NOT NULL)"))
            conn.execute(text("INSERT INTO tenants (id, slug) VALUES ('self', 'platform'), ('seller', 'seller-one')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
            assert dict(conn.execute(text(
                "SELECT id, commerce_kind FROM tenants")).tuples().all()) == {
                "self": "self_operated", "seller": "merchant",
            }
            inspector = inspect(conn)
            assert "commerce_kind" in {column["name"] for column in inspector.get_columns("tenants")}
            assert "ix_tenants_commerce_kind" in {index["name"] for index in inspector.get_indexes("tenants")}
    finally:
        engine.dispose()


async def test_self_operator_lists_only_all_self_stores_and_switches(client, db_session):
    user_id, personal_id, headers = await account(client, db_session, "multi-self")
    first = Tenant(name="Self store one", slug="self-one",
                   commerce_kind="self_operated")
    second = Tenant(name="Self store two", slug="self-two",
                    commerce_kind="self_operated")
    db_session.add_all([first, second])
    await db_session.flush()
    db_session.add_all([
        TenantMember(user_id=user_id, tenant_id=first.id, role="owner"),
        TenantMember(user_id=user_id, tenant_id=second.id, role="admin"),
    ])
    await db_session.commit()

    response = await client.post("/v1/auth/erp-session", headers=headers, json={})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["account_type"] == "self_operated"
    assert {row["id"] for row in data["tenants"]} == {first.id, second.id}
    assert all(row["commerce_kind"] == "self_operated" for row in data["tenants"])
    assert (await client.post("/v1/auth/erp-session", headers=headers,
                              json={"tenant_id": personal_id})).status_code == 403
    switched = await client.post("/v1/auth/erp-session", headers=headers,
                                 json={"tenant_id": second.id})
    assert switched.status_code == 200
    assert switched.json()["tenant_id"] == second.id
    restored = await client.post("/v1/auth/erp-session", headers={
        "Authorization": "Bearer " + switched.json()["access_token"]}, json={})
    assert restored.status_code == 200, restored.text
    assert restored.json()["tenant_id"] == second.id


async def test_platform_admin_can_classify_and_grant_self_store(client, db_session):
    _admin_id, _admin_tid, admin_headers = await account(
        client, db_session, "multi-platform-admin", platform=True)
    target_id, _merchant_id, target_headers = await account(
        client, db_session, "multi-target")
    store = Tenant(name="Managed self store", slug="managed-self",
                   commerce_kind="merchant")
    db_session.add(store)
    await db_session.flush()
    db_session.add(SellerShop(tenant_id=store.id, store_name=store.name,
                              store_slug=store.slug, status="active"))
    await db_session.commit()

    classified = await client.put(
        f"/v1/platform/tenants/{store.id}/commerce-kind",
        headers=admin_headers, json={"commerce_kind": "self_operated"})
    assert classified.status_code == 200, classified.text
    granted = await client.post(
        f"/v1/platform/tenants/{store.id}/self-operated-members/{target_id}",
        headers=admin_headers, json={"role": "owner"})
    assert granted.status_code == 200, granted.text
    session = await client.post("/v1/auth/erp-session", headers=target_headers, json={})
    assert session.status_code == 200, session.text
    assert session.json()["account_type"] == "self_operated"
    assert [row["id"] for row in session.json()["tenants"]] == [store.id]

    revoked = await client.delete(
        f"/v1/platform/tenants/{store.id}/self-operated-members/{target_id}",
        headers=admin_headers)
    assert revoked.status_code == 200, revoked.text
    # The old token still points at the revoked store, so the next exchange
    # fails at the authoritative membership check.
    assert (await client.post("/v1/auth/erp-session", headers={
        "Authorization": "Bearer " + session.json()["access_token"]},
        json={"tenant_id": store.id})).status_code == 403


async def test_platform_can_create_two_self_stores_for_one_operator(client, db_session):
    _admin_id, _admin_tid, admin_headers = await account(
        client, db_session, "create-platform-admin", platform=True)
    target_id, _merchant_id, target_headers = await account(
        client, db_session, "create-target")
    created = []
    for name, slug in (("Created self one", "created-self-one"),
                       ("Created self two", "created-self-two")):
        response = await client.post("/v1/platform/self-operated-stores",
                                     headers=admin_headers,
                                     json={"name": name, "slug": slug,
                                           "operator_user_id": target_id})
        assert response.status_code == 201, response.text
        created.append(response.json()["tenant_id"])
    session = await client.post("/v1/auth/erp-session", headers=target_headers, json={})
    assert session.status_code == 200, session.text
    assert {row["id"] for row in session.json()["tenants"]} == set(created)


async def test_public_tenant_creation_is_always_merchant(client, db_session):
    _user_id, _tenant_id, headers = await account(client, db_session, "public-merchant")
    response = await client.post("/v1/auth/tenants", headers=headers,
                                 json={"name": "Claim attempt", "slug": "claim-attempt"})
    assert response.status_code == 200, response.text
    tenant = await db_session.get(Tenant, response.json()["tenant_id"])
    assert tenant.commerce_kind == "merchant"
