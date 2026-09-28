import asyncio
import ast
import hashlib
import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from MAPstore.core.db_bindings import CATALOG, ERP, ORDER, SUPPORT
from MAPstore.scripts.commerce_migration_baselines import (
    render_baselines,
    write_baselines,
)
from MAPstore.scripts.commerce_migrate import (
    _config_for,
    _preflight_upgrade,
    compare_owner_schema,
    _schema_objects,
    MigrationTarget,
    resolve_migration_target,
    verify_owner_security,
    validate_existing_revision,
)
from alembic import command
from alembic.script import ScriptDirectory


def test_commerce_baselines_are_static_and_partitioned_by_database_owner():
    rendered = render_baselines()
    assert set(rendered) == {CATALOG, SUPPORT, ORDER, ERP}

    for domain, source in rendered.items():
        assert f'revision = "commerce_{domain}_0001"' in source
        assert "down_revision = None" in source
        assert "from MAPstore" not in source
        assert "from thor" not in source
        ast.parse(source)

    catalog_tables = set(re.findall(
        r"op\.create_table\(['\"]([^'\"]+)['\"]", rendered[CATALOG]))
    support_tables = set(re.findall(
        r"op\.create_table\(['\"]([^'\"]+)['\"]", rendered[SUPPORT]))
    order_tables = set(re.findall(
        r"op\.create_table\(['\"]([^'\"]+)['\"]", rendered[ORDER]))
    erp_tables = set(re.findall(
        r"op\.create_table\(['\"]([^'\"]+)['\"]", rendered[ERP]))

    assert len(catalog_tables) == 33
    assert len(support_tables) == 4
    assert len(order_tables) == 33
    assert len(erp_tables) == 87
    assert not (catalog_tables & support_tables | catalog_tables & order_tables
                | catalog_tables & erp_tables | support_tables & order_tables
                | support_tables & erp_tables | order_tables & erp_tables)


def test_catalog_baseline_contains_search_and_owner_security_ddl():
    catalog = render_baselines()[CATALOG]
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in catalog
    assert "search_vector tsvector" in catalog
    assert "GENERATED ALWAYS" in catalog
    assert "marketplace_public_read" in catalog
    assert "platform_mapping_write" in catalog
    assert "tenant_isolation" in catalog


def test_checked_in_baselines_match_the_static_renderer():
    assert write_baselines(check=True)


def test_frozen_0001_baseline_bytes_are_unchanged():
    root = Path(__file__).resolve().parents[2] / "MAPstore" / "migrations"
    expected = {
        CATALOG: "e420e3a0229cab5d4ba9e81ae856b9d57e8aaceba09d59b44593e1db21d6d940",
        SUPPORT: "7bb58b15b8b7561a35d170a2ead9543d2f53d6a81b5abf5463d1820d070c016c",
        ORDER: "819c03af96b1c5e8ab0586f3fcff024f63c066e77643a824c7e377074791e6cc",
        ERP: "85039d55c103ab1b4ac7da3350ddfb6549d821c62cdc000e13f26bca5793f584",
    }
    for domain, sha256 in expected.items():
        baseline = root / domain / "versions" / f"commerce_{domain}_0001_initial.py"
        assert hashlib.sha256(baseline.read_bytes()).hexdigest() == sha256


def test_migration_target_requires_only_the_selected_domain_admin_url():
    env = {
        "COMMERCE_MIGRATION_DOMAIN": ORDER,
        "ORDER_DATABASE_ADMIN_URL": "postgresql+asyncpg://u:p@db/order",
    }
    target = resolve_migration_target(env)
    assert target.domain == ORDER
    assert target.url == env["ORDER_DATABASE_ADMIN_URL"]

    with_legacy_fallback = {**env, "DATABASE_ADMIN_URL": "postgresql://db/legacy"}
    try:
        resolve_migration_target(with_legacy_fallback)
    except ValueError as exc:
        assert "DATABASE_ADMIN_URL" in str(exc)
    else:
        raise AssertionError("generic admin URL must fail closed")

    with_foreign_domain = {**env, "ERP_DATABASE_ADMIN_URL": "postgresql://db/erp"}
    try:
        resolve_migration_target(with_foreign_domain)
    except ValueError as exc:
        assert "ERP_DATABASE_ADMIN_URL" in str(exc)
    else:
        raise AssertionError("a migration must not receive sibling DB credentials")

    with_sibling_runtime_url = {**env, "CATALOG_DATABASE_URL": "postgresql://db/catalog"}
    try:
        resolve_migration_target(with_sibling_runtime_url)
    except ValueError as exc:
        assert "CATALOG_DATABASE_URL" in str(exc)
    else:
        raise AssertionError("a migration process must not receive runtime DB URLs")


