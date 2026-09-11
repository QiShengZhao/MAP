"""Guards for the ORDER/ERP-only production schema release path."""
from __future__ import annotations

import ast

import pytest
import yaml
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from thor_platform import db_bindings as bind
from thor.scripts import commerce_schema_release as release


@pytest.mark.asyncio
async def test_owner_bootstraps_put_each_receipt_in_its_real_database(tmp_path):
    """A release mapping cannot create a refund/carrier receipt in its peer DB."""
    order_url = f"sqlite+aiosqlite:///{tmp_path}/order.db"
    erp_url = f"sqlite+aiosqlite:///{tmp_path}/erp.db"
    order = release.ReleaseTarget(bind.ORDER, order_url)
    erp = release.ReleaseTarget(bind.ERP, erp_url)
    order_engine = create_async_engine(order_url)
    erp_engine = create_async_engine(erp_url)
    try:
        async with order_engine.begin() as conn:
            await release._bootstrap_owner(conn, order)
        async with erp_engine.begin() as conn:
            await release._bootstrap_owner(conn, erp)

        async with order_engine.connect() as conn:
            order_tables = await conn.run_sync(
                lambda sync: set(inspect(sync).get_table_names()))
        async with erp_engine.connect() as conn:
            erp_tables = await conn.run_sync(
                lambda sync: set(inspect(sync).get_table_names()))

        assert "payment_refund_receipts" in order_tables
        assert "erp_yunexpress_booking_receipts" not in order_tables
        assert "erp_yunexpress_booking_receipts" in erp_tables
        assert "payment_refund_receipts" not in erp_tables
        assert order_tables == set(order.tables)
        assert erp_tables == set(erp.tables)
        assert not any(name.startswith("erp_agent_") for name in erp_tables)
    finally:
        await order_engine.dispose()
        await erp_engine.dispose()


@pytest.mark.asyncio
async def test_erp_release_leaves_legacy_agent_tables_unmanaged(tmp_path):
    """ERP's broad DB registry must not widen the ecommerce release scope."""
    url = f"sqlite+aiosqlite:///{tmp_path}/erp.db"
    target = release.ReleaseTarget(bind.ERP, url)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            # This is a real historical registry name, not a made-up unknown
            # table: TABLE_DB still routes it to ERP for Agent compatibility.
            await conn.execute(text('CREATE TABLE "erp_agent_runs" (id TEXT)'))
            await release._bootstrap_owner(conn, target)
            assert await release._legacy_tables(conn, target) == (
                "erp_agent_runs",)
        async with engine.connect() as conn:
            tables = await conn.run_sync(
                lambda sync: set(inspect(sync).get_table_names()))
        assert "erp_agent_runs" in tables
        assert "erp_agent_runs" not in target.tables
        assert "erp_agent_runs" not in target.tenant_tables
    finally:
        await engine.dispose()


class _PostgresStatementConnection:
    """Small async connection double for checking release DDL target names."""

    class _Dialect:
        name = "postgresql"

    dialect = _Dialect()

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, statement, _parameters=None):
        self.statements.append(str(statement))
        return []


@pytest.mark.asyncio
async def test_erp_release_rls_and_grants_exclude_legacy_agent_tables():
    """No release DDL may silently cross from commerce into ERP Agent data."""
    target = release.ReleaseTarget(bind.ERP, "postgresql+asyncpg://a:p@db/erp")
    conn = _PostgresStatementConnection()

    await release.apply_owner_scoped_rls(conn, target.tenant_tables)
    await release._grant_owner_runtime(conn, target)

    statements = "\n".join(conn.statements)
    assert '"erp_yunexpress_booking_receipts"' in statements
    for table in bind.tables_of(bind.ERP):
        if table.startswith("erp_agent_"):
            assert f'"{table}"' not in statements


@pytest.mark.asyncio
async def test_owner_bootstrap_reports_but_never_prunes_legacy_tables(tmp_path):
    """A legacy Agent table is outside this runner's mutation/verification set."""
    url = f"sqlite+aiosqlite:///{tmp_path}/order.db"
    target = release.ReleaseTarget(bind.ORDER, url)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await release._bootstrap_owner(conn, target)
            await conn.execute(text('CREATE TABLE "legacy_agent_audit" (id TEXT)'))
            # A subsequent owner bootstrap remains additive and must leave the
            # unknown table exactly as it found it.
            await release._bootstrap_owner(conn, target)
            assert await release._legacy_tables(conn, target) == (
                "legacy_agent_audit",)
        async with engine.connect() as conn:
            assert await conn.run_sync(
                lambda sync: inspect(sync).has_table("legacy_agent_audit"))
    finally:
        await engine.dispose()


def test_release_runner_rejects_shared_platform_or_agent_connection_env(monkeypatch):
    monkeypatch.setenv("ORDER_DATABASE_ADMIN_URL", "postgresql+asyncpg://a:p@db/order")
    monkeypatch.setenv("ERP_DATABASE_ADMIN_URL", "postgresql+asyncpg://a:p@db/erp")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://agent:p@db/platform")

    with pytest.raises(release.CommerceSchemaReleaseError,
                       match="DATABASE_URL must be empty"):
        release.load_targets([])


