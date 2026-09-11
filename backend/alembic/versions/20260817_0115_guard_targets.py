"""三期批次 3A0-8b：GuardTarget 持久化 + 外生冲击持久化。

背景（``docs/phase3/batch3A-plan.md`` §2.3 TASK 3A0-8b）：3A0-8 交付的
``guard_metrics`` 定时器是正确的执行引擎，但它消费的 ``GuardTarget``
注册表是进程内存态，apply 在 worker 进程、定时器在 scheduler 进程，
跨进程不可见——定时器每轮实际评估数恒为 0。本迁移新增两张表：

- ``guard_targets``：「已部署对象」的持久化登记（env/target_id 唯一），
  含序列化的 apply 结果（回滚位）、守护指标配置、指标取数方式标记、
  注册时刻捕获的基线快照、状态（active/rolled_back/expired）与过期时刻。
  ORM 定义见 ``app/domain/guard_models.py::GuardTargetRecord``。
- ``exogenous_shocks``：外生冲击窗口持久化，同批顺手处理
  ``intelligence.outcome.settler`` 的同款「零调用方」问题（settler.py
  模块 docstring 已点名）。ORM 定义见
  ``app/domain/guard_models.py::ExogenousShockRecord``。

⚠️ **迁移号占位说明**：任务规格指定占用缓冲号 **0115**
（``docs/phase3/parallel-plan.md`` §4：「0115 | P/D | 3A 缓冲（含 3A0-8
如需状态表、3A7 辅助表）| 预留」）。§4 表登记的号序≠链序在本仓库已是
惯例（0111/0116/0137 均如此处置，见各自文件内注释）。本次验收时
（2026-08-17）实测当前链真实 head 是 **0137**
（链条 0108→0109→0110→0117→0111→0116→0137，单头，见 0137 文件内
docstring），故 ``down_revision`` 挂 "0137"，不是号段表面顺序暗示的
"0114"。若后续仍有并行会话在 0137 之后另挂了迁移，落地前需按协议改号
并回写 parallel-plan.md §4。

Revision ID: 0115
Revises: 0137
Create Date: 2026-08-17
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0115"
down_revision: Union[str, None] = "0137"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_GUARD_TARGETS = "guard_targets"
_EXOGENOUS_SHOCKS = "exogenous_shocks"


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def _create_guard_targets() -> None:
    # 存在性判断：全新库跑 0001 时若 app.domain.guard_models 已被某处
    # import 过，Base.metadata.create_all 会把这张表一并建出来（0109/
    # 0111 已踩过这个坑并留下同款判断，见各自文件内注释）。
    if _has_table(_GUARD_TARGETS):
        return
    op.create_table(
        _GUARD_TARGETS,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("env", sa.String(16), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("target_id", sa.String(200), nullable=False),
        sa.Column("level", sa.String(8), nullable=False),
        sa.Column("apply_result_json", sa.JSON(), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=True),
        sa.Column("metric_source_kind", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("metric_source_config_json", sa.JSON(), nullable=False),
        sa.Column("baseline_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="active"),
        sa.Column("registered_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("env", "target_id",
                            name="uq_guard_targets_env_target"),
    )
    op.create_index("ix_guard_targets_status_expires", _GUARD_TARGETS,
                    ["status", "expires_at"])


def _create_exogenous_shocks() -> None:
    if _has_table(_EXOGENOUS_SHOCKS):
        return
    op.create_table(
        _EXOGENOUS_SHOCKS,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("env", sa.String(16), nullable=False),
        sa.Column("domain", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column("starts_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_exogenous_shocks_env_domain_window",
                    _EXOGENOUS_SHOCKS, ["env", "domain", "starts_at", "ends_at"])


def upgrade() -> None:
    bind = op.get_bind()
    _create_guard_targets()
    _create_exogenous_shocks()
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table(_EXOGENOUS_SHOCKS):
        op.drop_table(_EXOGENOUS_SHOCKS)
    if inspect(bind).has_table(_GUARD_TARGETS):
        op.drop_table(_GUARD_TARGETS)