def test_legacy_unversioned_database_cannot_be_silently_stamped_as_baseline():
    validate_existing_revision(set(), (), known_revisions={"commerce_order_0001"})
    validate_existing_revision(
        {("public", "orders"), ("public", "alembic_version")},
        ("commerce_order_0001",),
        known_revisions={"commerce_order_0001"},
    )
    try:
        validate_existing_revision(
            {("public", "orders")}, (),
            known_revisions={"commerce_order_0001"},
        )
    except ValueError as exc:
        assert "non-empty" in str(exc)
        assert "adoption" in str(exc)
    else:
        raise AssertionError("unversioned data must never be auto-stamped")

    try:
        validate_existing_revision(
            {("public", "alembic_version")}, ("legacy_0214",),
            known_revisions={"commerce_order_0001"},
        )
    except ValueError as exc:
        assert "history" in str(exc)
    else:
        raise AssertionError("a sibling/legacy revision must not be accepted")

    try:
        validate_existing_revision(
            {("public", "legacy_view")}, (),
            known_revisions={"commerce_order_0001"},
        )
    except ValueError as exc:
        assert "non-empty" in str(exc)
    else:
        raise AssertionError("a schema containing only a view is not an empty database")


def test_migration_target_rejects_foreign_adoption_and_future_owner_credentials():
    env = {"COMMERCE_MIGRATION_DOMAIN": ORDER,
           "ORDER_DATABASE_ADMIN_URL": "postgresql+asyncpg://u:p@db/order"}
    for key in ("THOR_ADOPTION_DATABASE_ADMIN_URL", "FUTURE_OWNER_DATABASE_URL"):
        with pytest.raises(ValueError, match=key):
            resolve_migration_target({**env, key: "postgresql://other/foreign"})


def test_versioned_database_missing_owned_baseline_table_is_rejected():
    try:
        validate_existing_revision(
            {("public", "alembic_version"), ("public", "orders")},
            ("commerce_order_0001",),
            known_revisions={"commerce_order_0001"},
            expected_tables={"orders", "order_lines"},
        )
    except ValueError as exc:
        assert "order_lines" in str(exc)
        assert "schema" in str(exc)
    else:
        raise AssertionError(
            "a known Alembic version must not hide an incomplete owner schema")


def test_owner_schema_comparison_detects_model_drift_without_cross_owner_noise():
    engine = create_engine("sqlite://")
    try:
        from MAPstore.scripts.commerce_migration_baselines import _owner_tables
        from MAPstore.scripts.commerce_schema_release import Base

        names = set(_owner_tables()[ORDER])
        with engine.begin() as connection:
            Base.metadata.create_all(
                connection,
                tables=[Base.metadata.tables[name] for name in sorted(names)],
            )
            assert compare_owner_schema(connection, ORDER) == []
            connection.exec_driver_sql('ALTER TABLE "orders" DROP COLUMN "updated_at"')
            differences = compare_owner_schema(connection, ORDER)
            assert differences
            assert any("updated_at" in str(difference) for difference in differences)
    finally:
        engine.dispose()


def test_catalog_migration_security_check_includes_rls_and_catalog_policies(monkeypatch):
    import MAPstore.core.owned_schema as owned_schema
    import MAPstore.services.shop_catalog.schema_security as catalog_security
    import MAPstore.scripts.commerce_audit_contract as audit_contract

    captured = {}
    from sqlalchemy.dialects.postgresql import dialect as pg_dialect

    class Connection:
        dialect = pg_dialect()

        async def run_sync(self, function, *args):
            return function(self, *args)

    async def rls_issues(connection, names, **expectations):
        captured["owner_tables"] = set(names)
        captured["expectations"] = expectations
        return ["products: policy definition differs from frozen contract"]

    async def role_issues(connection, names):
        captured["roles"] = set(names)
        return ["runtime role catalog_runtime has elevated flags"]

    monkeypatch.setattr(owned_schema, "owner_scoped_rls_issues", rls_issues)
    monkeypatch.setattr(owned_schema, "runtime_role_issues", role_issues)
    monkeypatch.setattr(catalog_security, "search_schema_issues",
                        lambda bind: ["search vector mismatch"])
    monkeypatch.setattr(catalog_security, "public_catalog_schema_issues",
                        lambda bind: ["public policy mismatch"])
    monkeypatch.setattr(catalog_security, "category_mapping_security_issues",
                        lambda bind: ["mapping policy mismatch"])
    def audit_issues(bind, owner):
        captured["audit_owner"] = owner
        return ["immutable audit trigger mismatch"]

    monkeypatch.setattr(audit_contract, "audit_trigger_issues_sync", audit_issues)

    issues = asyncio.run(verify_owner_security(Connection(), CATALOG))
    assert set(issues) == {
        "products: policy definition differs from frozen contract",
        "runtime role catalog_runtime has elevated flags",
        "search vector mismatch",
        "public policy mismatch",
        "mapping policy mismatch",
        "immutable audit trigger mismatch",
    }
    assert "platform_category_mappings" in captured["owner_tables"]
    policies = captured["expectations"]["expected_policies"]
    assert set(policies) == captured["owner_tables"]
    for name in ("products", "product_variants", "product_reviews"):
        assert set(policies[name]) == {"tenant_isolation", "marketplace_public_read"}
        assert policies[name]["marketplace_public_read"]["command"] == "SELECT"
    assert set(policies["platform_category_mappings"]) == {
        "platform_mapping_read", "platform_mapping_write"}
    assert captured["roles"] == {"catalog_runtime", "catalog_platform_mapping_runtime"}
    assert captured["audit_owner"] == CATALOG


