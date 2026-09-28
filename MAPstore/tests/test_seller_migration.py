from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import Column, DateTime, Integer, JSON, MetaData, String, Table, Text, event, insert, select, text
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.fixture
async def seller_databases(tmp_path):
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    from MAPstore.identity.models import Tenant
    source, target, identity = [create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/{name}.db")
                                for name in ("source", "catalog", "identity")]
    legacy = Table("seller_shops", MetaData(),
        Column("id", String, primary_key=True), Column("tenant_id", String),
        Column("store_name", String), Column("store_slug", String),
        Column("store_logo", String), Column("names", JSON), Column("description", Text),
        Column("status", String), Column("commission_rate_bps", Integer),
        Column("contact_email", String), Column("created_at", DateTime), Column("updated_at", DateTime))
    async with source.begin() as db:
        await db.run_sync(legacy.metadata.create_all)
        await db.execute(insert(legacy), dict(id="old-shop", tenant_id="merchant",
            store_name="Merchant", store_slug="merchant", store_logo="", names={"en":"Merchant"},
            description="", status="active", commission_rate_bps=300, contact_email="",
            created_at=datetime(2026, 1, 1), updated_at=datetime(2026, 1, 2)))
    async with target.begin() as db:
        await db.run_sync(lambda conn: SellerShop.__table__.create(conn))
        await db.run_sync(lambda conn: SellerShopEvent.__table__.create(conn))
    async with identity.begin() as db:
        await db.run_sync(lambda conn: Tenant.__table__.create(conn))
        await db.execute(insert(Tenant), dict(id="merchant", name="Merchant", slug="merchant",
            commerce_kind="merchant", plan="free", settings={}))
    yield source, target, identity
    for engine in (source, target, identity):
        await engine.dispose()


async def test_seller_copy_requires_reconciliation_and_is_idempotent(seller_databases):
    from MAPstore.scripts.migrate_seller_shops import migrate_shops, SellerMigrationError
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    source, target, identity = seller_databases
    manifest = {"version": 1, "tenant_kinds": {"merchant":"merchant"}}
    receipt = await migrate_shops(source, target, identity, manifest, mode="inspect")
    async with target.connect() as db:
        assert (await db.execute(select(SellerShop))).all() == []
    with pytest.raises(SellerMigrationError, match="reconciliation"):
        await migrate_shops(source, target, identity, manifest, mode="copy", dry_run=False)
    manifest["reconciliation"] = {key: receipt[key] for key in ("source_fingerprint", "manifest_fingerprint")}
    copied = await migrate_shops(source, target, identity, manifest, mode="copy", dry_run=False)
    assert copied["inserted"] == 1 and copied["verified"] is True
    repeated = await migrate_shops(source, target, identity, manifest, mode="copy", dry_run=False)
    assert repeated["inserted"] == 0
    async with target.connect() as db:
        rows = (await db.execute(select(SellerShop.__table__))).mappings().all()
        assert rows[0]["id"] == "old-shop" and rows[0]["commission_rate_bps"] == 300
        assert len((await db.execute(select(SellerShopEvent))).all()) == 1


async def test_unknown_commerce_tenant_blocks_without_writes(seller_databases):
    from MAPstore.scripts.migrate_seller_shops import migrate_shops, SellerMigrationError
    from MAPstore.backend.domain.seller_models import SellerShop
    source, target, identity = seller_databases
    with pytest.raises(SellerMigrationError, match="identity"):
        await migrate_shops(source, target, identity,
                            {"version":1, "tenant_kinds":{"missing":"merchant"}}, mode="inspect")
    async with target.connect() as db:
        assert (await db.execute(select(SellerShop))).all() == []


@pytest.mark.parametrize("alias_kind", ["uri", "symlink", "hardlink"])
@pytest.mark.parametrize("aliased_owner", ["source", "identity"])
async def test_seller_rejects_connected_catalog_alias_before_any_copy(
        seller_databases, tmp_path, alias_kind, aliased_owner):
    from MAPstore.scripts.migrate_seller_shops import migrate_shops, SellerMigrationError
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    source, target, identity = seller_databases
    target_file = Path(target.url.database)
    if alias_kind == "uri":
        alias_url = f"sqlite+aiosqlite:///file:{target_file}?uri=true"
    else:
        alias_file = tmp_path / f"{alias_kind}.db"
        if alias_kind == "symlink":
            alias_file.symlink_to(target_file)
        else:
            alias_file.hardlink_to(target_file)
        alias_url = f"sqlite+aiosqlite:///{alias_file}"
    # Let an aliased identity connection otherwise satisfy tenant reconciliation.
    from MAPstore.identity.models import Tenant
    async with target.begin() as db:
        await db.run_sync(lambda conn: Tenant.__table__.create(conn))
        await db.execute(insert(Tenant), dict(id="merchant", name="Merchant", slug="merchant",
                                             commerce_kind="merchant", plan="free", settings={}))
    alias = create_async_engine(alias_url)
    try:
        with pytest.raises(SellerMigrationError, match="distinct"):
            await migrate_shops(alias if aliased_owner == "source" else source, target,
                                alias if aliased_owner == "identity" else identity,
                                {"version":1, "tenant_kinds":{"merchant":"merchant"}})
    finally:
        await alias.dispose()
    async with target.connect() as db:
        assert (await db.execute(select(SellerShop))).all() == []
        assert (await db.execute(select(SellerShopEvent))).all() == []


