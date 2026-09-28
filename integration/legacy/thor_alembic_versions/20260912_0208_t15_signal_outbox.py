"""Add the durable, tenant-scoped T15 signal receipt/outbox."""
import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0208"
down_revision: Union[str, None] = "0207"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

TABLE = "erp_t15_signal_outbox"
MARKER = "shop_t15_signal_outbox_0208_objects"
UNIQUE = "uq_erp_t15_signal_outbox_event"
POLICY = "tenant_isolation"
POLICY_CREATED = "policy:tenant_isolation:created"
POLICY_REUSED = "policy:tenant_isolation:reused"
POLICY_CONDITION = (
    "tenant_id = current_setting('app.tenant_id', true) OR "
    "current_setting('app.is_service', true) = 'true'"
)


def _policy_fingerprint(expression):
    value = str(expression or "").lower()
    value = re.sub(r"\(([a-z_][a-z0-9_]*)\)::(?:text|character varying|boolean)", r"\1", value)
    value = re.sub(r"::(?:text|character varying|boolean)", "", value)
    value = re.sub(r"\s+", "", value)
    while True:
        changed = False
        index = 0
        while index < len(value):
            if value[index] != "(":
                index += 1
                continue
            depth = 1
            end = index + 1
            while end < len(value) and depth:
                if value[end] == "(":
                    depth += 1
                elif value[end] == ")":
                    depth -= 1
                end += 1
            if depth:
                break
            inner = value[index + 1:end - 1]
            skeleton = re.sub(r"\([^()]*\)", "()", inner)
            if "=" in skeleton and not re.search(r"(?:^|[^a-z])(and|or)(?:$|[^a-z])", skeleton):
                value = value[:index] + inner + value[end:]
                changed = True
                break
            index += 1
        if not changed:
            break
    while True:
        simplified = re.sub(r"\(([^()]*=[^()]*)\)", r"\1", value)
        if simplified == value:
            break
        value = simplified
    while value.startswith("(") and value.endswith(")"):
        depth = 0
        closes_at = None
        for index, char in enumerate(value):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    closes_at = index
                    break
        if closes_at != len(value) - 1:
            break
        value = value[1:-1]
    return value


def _policy_rows(bind):
    return bind.execute(sa.text(
        "SELECT policyname, qual, with_check FROM pg_policies "
        "WHERE schemaname = current_schema() AND tablename = :table "
        "ORDER BY policyname"), {"table": TABLE}).mappings().all()


def _ensure_policy(bind):
    expected = f"({POLICY_CONDITION})"
    expected_fp = _policy_fingerprint(expected)
    rows = _policy_rows(bind)
    if len(rows) > 1:
        raise RuntimeError("0208 outbox RLS policy is ambiguous; refusing upgrade")
    if rows:
        row = rows[0]
        if row["policyname"] != POLICY:
            raise RuntimeError(
                "0208 outbox RLS policy has unexpected name; refusing upgrade")
        actual = (_policy_fingerprint(row["qual"]),
                  _policy_fingerprint(row["with_check"]))
        if actual != (expected_fp, expected_fp):
            raise RuntimeError(
                "0208 outbox RLS policy definition mismatch; refusing upgrade")
        _mark(bind, POLICY_REUSED)
        return
    bind.execute(sa.text(
        f"CREATE POLICY {POLICY} ON {TABLE} USING {expected} "
        f"WITH CHECK {expected}"))
    _mark(bind, POLICY_CREATED)


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _mark(bind, key: str) -> None:
    bind.execute(sa.text(
        f"INSERT INTO {MARKER} (object_key) VALUES (:key) "
        "ON CONFLICT (object_key) DO NOTHING"), {"key": key})


def _marked(bind, key: str) -> bool:
    return bool(bind.execute(sa.text(
        f"SELECT 1 FROM {MARKER} WHERE object_key = :key"),
        {"key": key}).first())


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, TABLE):
        raise RuntimeError(
            "0208 target table already exists; refusing to claim pre-existing "
            "T15 signal receipt/outbox ownership")
    if not _has_table(bind, MARKER):
        op.create_table(
            MARKER,
            sa.Column("object_key", sa.String(128), primary_key=True),
        )
        _mark(bind, "__marker_table_created__")
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("signal_kind", sa.String(64), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("event_key", sa.String(255), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False,
                  server_default=sa.text("'{}'")),
        sa.Column("request_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("correlation_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("dispatch_state", sa.String(24), nullable=False,
                  server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("available_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("locked_at", sa.DateTime(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "signal_kind", "event_key",
                            name=UNIQUE),
    )
    op.create_index(
        "ix_erp_t15_signal_outbox_dispatch", TABLE,
        ["dispatch_state", "available_at", "created_at"],
    )
    op.create_index(
        "ix_erp_t15_signal_outbox_tenant_created", TABLE,
        ["tenant_id", "created_at"],
    )
    op.create_index("ix_erp_t15_signal_outbox_tenant_id", TABLE, ["tenant_id"])
    op.create_index("ix_erp_t15_signal_outbox_operation", TABLE, ["operation"])
    op.create_index("ix_erp_t15_signal_outbox_dispatch_state", TABLE,
                    ["dispatch_state"])
    _mark(bind, "table:erp_t15_signal_outbox")
    for key in (
        "index:ix_erp_t15_signal_outbox_dispatch",
        "index:ix_erp_t15_signal_outbox_tenant_created",
        "index:ix_erp_t15_signal_outbox_tenant_id",
        "index:ix_erp_t15_signal_outbox_operation",
        "index:ix_erp_t15_signal_outbox_dispatch_state",
    ):
        _mark(bind, key)
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text(
            f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY"))
        bind.execute(sa.text(
            f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY"))
        _ensure_policy(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, MARKER):
        raise RuntimeError("0208 ownership marker is missing; refusing downgrade")
    if not _marked(bind, "table:erp_t15_signal_outbox"):
        raise RuntimeError(
            "0208 table ownership is ambiguous; refusing destructive downgrade")
    if bind.dialect.name == "postgresql" and _marked(bind, POLICY_CREATED):
        rows = _policy_rows(bind)
        if len(rows) != 1 or rows[0]["policyname"] != POLICY:
            raise RuntimeError(
                "0208 outbox RLS policy ownership is ambiguous; refusing downgrade")
        expected = _policy_fingerprint(f"({POLICY_CONDITION})")
        actual = (_policy_fingerprint(rows[0]["qual"]),
                  _policy_fingerprint(rows[0]["with_check"]))
        if actual != (expected, expected):
            raise RuntimeError(
                "0208 outbox RLS policy definition changed; refusing downgrade")
        bind.execute(sa.text(f"DROP POLICY {POLICY} ON {TABLE}"))
    inspector = sa.inspect(bind)
    for index in (
        "ix_erp_t15_signal_outbox_dispatch_state",
        "ix_erp_t15_signal_outbox_operation",
        "ix_erp_t15_signal_outbox_tenant_id",
        "ix_erp_t15_signal_outbox_tenant_created",
        "ix_erp_t15_signal_outbox_dispatch",
    ):
        if index in {item.get("name") for item in inspector.get_indexes(TABLE)}:
            op.drop_index(index, table_name=TABLE)
    if _has_table(bind, TABLE):
        op.drop_table(TABLE)
    if _marked(bind, "__marker_table_created__"):
        op.drop_table(MARKER)