def test_release_runner_rejects_same_physical_order_and_erp_database(monkeypatch):
    for key in release._FORBIDDEN_CONNECTION_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DB_ALLOW_SHARED_FALLBACK", "false")
    monkeypatch.setenv("ORDER_DATABASE_ADMIN_URL", "postgresql+asyncpg://order:p@db/commerce")
    monkeypatch.setenv("ERP_DATABASE_ADMIN_URL", "postgresql+asyncpg://erp:p@db/commerce")

    with pytest.raises(release.CommerceSchemaReleaseError,
                       match="same physical database"):
        release.load_targets([])


def test_release_runner_allows_safe_single_owner_target(monkeypatch):
    for key in release._FORBIDDEN_CONNECTION_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DB_ALLOW_SHARED_FALLBACK", "false")
    monkeypatch.setenv("ORDER_DATABASE_ADMIN_URL", "postgresql+asyncpg://order:p@db/shop_order")
    monkeypatch.delenv("ERP_DATABASE_ADMIN_URL", raising=False)

    targets = release.load_targets([bind.ORDER])

    assert [(target.domain, target.runtime_role) for target in targets] == [
        (bind.ORDER, "order_runtime"),
    ]


def test_release_runner_has_no_agent_or_global_migration_imports():
    """The commerce runner must remain deployable without Agent source/code."""
    path = release.BACKEND / "scripts" / "commerce_schema_release.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {
        node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any(name.startswith(("thor.engine.", "thor.execution.",
                                    "thor.intelligence."))
                   for name in imported)
    assert not any(name == "thor.domain" or name.startswith("thor.domain.")
                   for name in imported)
    assert "alembic" not in imported


def test_compose_exposes_only_the_commerce_owner_release_profile():
    compose_path = release.REPOSITORY / "docker-compose.yml"
    services = yaml.safe_load(compose_path.read_text(encoding="utf-8"))["services"]
    assert "db-migrate" not in services
    assert services["platform-db-migrate"]["profiles"] == ["platform-tools"]

    runner = services["commerce-schema-release"]
    assert runner["profiles"] == ["commerce-release"]
    assert "env_file" not in runner
    assert runner["command"] == [
        "python", "scripts/commerce_schema_release.py", "apply-and-verify"]
    environment = runner["environment"]
    for key in release._FORBIDDEN_CONNECTION_ENV:
        assert environment[key] == ""
    assert environment["ORDER_DATABASE_ADMIN_URL"] == "${ORDER_DATABASE_ADMIN_URL:-}"
    assert environment["ERP_DATABASE_ADMIN_URL"] == "${ERP_DATABASE_ADMIN_URL:-}"
    assert environment["DB_ALLOW_SHARED_FALLBACK"] == "false"
    assert set(runner["depends_on"]) == {"shop-order-db", "shop-erp-db"}


def test_k8s_commerce_release_job_has_no_platform_or_agent_secret():
    path = release.REPOSITORY / "thor/deploy/k8s-shop.yaml"
    documents = [item for item in yaml.safe_load_all(path.read_text(encoding="utf-8"))
                 if item]
    job = next(item for item in documents
               if item.get("kind") == "Job"
               and item["metadata"]["name"] == "commerce-schema-release")
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["image"].endswith("map-shop-order:latest")
    assert container["command"] == [
        "python", "scripts/commerce_schema_release.py", "apply-and-verify"]
    assert "envFrom" not in container
    environment = {item["name"]: item for item in container["env"]}
    for key in release._FORBIDDEN_CONNECTION_ENV:
        assert environment[key] == {"name": key, "value": ""}
    for key in ("ORDER_DATABASE_ADMIN_URL", "ERP_DATABASE_ADMIN_URL"):
        assert environment[key]["valueFrom"]["secretKeyRef"] == {
            "name": "commerce-schema-release-env", "key": key}


def test_shop_order_release_image_contains_only_the_scoped_runner_dependencies():
    dockerfile = (release.REPOSITORY / "MAPstore/services/Dockerfile.microservice").read_text(
        encoding="utf-8")
    order_stage = dockerfile.split("FROM shop_runtime AS shop_order", 1)[1]
    assert "commerce_schema_release.py" in order_stage
    assert "receipt_storage_guards.py" in order_stage
    assert "thor/platform/infra/owned_schema.py" in dockerfile
    assert "MAPstore/backend/__init__.py" in dockerfile


def test_release_runner_keeps_the_complete_commerce_package_ahead_of_repo_root():
    """The slim `/srv/MAPstore` tree cannot shadow `/srv/backend/MAPstore`."""
    source = (release.BACKEND / "scripts" / "commerce_schema_release.py").read_text(
        encoding="utf-8")
    assert source.index("sys.path.insert(0, str(REPOSITORY))") < source.index(
        "sys.path.insert(0, str(BACKEND))")


def test_release_verifier_accepts_a_full_table_unique_index_for_legacy_shape():
    """A 0153-style unique index enforces the same checkout invariant."""
    order = release.Base.metadata.tables["orders"]
    constraint = next(
        item for item in order.constraints
        if getattr(item, "name", None) == "uq_orders_checkout_idempotency_key"
    )
    assert release._has_unique_invariant(
        set(),
        [{
            "name": "uq_orders_checkout_idempotency_key",
            "unique": True,
            "column_names": ["checkout_idempotency_key"],
            "dialect_options": {},
        }],
        constraint,
    )
    assert not release._has_unique_invariant(
        set(),
        [{
            "name": "partial_checkout_key",
            "unique": True,
            "column_names": ["checkout_idempotency_key"],
            "dialect_options": {"postgresql_where": "status = 'paid'"},
        }],
        constraint,
    )
