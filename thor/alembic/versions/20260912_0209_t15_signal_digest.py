"""Move T15 receipt uniqueness from display key to the full event digest."""
import hashlib
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0209"
down_revision: Union[str, None] = "0208"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

TABLE = "erp_t15_signal_outbox"
MARKER = "shop_t15_signal_digest_0209_objects"
OLD_UNIQUE = "uq_erp_t15_signal_outbox_event"
NEW_UNIQUE = "uq_erp_t15_signal_outbox_event_digest"
EVENT_INDEX = "ix_erp_t15_signal_outbox_event_digest"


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


def _unique_constraints(bind) -> dict[str, tuple[str, ...]]:
    return {
        item.get("name"): tuple(item.get("column_names") or [])
        for item in sa.inspect(bind).get_unique_constraints(TABLE)
        if item.get("name")
    }


def _drop_unique(bind, name: str) -> None:
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_constraint(name, type_="unique")
    else:
        op.drop_constraint(name, TABLE, type_="unique")


def _create_unique(bind, name: str, columns: list[str]) -> None:
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            batch.create_unique_constraint(name, columns)
    else:
        op.create_unique_constraint(name, TABLE, columns)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, TABLE):
        raise RuntimeError("0209 target table is missing; refusing upgrade")
    if not _has_table(bind, MARKER):
        op.create_table(MARKER, sa.Column("object_key", sa.String(128), primary_key=True))
        _mark(bind, "__marker_table_created__")

    columns = {item["name"] for item in sa.inspect(bind).get_columns(TABLE)}
    if "event_digest" not in columns:
        op.add_column(TABLE, sa.Column("event_digest", sa.String(64), nullable=True))
        _mark(bind, "column:event_digest")
    elif not _marked(bind, "column:event_digest"):
        _mark(bind, "preexisting:column:event_digest")

    # Existing 0208 rows only have the bounded display key. This is the most
    # faithful recoverable digest for legacy receipts; new writes always hash
    # the complete stable key before it is shortened for display.
    rows = bind.execute(sa.text(
        f"SELECT id, event_key FROM {TABLE} "
        "WHERE event_digest IS NULL OR event_digest = ''")).mappings().all()
    for row in rows:
        digest = hashlib.sha256(str(row["event_key"]).encode("utf-8")).hexdigest()
        bind.execute(sa.text(
            f"UPDATE {TABLE} SET event_digest = :digest WHERE id = :id"),
            {"digest": digest, "id": row["id"]})
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("event_digest", existing_type=sa.String(64), nullable=False)

    uniques = _unique_constraints(bind)
    if NEW_UNIQUE in uniques:
        if uniques[NEW_UNIQUE] != ("tenant_id", "signal_kind", "event_digest"):
            raise RuntimeError("0209 digest unique constraint definition mismatch")
        if OLD_UNIQUE in uniques:
            raise RuntimeError("0209 found both old and digest unique constraints")
        _mark(bind, "preexisting:unique:event_digest")
    else:
        if OLD_UNIQUE not in uniques:
            raise RuntimeError("0209 old T15 unique constraint is missing")
        if uniques[OLD_UNIQUE] != ("tenant_id", "signal_kind", "event_key"):
            raise RuntimeError("0209 old T15 unique constraint definition mismatch")
        _drop_unique(bind, OLD_UNIQUE)
        _create_unique(bind, NEW_UNIQUE,
                       ["tenant_id", "signal_kind", "event_digest"])
        _mark(bind, "unique:event_digest")

    indexes = {item.get("name") for item in sa.inspect(bind).get_indexes(TABLE)}
    if EVENT_INDEX not in indexes:
        op.create_index(EVENT_INDEX, TABLE, ["event_digest"])
        _mark(bind, f"index:{EVENT_INDEX}")
    else:
        _mark(bind, f"preexisting:index:{EVENT_INDEX}")


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, MARKER):
        raise RuntimeError("0209 ownership marker is missing; refusing downgrade")
    if any(str(item).startswith("preexisting:") for item in bind.execute(
            sa.text(f"SELECT object_key FROM {MARKER}")).scalars().all()):
        raise RuntimeError("0209 ownership is ambiguous; refusing downgrade")

    uniques = _unique_constraints(bind)
    if _marked(bind, "unique:event_digest"):
        if uniques.get(NEW_UNIQUE) != ("tenant_id", "signal_kind", "event_digest"):
            raise RuntimeError("0209 digest unique constraint changed; refusing downgrade")
        _drop_unique(bind, NEW_UNIQUE)
        _create_unique(bind, OLD_UNIQUE,
                       ["tenant_id", "signal_kind", "event_key"])
    elif OLD_UNIQUE not in uniques:
        raise RuntimeError("0209 unique ownership is ambiguous; refusing downgrade")

    if _marked(bind, f"index:{EVENT_INDEX}"):
        if EVENT_INDEX in {item.get("name") for item in sa.inspect(bind).get_indexes(TABLE)}:
            op.drop_index(EVENT_INDEX, table_name=TABLE)
    if _marked(bind, "column:event_digest"):
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column("event_digest")
    if _marked(bind, "__marker_table_created__"):
        op.drop_table(MARKER)