def test_order_migration_security_check_requires_receipt_hardening(monkeypatch):
    import MAPstore.core.owned_schema as owned_schema
    import MAPstore.backend.domain.receipt_storage_guards as receipt_guards
    import MAPstore.scripts.commerce_audit_contract as audit_contract

    audit_owners = []
    from sqlalchemy.dialects.postgresql import dialect as pg_dialect

    class Connection:
        dialect = pg_dialect()

        async def run_sync(self, function, *args):
            return function(self, *args)

    async def no_rls_issues(connection, names, **expectations):
        assert set(expectations["expected_policies"]) == set(names)
        return []

    async def no_role_issues(connection, names):
        assert set(names) == {"order_runtime"}
        return []

    async def missing_receipt_hardening(connection, domain):
        return {"ok": False, "tables": [{"table": "payment_refund_receipts"}]}

    monkeypatch.setattr(owned_schema, "owner_scoped_rls_issues", no_rls_issues)
    monkeypatch.setattr(owned_schema, "runtime_role_issues", no_role_issues)
    monkeypatch.setattr(receipt_guards, "verify_receipt_hardening",
                        missing_receipt_hardening)
    def audit_issues(bind, owner):
        audit_owners.append(owner)
        return ["immutable order audit trigger mismatch"]

    monkeypatch.setattr(audit_contract, "audit_trigger_issues_sync", audit_issues)

    issues = asyncio.run(verify_owner_security(Connection(), ORDER))
    assert any("receipt hardening" in issue for issue in issues)
    assert "immutable order audit trigger mismatch" in issues
    assert audit_owners == [ORDER]


def _install_preflight_fakes(monkeypatch, tables, *, revision="commerce_order_0002"):
    from MAPstore.scripts import commerce_migrate as migrations

    class Inspector:
        def get_schema_names(self):
            return ["public"]

        def get_table_names(self, *, schema):
            return sorted(tables)

        def get_view_names(self, *, schema):
            return []

        def get_materialized_view_names(self, *, schema):
            return []

        def get_sequence_names(self, *, schema):
            return []

    class Result:
        def scalars(self):
            return self

        def all(self):
            return [revision]

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def run_sync(self, function, *args):
            return function(self, *args)

        async def execute(self, statement):
            return Result()

    class Engine:
        def connect(self):
            return Connection()

        async def dispose(self):
            return None

    monkeypatch.setattr(migrations, "inspect", lambda connection: Inspector())
    monkeypatch.setattr(migrations, "create_async_engine", lambda url: Engine())


def test_online_preflight_checks_tables_schema_drift_and_security(monkeypatch):
    from MAPstore.scripts import commerce_migrate as migrations
    from MAPstore.scripts.commerce_migration_baselines import _owner_tables

    tables = set(_owner_tables()[ORDER]) | {"alembic_version"}
    _install_preflight_fakes(monkeypatch, tables)
    calls = []
    monkeypatch.setattr(migrations, "compare_owner_schema",
                        lambda connection, domain: calls.append(("schema", domain)) or [])

    async def security(connection, domain):
        calls.append(("security", domain))
        return []

    async def policy_security(connection, domain, *, revision):
        calls.append(("policy_security", domain, revision))
        return []

    monkeypatch.setattr(migrations, "verify_owner_security", security)
    monkeypatch.setattr(migrations, "verify_owner_policy_security", policy_security)
    asyncio.run(_preflight_upgrade(
        MigrationTarget(ORDER, "postgresql+asyncpg://u:p@db/order"),
        _config_for(ORDER),
    ))
    assert calls == [("policy_security", ORDER, "commerce_order_0002"),
                     ("schema", ORDER), ("security", ORDER)]


