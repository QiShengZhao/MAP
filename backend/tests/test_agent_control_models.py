"""3J0-4 Agent Control Plane persistence and logical-db boundaries."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.dialects import postgresql

from app.domain.agent_control_models import (
    AccessPolicy,
    AgentBinding,
    Application,
    Capability,
    Connector,
    DataSource,
)
from app.infra.db_bindings import AGENT_CONTROL, TABLE_DB, db_of, tables_of


def _app(**changes):
    values = dict(
        application_id="app-1", tenant_id="tenant-1", env="sim", version="1.0.0",
        name="Demo", contract_version="3J0", status="active",
        manifest_json={"application_id": "app-1"},
    )
    values.update(changes)
    return Application(**values)


def _cap(**changes):
    values = dict(
        application_id="app-1", tenant_id="tenant-1", env="sim", version="1.0.0",
        name="orders.read", access="read", operation_scope=["orders.read"],
        risk_level="low", status="active",
    )
    values.update(changes)
    return Capability(**values)


def _connector(**changes):
    values = dict(
        connector_id="erp", tenant_id="tenant-1", env="sim", version="1.0.0",
        protocol="http_api", endpoint="https://erp.example/v1",
        secret_ref="vault://tenant-1/erp", config={"region": "test"},
    )
    values.update(changes)
    return Connector(**values)


def _source(**changes):
    values = dict(
        source_id="orders", connector_id="erp", tenant_id="tenant-1",
        env="sim", version="1.0.0", protocol="http_api",
        endpoint="https://erp.example/v1/orders",
        data_classification="confidential", access_mode="read_only",
        secret_ref="vault://tenant-1/erp",
    )
    values.update(changes)
    return DataSource(**values)


def _policy(**changes):
    values = dict(
        policy_id="policy-1", application_id="app-1", tenant_id="tenant-1",
        env="sim", version="1.0.0", effect="allow",
        operation_scope=["orders.read"], resource_scope=["orders"],
        status="active",
    )
    values.update(changes)
    return AccessPolicy(**values)


def _binding(**changes):
    values = dict(
        binding_id="binding-1", tenant_id="tenant-1", env="sim", version="1.0.0",
        application_id="app-1", capability_name="orders.read",
        capability_version="1.0.0", data_source_id="orders", policy_id="policy-1",
        operation_scope=["orders.read"],
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        status="active",
    )
    values.update(changes)
    return AgentBinding(**values)


def test_control_plane_has_six_tables_and_dedicated_logical_database():
    expected = {
        "agent_control_applications", "agent_control_capabilities",
        "agent_control_data_sources", "agent_control_connectors",
        "agent_control_bindings", "agent_control_access_policies",
    }
    assert set(tables_of(AGENT_CONTROL)) >= expected
    for table in expected:
        assert TABLE_DB[table] == AGENT_CONTROL
    assert db_of(Application) == AGENT_CONTROL
    assert db_of(AgentBinding) == AGENT_CONTROL


@pytest.mark.parametrize("model_factory", [
    lambda: _app(status="unknown"),
    lambda: _cap(risk_level="unknown"),
    lambda: _connector(protocol="unknown"),
    lambda: _source(data_classification="unknown"),
    lambda: _policy(effect="unknown"),
    lambda: _binding(status="unknown"),
])
def test_unknown_enums_and_fields_fail_loud(model_factory):
    with pytest.raises(ValueError, match="unsupported"):
        model_factory()
    with pytest.raises(TypeError, match="unknown control-plane fields"):
        _app(not_a_field=True)


def test_secret_ref_and_nested_config_never_accept_bare_credentials():
    with pytest.raises(ValueError, match="secret_ref"):
        _connector(secret_ref="sk-live-raw-token")
    with pytest.raises(ValueError, match="inline credential"):
        _connector(config={"api_key": "raw-token"})
    with pytest.raises(ValueError, match="secret_ref"):
        _source(secret_ref="password=hunter2")


def test_capability_write_and_high_risk_constraints_fail_loud():
    with pytest.raises(ValueError, match="idempotency"):
        _cap(access="write")
    with pytest.raises(ValueError, match="approval"):
        _cap(access="write", risk_level="critical", idempotency_key="idem")
    with pytest.raises(ValueError, match="approval_role"):
        _cap(approval_required=True)


async def test_scoped_graph_persists_and_binding_composite_fks_prevent_cross_scope(
        db_session):
    db_session.add_all([_app(), _cap(), _connector(), _source(), _policy()])
    await db_session.commit()
    binding = _binding()
    db_session.add(binding)
    await db_session.commit()
    assert await db_session.scalar(select(AgentBinding)) is not None

    # Cross-scope rejection is asserted from the composite FK metadata below;
    # this fixture's SQLite compatibility connection does not enable FK
    # enforcement globally, so do not mistake a disabled SQLite pragma for a
    # missing database constraint.


async def test_binding_requires_timezone_expiry_and_revocation_status(db_session):
    db_session.add_all([_app(), _cap(), _connector(), _source(), _policy()])
    await db_session.commit()
    with pytest.raises(ValueError, match="timezone"):
        _binding(expires_at=datetime.utcnow())
    with pytest.raises(ValueError, match="revoked"):
        _binding(revoked=True, status="active")


def test_schema_has_composite_foreign_keys_and_rls_migration_hook():
    for model in (Capability, DataSource, AccessPolicy, AgentBinding):
        foreign_keys = {
            tuple(constraint.column_keys)
            for constraint in model.__table__.constraints
            if constraint.__class__.__name__ == "ForeignKeyConstraint"
        }
        assert foreign_keys, model.__name__
        assert any("tenant_id" in columns and "env" in columns
                   for columns in foreign_keys)
    migration = Path(__file__).parents[1] / "alembic/versions/20260823_0149_agent_control_plane.py"
    source = migration.read_text()
    assert 'revision: str = "0149"' in source
    assert 'down_revision: Union[str, None] = "0148"' in source
    assert "op.execute(_AGENT_CONTROL_RLS_SQL)" in source
    assert "from app.infra.db import RLS_SQL" not in source
    assert "FOR t IN" not in source
    assert "information_schema.tables" in source
    assert "information_schema.columns" not in source
    assert "approval_required = 1" not in source
    assert "approval_required = 0" not in source
    assert "revoked = 0" not in source
    for table in (
        "agent_control_applications", "agent_control_capabilities",
        "agent_control_connectors", "agent_control_data_sources",
        "agent_control_access_policies", "agent_control_bindings",
    ):
        assert table in source
    for model in (Application, Capability, Connector, DataSource,
                  AccessPolicy, AgentBinding):
        for constraint in model.__table__.constraints:
            if constraint.__class__.__name__ == "CheckConstraint":
                assert constraint.name in source, (model.__name__, constraint.name)


def test_boolean_checks_compile_for_postgresql_without_integer_comparisons():
    checks = []
    for model in (Capability, AccessPolicy, AgentBinding):
        checks.extend(
            str(constraint.sqltext.compile(dialect=postgresql.dialect()))
            for constraint in model.__table__.constraints
            if constraint.__class__.__name__ == "CheckConstraint"
        )
    rendered = "\n".join(checks)
    assert "approval_required = 1" not in rendered
    assert "approval_required = 0" not in rendered
    assert "revoked = 0" not in rendered
    assert "approval_required IS TRUE" in rendered
    assert "approval_required IS FALSE" in rendered
    assert "revoked IS FALSE" in rendered


def test_erp_and_admin_do_not_import_control_plane_orm():
    backend_root = Path(__file__).parents[1]
    repo_root = Path(__file__).parents[2]
    paths = [repo_root / "MAPstore/services/shop_erp",
             backend_root / "app/api/routes_admin.py"]
    for path in paths:
        files = path.rglob("*.py") if path.is_dir() else (path,)
        for candidate in files:
            source = candidate.read_text()
            assert "agent_control_models" not in source, candidate
            assert "agent.control_plane" not in source, candidate