@pytest.mark.parametrize("manifest_json", [
    '{"version":1,"version":1,"tenant_kinds":{"merchant":"merchant"}}',
    '{"version":1,"tenant_kinds":{"merchant":"sensitive-discarded-kind"},'
    '"tenant_kinds":{"merchant":"merchant"}}',
    '{"version":1,"tenant_kinds":{"merchant":"sensitive-discarded-kind",'
    '"merchant":"merchant"}}',
])
async def test_seller_cli_rejects_duplicate_manifest_keys(seller_databases, tmp_path, manifest_json):
    source, target, identity = seller_databases
    manifest_file = tmp_path / "ambiguous.json"
    manifest_file.write_text(manifest_json, encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "MAPstore.scripts.migrate_seller_shops", "inspect",
        "--source-url", str(source.url), "--catalog-url", str(target.url),
        "--identity-url", str(identity.url), "--manifest", str(manifest_file),
    ], cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, timeout=30)
    assert result.returncode == 1, result.stdout
    assert json.loads(result.stdout)["ok"] is False
    assert "sensitive-discarded-kind" not in result.stdout + result.stderr


@pytest.mark.parametrize("field", ["created_at", "updated_at"])
async def test_seller_malformed_timestamp_is_safe_at_function_boundary(seller_databases, field):
    from MAPstore.scripts.migrate_seller_shops import migrate_shops, SellerMigrationError
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    source, target, identity = seller_databases
    sentinel = "sensitive-malformed-source-timestamp"
    async with source.begin() as db:
        await db.execute(text(f"UPDATE seller_shops SET {field}=:bad"), {"bad":sentinel})
    with pytest.raises(SellerMigrationError) as failure:
        await migrate_shops(source, target, identity,
                            {"version":1, "tenant_kinds":{"merchant":"merchant"}})
    assert sentinel not in str(failure.value)
    async with target.connect() as db:
        assert (await db.execute(select(SellerShop))).all() == []
        assert (await db.execute(select(SellerShopEvent))).all() == []


async def test_seller_source_stays_read_only_and_certificate_matches_actual_rows(seller_databases):
    from MAPstore.scripts.migrate_seller_shops import migrate_shops, SellerMigrationError, _FIELDS
    from MAPstore.identity.migrate import _fingerprint
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    source, target, identity = seller_databases
    source_file = Path(source.url.database)
    before = source_file.read_bytes()
    statements = []
    event.listen(source.sync_engine, "before_cursor_execute",
                 lambda _c, _cursor, statement, *_args: statements.append(statement))
    manifest = {"version":1, "tenant_kinds":{"merchant":"merchant"}}
    receipt = await migrate_shops(source, target, identity, manifest)
    async with source.connect() as db:
        table = await db.run_sync(lambda conn:Table("seller_shops", MetaData(), autoload_with=conn))
        rows = [dict(row) for row in (await db.execute(
            select(*[table.c[key] for key in _FIELDS]).order_by(table.c.id))).mappings()]
    assert receipt["source_fingerprint"] == _fingerprint(rows)
    manifest["reconciliation"] = {key:receipt[key] for key in ("source_fingerprint", "manifest_fingerprint")}
    dry = await migrate_shops(source, target, identity, manifest, mode="copy")
    assert dry["dry_run"] and not dry["verified"] and dry["inserted"] == 0
    async with target.connect() as db:
        assert (await db.execute(select(SellerShop))).all() == []
    copied = await migrate_shops(source, target, identity, manifest, mode="copy", dry_run=False)
    assert copied["inserted"] == 1 and copied["verified"]
    assert (await migrate_shops(source, target, identity, manifest, mode="verify"))["verified"]
    assert source_file.read_bytes() == before
    assert not any(sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER"))
                   for sql in statements)
    async with source.begin() as db:
        await db.execute(text("UPDATE seller_shops SET store_name='changed'"))
    with pytest.raises(SellerMigrationError, match="stale"):
        await migrate_shops(source, target, identity, manifest, mode="copy", dry_run=False)
    async with target.connect() as db:
        assert (await db.execute(select(SellerShop.__table__))).mappings().one()["store_name"] == "Merchant"
        assert len((await db.execute(select(SellerShopEvent))).all()) == 1
