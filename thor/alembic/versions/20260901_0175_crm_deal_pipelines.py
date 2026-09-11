"""Add tenant-owned CRM deal pipelines and ordered stages."""
from typing import Sequence, Union
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0175"
down_revision: Union[str, None] = "0174"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OWNERSHIP_TABLE = "_alembic_owned_objects_0175"
PIPELINES = "crm_pipelines"
STAGES = "crm_pipeline_stages"
DEALS = "crm_deals"
DEAL_COLUMN = "crm_deals.pipeline_id"
HISTORY = "crm_deal_stage_history"
HISTORY_COLUMN = "crm_deal_stage_history.pipeline_id"
HISTORY_FROM_PIPELINE_COLUMN = "crm_deal_stage_history.from_pipeline_id"
HISTORY_TO_PIPELINE_COLUMN = "crm_deal_stage_history.to_pipeline_id"

DEFAULT_STAGES = (
    ("qualification", "Qualification", 10, 1000, "pipeline", False, "open"),
    ("discovery", "Discovery", 20, 2500, "pipeline", False, "open"),
    ("proposal", "Proposal", 30, 5000, "best_case", False, "open"),
    ("negotiation", "Negotiation", 40, 7500, "commit", False, "open"),
    ("closed_won", "Closed won", 50, 10000, "closed", True, "won"),
    ("closed_lost", "Closed lost", 60, 0, "omitted", True, "lost"),
)


def _ensure_ownership(bind) -> None:
    if not sa.inspect(bind).has_table(OWNERSHIP_TABLE):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def _record(bind, object_type: str, object_name: str) -> None:
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    bind.execute(owned.insert().values(
        revision=revision, object_type=object_type, object_name=object_name))


def _tenants(bind) -> set[str]:
    result: set[str] = set()
    inspector = sa.inspect(bind)
    for table in ("crm_accounts", "crm_contacts", DEALS, PIPELINES):
        if inspector.has_table(table):
            result.update(str(row[0]) for row in bind.execute(
                sa.text(f"SELECT DISTINCT tenant_id FROM {table} "
                        "WHERE tenant_id IS NOT NULL AND trim(tenant_id) <> ''")))
    return result


