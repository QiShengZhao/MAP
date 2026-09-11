"""三期批次 3A1-2：outbox 事件表加 Kafka sink 独立位点列
``kafka_published_at``。

背景（``docs/phase3/batch3A-plan.md`` §3.2 TASK 3A1-2）：ERP 领域事件
outbox 发布循环在 Redis 路径之外加一条 Kafka sink（domain-events topic，
DOMAIN_EVENT_V1，见 3A1-1）——**双写**，Redis 路径（唯一现有 SSE 通道）
不改一行。Kafka 失败绝不能反过来阻塞或误判 Redis 路径，因此 Kafka 侧需要
一个完全独立于 status/attempts/available_at（Redis 重试状态）的落点：
``kafka_published_at``（nullable DateTime，None = 尚未双写到 Kafka——可能是
flag 关、可能还在排队重试）。任务边界明确只许这张表加这一列（不新增计数/
时间戳列），Kafka 侧的退避重试状态因此是进程内存态，见
``MAPstore/services/shop_erp/events.py`` 模块内 ``_kafka_fail_counts``/
``_kafka_next_retry_at`` 的注释。

⚠️ **迁移号占位说明**：``docs/phase3/parallel-plan.md`` §4 预分配表把本迁移
登记为 **0114**，``docs/phase3/batch3A-plan.md`` 任务书原文写
``down_revision="0113"``（预期与本迁移并行的 3A6-1 lineage_edges 会先落
0113）。但本迁移开工时（2026-08-17）实测：

1. ``0113`` 在本 worktree 里**不存在**——3A6-1 尚未落地这个号；
2. 当前链真实 head 是 **0140**（``python -m alembic heads`` 单头输出
   ``0140 (head)``；完整链 0108→0109→0110→0117→0111→0116→0137→0115→
   0112→0118→0139→0138→0119→0140，逐段校准记录见 0140/0118/0115 等文件内
   docstring 与 ``docs/phase3/parallel-plan.md`` §4 逐行「已用」标注）。

号序≠链序在本仓库已是惯例（0111/0115/0118/0137/0140 均如此处置，见各自
文件内注释）。因此本迁移 ``down_revision`` 挂 **"0140"**（实测 head），不是
任务书预期的 "0113"。若 3A6-1 的 0113 落地时晚于本迁移合入 main，按
「后落地者重挂」协议（parallel-plan.md §3 第 2 条）由 0113 重挂到本迁移
（0114）之后；若 0113 先落地，则由本迁移的验收/合入方改挂到 0113 之后，
并回写 ``docs/phase3/parallel-plan.md`` §4 对应行。两种情形都不是本文件的
责任。

Revision ID: 0114
Revises: 0140
Create Date: 2026-08-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0114"
down_revision: Union[str, None] = "0140"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "erp_outbox_events"
_COLUMN = "kafka_published_at"


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return                  # 0001 用 create_all 的环境，表由模型直接建
    if _COLUMN not in {c["name"] for c in insp.get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.DateTime(),
                                        nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    if _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}:
        op.drop_column(_TABLE, _COLUMN)
