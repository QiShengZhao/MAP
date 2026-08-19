"""三期批次 3A6-1：通用血缘边表（lineage_edges，ADR-22）。

迁移号取自 docs/phase3/parallel-plan.md §4 预分配表：0113，
down_revision="0114"——落地时实测 head 已是 ``0114``（3A1-2，outbox 加
``kafka_published_at`` 列，落地于本迁移编写过程中，撞过一次；号序≠链序
已是本批次惯例，见 0111/0115/0137/0140 等既有迁移文件内注释）。

单表 ``lineage_edges``，列语义见 ``app.domain.lineage_models`` 模块
docstring；``src_id``/``dst_id`` 是裸字符串，不建物理外键（血缘链横跨
全部逻辑库与未来 Doris/Lake，同表任一节点都可能是另一个逻辑库甚至非 PG
存储里的对象）。唯一约束 ``(src_type, src_id, dst_type, dst_id,
edge_type)`` 是重复写入的最后一道防线（``agent.intelligence.lineage.
record_edge``/``record_edge_sync`` 的幂等语义依赖它，见该模块 docstring）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from app.infra.db import RLS_SQL

revision: str = "0113"
down_revision: Union[str, None] = "0114"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("lineage_edges"):
        op.create_table(
            "lineage_edges",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("src_type", sa.String(64), nullable=False),
            sa.Column("src_id", sa.String(200), nullable=False),
            sa.Column("dst_type", sa.String(64), nullable=False),
            sa.Column("dst_id", sa.String(200), nullable=False),
            sa.Column("edge_type", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_unique_constraint(
            "uq_lineage_edges_dedupe", "lineage_edges",
            ["src_type", "src_id", "dst_type", "dst_id", "edge_type"])
        op.create_index(
            "ix_lineage_edges_tenant_src", "lineage_edges",
            ["tenant_id", "src_type", "src_id"])
        op.create_index(
            "ix_lineage_edges_tenant_dst", "lineage_edges",
            ["tenant_id", "dst_type", "dst_id"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("lineage_edges"):
        op.drop_table("lineage_edges")
