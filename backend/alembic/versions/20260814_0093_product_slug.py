"""二期批次 C · C2：商品 slug。

分类/店铺/CMS 页早就有 slug，商品一直没有——前台 ``p.slug || p.id``
在 API 不返回 slug 时静默回落到 id，SEO 受损但页面不炸。本迁移补列、
按 name slugify 回填存量（冲突加短后缀），并加 (tenant_id, slug) 唯一约束。

0001 用当前 ORM 元数据 create_all，新库跑到这里时列和约束可能已经在；
用 has_table / has_column / 约束名守卫，避免重复加列炸掉整条链（同 0090/0091）。

Revision ID: 0093
Revises: 0092
Create Date: 2026-08-14
"""
from typing import Sequence, Union
import re
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

revision: str = "0093"
down_revision: Union[str, None] = "0092"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UQ = "uq_products_tenant_slug"


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    if not inspect(bind).has_table(table):
        return False
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def _has_uq(table: str, name: str) -> bool:
    bind = op.get_bind()
    if not inspect(bind).has_table(table):
        return False
    insp = inspect(bind)
    if any(c["name"] == name for c in insp.get_unique_constraints(table)):
        return True
    if any(idx.get("unique") and idx["name"] == name
           for idx in insp.get_indexes(table)):
        return True
    for c in insp.get_unique_constraints(table):
        if list(c.get("column_names") or []) == ["tenant_id", "slug"]:
            return True
    return False


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:80]
    return s or f"p-{uuid.uuid4().hex[:8]}"


def _backfill_slugs(bind) -> None:
    rows = bind.execute(text(
        "SELECT id, tenant_id, name, slug FROM products")).fetchall()
    taken: dict[str, set[str]] = {}
    for _id, tid, _name, slug in rows:
        taken.setdefault(tid, set())
        if slug:
            taken[tid].add(slug)
    for id_, tid, name, slug in rows:
        if slug:
            continue
        taken.setdefault(tid, set())
        base = _slugify(name)
        cand = base
        if cand in taken[tid]:
            cand = f"{base}-{uuid.uuid4().hex[:6]}"
            while cand in taken[tid]:
                cand = f"{base}-{uuid.uuid4().hex[:6]}"
        taken[tid].add(cand)
        bind.execute(text("UPDATE products SET slug = :s WHERE id = :i"),
                     {"s": cand, "i": id_})


def upgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("products"):
        return
    if not _has_column("products", "slug"):
        op.add_column("products", sa.Column("slug", sa.String(128),
                                            nullable=True))
    if _has_column("products", "slug"):
        _backfill_slugs(bind)
    if not _has_uq("products", _UQ):
        with op.batch_alter_table("products") as batch:
            batch.create_unique_constraint(_UQ, ["tenant_id", "slug"])


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("products"):
        return
    with op.batch_alter_table("products") as batch:
        if _has_uq("products", _UQ):
            batch.drop_constraint(_UQ, type_="unique")
        if _has_column("products", "slug"):
            batch.drop_column("slug")