def upgrade() -> None:
    bind = op.get_bind()
    default_true = "TRUE" if bind.dialect.name == "postgresql" else "1"
    _ensure_ownership(bind)
    inspector = sa.inspect(bind)

    if not inspector.has_table(PIPELINES):
        op.create_table(
            PIPELINES,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("name", sa.String(128), nullable=False, server_default=""),
            sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("archived_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("tenant_id", "name",
                                name="uq_crm_pipelines_tenant_name"),
        )
        _record(bind, "table", PIPELINES)
    inspector = sa.inspect(bind)
    for name, columns in (
        ("ix_crm_pipelines_tenant_id", ["tenant_id"]),
        ("ix_crm_pipelines_tenant_default", ["tenant_id", "is_default"]),
    ):
        if name not in {item["name"] for item in inspector.get_indexes(PIPELINES)}:
            op.create_index(name, PIPELINES, columns)
            _record(bind, "index", name)

    inspector = sa.inspect(bind)
    if not inspector.has_table(STAGES):
        op.create_table(
            STAGES,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("pipeline_id", sa.String(36), nullable=False),
            sa.Column("key", sa.String(32), nullable=False),
            sa.Column("name", sa.String(128), nullable=False, server_default=""),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("probability_bps", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("forecast_category", sa.String(16), nullable=False,
                      server_default="pipeline"),
            sa.Column("is_closed", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("closed_state", sa.String(8), nullable=False, server_default="open"),
            sa.Column("archived_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("tenant_id", "pipeline_id", "key",
                                name="uq_crm_pipeline_stages_tenant_pipeline_key"),
            sa.CheckConstraint(
                "probability_bps >= 0 AND probability_bps <= 10000",
                name="ck_crm_pipeline_stage_probability"),
            sa.CheckConstraint("closed_state IN ('open', 'won', 'lost')",
                               name="ck_crm_pipeline_stage_closed_state"),
            sa.CheckConstraint(
                "(closed_state = 'open' AND is_closed = false) OR "
                "(closed_state <> 'open' AND is_closed = true)",
                name="ck_crm_pipeline_stage_closed_consistency"),
            sa.CheckConstraint(
                "closed_state <> 'won' OR "
                "(probability_bps = 10000 AND forecast_category = 'closed')",
                name="ck_crm_pipeline_stage_won_semantics"),
            sa.CheckConstraint(
                "closed_state <> 'lost' OR "
                "(probability_bps = 0 AND forecast_category = 'omitted')",
                name="ck_crm_pipeline_stage_lost_semantics"),
        )
        _record(bind, "table", STAGES)
    inspector = sa.inspect(bind)
    for name, columns in (
        ("ix_crm_pipeline_stages_tenant_id", ["tenant_id"]),
        ("ix_crm_pipeline_stages_tenant_pipeline_order",
         ["tenant_id", "pipeline_id", "sort_order", "id"]),
    ):
        if name not in {item["name"] for item in inspector.get_indexes(STAGES)}:
            op.create_index(name, STAGES, columns)
            _record(bind, "index", name)

    inspector = sa.inspect(bind)
    if inspector.has_table(DEALS):
        columns = {item["name"] for item in inspector.get_columns(DEALS)}
        if "pipeline_id" not in columns:
            op.add_column(DEALS, sa.Column("pipeline_id", sa.String(36),
                                           nullable=True, server_default=""))
            _record(bind, "column", DEAL_COLUMN)
        inspector = sa.inspect(bind)
        deal_indexes = {item["name"] for item in inspector.get_indexes(DEALS)}
        if "ix_crm_deals_tenant_pipeline_stage" not in deal_indexes:
            op.create_index("ix_crm_deals_tenant_pipeline_stage", DEALS,
                            ["tenant_id", "pipeline_id", "stage"])
            _record(bind, "index", "ix_crm_deals_tenant_pipeline_stage")

    inspector = sa.inspect(bind)
    if inspector.has_table(HISTORY):
        history_columns = {item["name"] for item in inspector.get_columns(HISTORY)}
        if "pipeline_id" not in history_columns:
            op.add_column(HISTORY, sa.Column(
                "pipeline_id", sa.String(36), nullable=False,
                server_default=""))
            _record(bind, "column", HISTORY_COLUMN)
        if "from_pipeline_id" not in history_columns:
            op.add_column(HISTORY, sa.Column(
                "from_pipeline_id", sa.String(36), nullable=False,
                server_default=""))
            _record(bind, "column", HISTORY_FROM_PIPELINE_COLUMN)
        if "to_pipeline_id" not in history_columns:
            op.add_column(HISTORY, sa.Column(
                "to_pipeline_id", sa.String(36), nullable=False,
                server_default=""))
            _record(bind, "column", HISTORY_TO_PIPELINE_COLUMN)
        inspector = sa.inspect(bind)
        history_indexes = {item["name"] for item in inspector.get_indexes(HISTORY)}
        for name, columns in (
            ("ix_crm_deal_stage_history_tenant_pipeline",
             ["tenant_id", "pipeline_id"]),
            ("ix_crm_deal_stage_history_tenant_from_pipeline_stage",
             ["tenant_id", "from_pipeline_id", "from_stage"]),
            ("ix_crm_deal_stage_history_tenant_to_pipeline_stage",
             ["tenant_id", "to_pipeline_id", "to_stage"]),
        ):
            if name not in history_indexes:
                op.create_index(name, HISTORY, columns)
                _record(bind, "index", name)

    pipeline_by_tenant: dict[str, str] = {}
    for tenant_id in sorted(_tenants(bind)):
        existing = bind.execute(sa.text(
            f"SELECT id FROM {PIPELINES} WHERE tenant_id = :tenant "
            f"AND is_default = {default_true} AND archived_at IS NULL "
            "ORDER BY sort_order, id LIMIT 1"),
            {"tenant": tenant_id}).scalar_one_or_none()
        if existing is None:
            existing = bind.execute(sa.text(
                f"SELECT id FROM {PIPELINES} WHERE tenant_id = :tenant "
                "AND archived_at IS NULL ORDER BY sort_order, id LIMIT 1"),
                {"tenant": tenant_id}).scalar_one_or_none()
        pipeline_id = str(existing or uuid4())
        if existing is not None:
            bind.execute(sa.text(
                f"UPDATE {PIPELINES} SET is_default = :default "
                "WHERE tenant_id = :tenant AND id = :id"),
                {"default": True, "tenant": tenant_id, "id": pipeline_id})
        else:
            name_exists = bind.execute(sa.text(
                f"SELECT id FROM {PIPELINES} WHERE tenant_id = :tenant "
                "AND name = :name LIMIT 1"),
                {"tenant": tenant_id,
                 "name": "Sales pipeline"}).scalar_one_or_none()
            pipeline_name = (f"Sales pipeline {pipeline_id[:8]}"
                             if name_exists else "Sales pipeline")
            bind.execute(sa.text(
                f"INSERT INTO {PIPELINES} "
                "(id, tenant_id, name, is_default, sort_order) "
                "VALUES (:id, :tenant, :name, :default, 0)"),
                {"id": pipeline_id, "tenant": tenant_id,
                 "name": pipeline_name, "default": True})
        bind.execute(sa.text(
            f"UPDATE {PIPELINES} SET is_default = :not_default "
            "WHERE tenant_id = :tenant AND id <> :id "
            f"AND is_default = {default_true} AND archived_at IS NULL"),
            {"not_default": False, "tenant": tenant_id, "id": pipeline_id})
        pipeline_by_tenant[tenant_id] = pipeline_id
        for key, name, order, probability, forecast, closed, state in DEFAULT_STAGES:
            bind.execute(sa.text(
                f"INSERT INTO {STAGES} "
                "(id, tenant_id, pipeline_id, key, name, sort_order, "
                "probability_bps, forecast_category, is_closed, closed_state) "
                "SELECT :id, :tenant, :pipeline, :key, :name, :sort, :prob, "
                ":forecast, :closed, :state "
                "WHERE NOT EXISTS (SELECT 1 FROM crm_pipeline_stages "
                "WHERE tenant_id = :tenant AND pipeline_id = :pipeline AND key = :key)"),
                {"id": str(uuid4()), "tenant": tenant_id, "pipeline": pipeline_id,
                 "key": key, "name": name, "sort": order, "prob": probability,
                 "forecast": forecast, "closed": closed, "state": state})

        if inspector.has_table(DEALS):
            bind.execute(sa.text(
                f"UPDATE {DEALS} SET pipeline_id = :pipeline "
                "WHERE tenant_id = :tenant AND "
                "(pipeline_id IS NULL OR trim(pipeline_id) = '')"),
                {"pipeline": pipeline_id, "tenant": tenant_id})

    if inspector.has_table(DEALS):
        bind.execute(sa.text(
            f"UPDATE {DEALS} SET pipeline_id = "
            f"(SELECT id FROM {PIPELINES} p WHERE p.tenant_id = {DEALS}.tenant_id "
            f"AND p.is_default = {default_true} AND p.archived_at IS NULL "
            "ORDER BY p.sort_order, p.id LIMIT 1) "
            "WHERE pipeline_id IS NULL OR trim(pipeline_id) = ''"))
        # Existing API accepted only these six values. Keep any unexpected
        # legacy value valid by adding an open stage in the default pipeline.
        for tenant_id, pipeline_id in pipeline_by_tenant.items():
            values = bind.execute(sa.text(
                f"SELECT DISTINCT stage FROM {DEALS} WHERE tenant_id = :tenant "
                "AND pipeline_id = :pipeline AND stage IS NOT NULL"),
                {"tenant": tenant_id, "pipeline": pipeline_id}).all()
            known = {item[0] for item in DEFAULT_STAGES}
            for index, row in enumerate(values, start=1000):
                key = str(row[0]).strip()
                if not key or key in known:
                    continue
                bind.execute(sa.text(
                    f"INSERT INTO {STAGES} "
                    "(id, tenant_id, pipeline_id, key, name, sort_order) "
                    "VALUES (:id, :tenant, :pipeline, :key, :name, :sort)"),
                    {"id": str(uuid4()), "tenant": tenant_id, "pipeline": pipeline_id,
                     "key": key[:32], "name": key[:128], "sort": index})
        inspector = sa.inspect(bind)
        if any(item["name"] == "pipeline_id" and item.get("nullable", True)
               for item in inspector.get_columns(DEALS)):
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table(DEALS) as batch_op:
                    batch_op.alter_column(
                        "pipeline_id", existing_type=sa.String(36),
                        nullable=False, server_default="")
            else:
                op.alter_column(DEALS, "pipeline_id", nullable=False,
                                server_default="")

    inspector = sa.inspect(bind)
    if inspector.has_table(HISTORY) and inspector.has_table(DEALS):
        bind.execute(sa.text(
            f"UPDATE {HISTORY} SET pipeline_id = COALESCE("
            f"(SELECT pipeline_id FROM {DEALS} d "
            f"WHERE d.id = {HISTORY}.deal_id "
            f"AND d.tenant_id = {HISTORY}.tenant_id LIMIT 1), pipeline_id) "
            "WHERE pipeline_id IS NULL OR trim(pipeline_id) = ''"))
        bind.execute(sa.text(
            f"UPDATE {HISTORY} SET to_pipeline_id = pipeline_id "
            "WHERE to_pipeline_id IS NULL OR trim(to_pipeline_id) = ''"))
        bind.execute(sa.text(
            f"UPDATE {HISTORY} SET from_pipeline_id = pipeline_id "
            "WHERE trim(COALESCE(from_stage, '')) <> '' AND "
            "(from_pipeline_id IS NULL OR trim(from_pipeline_id) = '')"))

    inspector = sa.inspect(bind)
    pipeline_indexes = {item["name"] for item in inspector.get_indexes(PIPELINES)}
    if "uq_crm_pipelines_tenant_active_default" not in pipeline_indexes:
        op.create_index(
            "uq_crm_pipelines_tenant_active_default", PIPELINES,
            ["tenant_id"], unique=True,
            postgresql_where=sa.text("is_default AND archived_at IS NULL"),
            sqlite_where=sa.text("is_default = 1 AND archived_at IS NULL"),
        )
        _record(bind, "index", "uq_crm_pipelines_tenant_active_default")

    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(OWNERSHIP_TABLE):
        return
    owned = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    objects = set(bind.execute(sa.select(
        owned.c.object_type, owned.c.object_name).where(
            owned.c.revision == revision)).all())
    owned_indexes = (
        (DEALS, "ix_crm_deals_tenant_pipeline_stage"),
        (HISTORY, "ix_crm_deal_stage_history_tenant_pipeline"),
        (HISTORY, "ix_crm_deal_stage_history_tenant_from_pipeline_stage"),
        (HISTORY, "ix_crm_deal_stage_history_tenant_to_pipeline_stage"),
        (STAGES, "ix_crm_pipeline_stages_tenant_id"),
        (STAGES, "ix_crm_pipeline_stages_tenant_pipeline_order"),
        (PIPELINES, "uq_crm_pipelines_tenant_active_default"),
        (PIPELINES, "ix_crm_pipelines_tenant_id"),
        (PIPELINES, "ix_crm_pipelines_tenant_default"),
    )
    for table_name, index_name in owned_indexes:
        inspector = sa.inspect(bind)
        if (("index", index_name) in objects
                and inspector.has_table(table_name)
                and index_name in {item["name"]
                                   for item in inspector.get_indexes(table_name)}):
            op.drop_index(index_name, table_name=table_name)

    inspector = sa.inspect(bind)
    if (("column", HISTORY_TO_PIPELINE_COLUMN) in objects
            and inspector.has_table(HISTORY)
            and "to_pipeline_id" in {item["name"]
                                     for item in inspector.get_columns(HISTORY)}):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table(HISTORY) as batch_op:
                batch_op.drop_column("to_pipeline_id")
        else:
            op.drop_column(HISTORY, "to_pipeline_id")

    inspector = sa.inspect(bind)
    if (("column", HISTORY_FROM_PIPELINE_COLUMN) in objects
            and inspector.has_table(HISTORY)
            and "from_pipeline_id" in {item["name"]
                                       for item in inspector.get_columns(HISTORY)}):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table(HISTORY) as batch_op:
                batch_op.drop_column("from_pipeline_id")
        else:
            op.drop_column(HISTORY, "from_pipeline_id")

    inspector = sa.inspect(bind)
    if (("column", HISTORY_COLUMN) in objects
            and inspector.has_table(HISTORY)
            and "pipeline_id" in {item["name"]
                                  for item in inspector.get_columns(HISTORY)}):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table(HISTORY) as batch_op:
                batch_op.drop_column("pipeline_id")
        else:
            op.drop_column(HISTORY, "pipeline_id")

    inspector = sa.inspect(bind)
    if (("column", DEAL_COLUMN) in objects and inspector.has_table(DEALS)
            and "pipeline_id" in {item["name"]
                                  for item in inspector.get_columns(DEALS)}):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table(DEALS) as batch_op:
                batch_op.drop_column("pipeline_id")
        else:
            op.drop_column(DEALS, "pipeline_id")
    inspector = sa.inspect(bind)
    if inspector.has_table(STAGES) and ("table", STAGES) in objects:
        op.drop_table(STAGES)
    inspector = sa.inspect(bind)
    if inspector.has_table(PIPELINES) and ("table", PIPELINES) in objects:
        op.drop_table(PIPELINES)
    bind.execute(owned.delete().where(owned.c.revision == revision))
    if not list(bind.execute(sa.select(owned.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