def test_online_preflight_rejects_missing_owner_table_before_schema_check(monkeypatch):
    from MAPstore.scripts import commerce_migrate as migrations
    from MAPstore.scripts.commerce_migration_baselines import _owner_tables

    tables = set(_owner_tables()[ORDER]) | {"alembic_version"}
    tables.remove("orders")
    _install_preflight_fakes(monkeypatch, tables)
    monkeypatch.setattr(migrations, "compare_owner_schema",
                        lambda connection, domain: pytest.fail(
                            "schema diff ran before table check"))

    with pytest.raises(ValueError, match="incomplete owner schema"):
        asyncio.run(_preflight_upgrade(
            MigrationTarget(ORDER, "postgresql+asyncpg://u:p@db/order"),
            _config_for(ORDER),
        ))


def test_online_preflight_prior_revision_uses_frozen_schema_and_security(monkeypatch):
    from MAPstore.scripts import _commerce_adoption, commerce_migrate as migrations
    from MAPstore.scripts.commerce_adopt import load_contract

    revision = "commerce_order_0001"
    cfg = _config_for(ORDER)
    prior = load_contract(ORDER, revision=revision, config=cfg)
    assert "order_management_audits" not in prior.metadata.tables
    _install_preflight_fakes(monkeypatch, set(prior.metadata.tables) | {"alembic_version"},
                             revision=revision)
    monkeypatch.setattr(migrations, "compare_owner_schema",
                        lambda *args: pytest.fail("prior revision compared to latest metadata"))
    async def latest_security(*args):
        pytest.fail("prior revision used latest security expectations")

    monkeypatch.setattr(migrations, "verify_owner_security", latest_security)
    calls, issues = [], []
    policy_calls = []
    async def frozen_policy_security(connection, owner, *, revision):
        policy_calls.append((owner, revision))
        return []

    monkeypatch.setattr(migrations, "verify_owner_policy_security", frozen_policy_security)
    def reconcile(connection, contract, *, hash_data):
        calls.append((contract.owner, contract.target_revision, hash_data))
        assert set(contract.metadata.tables) == set(prior.metadata.tables)
        return {"issues": list(issues)}

    monkeypatch.setattr(_commerce_adoption, "_inspect", reconcile)
    target = MigrationTarget(ORDER, "postgresql+asyncpg://u:p@db/order")
    asyncio.run(_preflight_upgrade(target, cfg))
    assert calls == [(ORDER, revision, False)]
    issues.append({"code": "policy", "path": "public.orders"})
    with pytest.raises(ValueError, match="prior.*schema/security"):
        asyncio.run(_preflight_upgrade(target, cfg))
    assert calls == [(ORDER, revision, False)] * 2
    assert policy_calls == [(ORDER, revision)] * 2


def test_migration_preflight_counts_views_materialized_views_and_sequences():
    class Inspector:
        def get_table_names(self, *, schema):
            return []

        def get_view_names(self, *, schema):
            return ["legacy_view"]

        def get_materialized_view_names(self, *, schema):
            return ["legacy_materialized_view"]

        def get_sequence_names(self, *, schema):
            return ["legacy_sequence"]

    assert _schema_objects(Inspector(), ["public"]) == {
        ("public", "legacy_view"),
        ("public", "legacy_materialized_view"),
        ("public", "legacy_sequence"),
    }


def test_each_owner_has_one_independent_alembic_head():
    expected = {
        CATALOG: "commerce_catalog_0002",
        SUPPORT: "commerce_support_0001",
        ORDER: "commerce_order_0002",
        ERP: "commerce_erp_0001",
    }
    for domain, revision in expected.items():
        script = ScriptDirectory.from_config(_config_for(domain))
        assert script.get_heads() == [revision]


def test_offline_upgrade_renders_the_selected_owner_without_connecting(
        monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_ALLOW_SHARED_FALLBACK", "false")
    expected = {CATALOG: 36, SUPPORT: 4, ORDER: 34, ERP: 87}
    unrelated = {CATALOG: "orders", SUPPORT: "products",
                 ORDER: "products", ERP: "orders"}
    for domain, table_count in expected.items():
        variable = f"{domain.upper()}_DATABASE_ADMIN_URL"
        monkeypatch.setenv("COMMERCE_MIGRATION_DOMAIN", domain)
        monkeypatch.setenv(
            variable, f"postgresql+asyncpg://migration:placeholder@localhost/{domain}")
        for sibling in {CATALOG, SUPPORT, ORDER, ERP} - {domain}:
            monkeypatch.delenv(f"{sibling.upper()}_DATABASE_ADMIN_URL", raising=False)
        command.upgrade(_config_for(domain), "head", sql=True)
        output = capsys.readouterr().out
        assert output.count("CREATE TABLE") == table_count + 1  # alembic_version
        assert f"CREATE TABLE {unrelated[domain]}" not in output
        head = ScriptDirectory.from_config(_config_for(domain)).get_current_head()
        assert head in output
