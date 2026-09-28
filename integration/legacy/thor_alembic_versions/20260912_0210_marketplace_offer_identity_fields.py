"""Repair the canonical identity fields on marketplace offers."""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0210"
down_revision: Union[str, None] = "0209"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

TABLE = "marketplace_offers"
MARKER = "marketplace_offer_identity_0210_objects"
FIELDS = {
    "match_basis": (sa.String(24), "''"),
    "match_evidence": (sa.JSON(), "'{}'"),
    "version": (sa.Integer(), "1"),
}


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _mark(bind, key: str) -> None:
    bind.execute(
        sa.text(
            f"INSERT INTO {MARKER} (object_key) VALUES (:key) "
            "ON CONFLICT (object_key) DO NOTHING"
        ),
        {"key": key},
    )


def _marked(bind, key: str) -> bool:
    return bool(
        bind.execute(
            sa.text(f"SELECT 1 FROM {MARKER} WHERE object_key = :key"),
            {"key": key},
        ).first()
    )


def _column_map(bind) -> dict[str, dict]:
    return {item["name"]: item for item in sa.inspect(bind).get_columns(TABLE)}


def _default_is_empty(column: dict) -> bool:
    return column.get("default") is None


def _type_matches(actual, expected) -> bool:
    if isinstance(expected, sa.String):
        return isinstance(actual, sa.String) and actual.length == expected.length
    if isinstance(expected, sa.JSON):
        jsonb_type = getattr(sa, "JSONB", ())
        return isinstance(actual, sa.JSON) and not isinstance(actual, jsonb_type)
    if isinstance(expected, sa.Integer):
        return isinstance(actual, sa.Integer) and not isinstance(
            actual, (sa.SmallInteger, sa.BigInteger)
        )
    return type(actual) is type(expected)


def _matches_definition(column: dict, expected_type) -> bool:
    return (
        _type_matches(column["type"], expected_type)
        and column.get("nullable") is False
        and _default_is_empty(column)
    )


def _assert_existing_definition(name: str, column: dict) -> None:
    expected_type, _ = FIELDS[name]
    if not _matches_definition(column, expected_type):
        raise RuntimeError(
            f"0210 marketplace_offers.{name} definition mismatch; refusing upgrade"
        )


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, TABLE):
        raise RuntimeError("0210 marketplace_offers table is missing; refusing upgrade")

    if _has_table(bind, MARKER):
        if not _marked(bind, "__marker_table_created__"):
            raise RuntimeError("0210 ownership marker is ambiguous; refusing upgrade")
    else:
        op.create_table(MARKER, sa.Column("object_key", sa.String(128), primary_key=True))
        _mark(bind, "__marker_table_created__")

    columns = _column_map(bind)
    for name, (column_type, server_default) in FIELDS.items():
        if name in columns:
            _assert_existing_definition(name, columns[name])
            _mark(bind, f"preexisting:column:{name}")
            continue
        op.add_column(
            TABLE,
            sa.Column(
                name,
                column_type,
                nullable=False,
                server_default=sa.text(server_default),
            ),
        )
        with op.batch_alter_table(TABLE) as batch:
            batch.alter_column(
                name,
                existing_type=column_type,
                existing_server_default=sa.text(server_default),
                server_default=None,
            )
        _mark(bind, f"column:{name}")


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, MARKER):
        raise RuntimeError("0210 ownership marker is missing; refusing downgrade")
    if any(
        str(item).startswith("preexisting:")
        for item in bind.execute(sa.text(f"SELECT object_key FROM {MARKER}")).scalars().all()
    ):
        raise RuntimeError("0210 ownership is ambiguous; refusing downgrade")

    columns = _column_map(bind)
    for name, (column_type, _) in reversed(list(FIELDS.items())):
        if not _marked(bind, f"column:{name}"):
            raise RuntimeError(f"0210 column ownership is ambiguous for {name}")
        if name not in columns or not _matches_definition(columns[name], column_type):
            raise RuntimeError(
                f"0210 marketplace_offers.{name} definition changed; refusing downgrade"
            )

    # Preflight every owned column before dropping any of them. This keeps a
    # late mismatch from producing a partially destructive downgrade.
    for name, (column_type, _) in reversed(list(FIELDS.items())):
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(name)

    if _marked(bind, "__marker_table_created__"):
        op.drop_table(MARKER)
