"""三期批次 3B3-1：RewardSpec 持久化模型层（``reward_specs`` 一张表）。

Evaluation 与 Reward 分离（docs/phase3/plan.md §9.3；输入文档《MAP Phase 3
· Agent Intelligence & Learning Platform.md》§13）：本表存 RewardSpec +
RewardVersion 合并后的 append-only 版本行，映射与设计理由见
``app.domain.reward_models`` 模块 docstring；持久化操作面见
``app.infra.reward_repo``（唯一合法写入函数 ``apply_reward_update``，
无 ``RewardApprovalCredential`` 必拒——ADR-10，
``agent.engine.rsi.guard.ProtectedResource.REWARD_SPEC``）。

迁移号：任务书指定 ``revision="0118"``。链条校准（两轮）：

1. 本会话 ``git merge main`` 后的**实测已提交** head 是 ``0137``
   （``backend/scripts/check_alembic_revisions.py`` 核实，单一 head，共
   116 个迁移），不是任务书预计的 0112——0117/0137 两个文件已把链条从
   最初的 0110 一路重挂到 0116→0137（详见 0137 文件头「链条校准」
   说明），号序与链序在这条链上早已不再一一对应（0111 的 revision 数值
   比它的 down_revision 0117 还小，即是先例）。
2. 但 ``docs/phase3/parallel-plan.md`` §4 表已声明 A 侧**尚未提交 main**
   的两个迁移：``0115``（3A0-8b，down=0137，"已用"）与 ``0112``
   （3A0-6，down=0115，"已用"）——链条声明为 0137→0115→0112。若本迁移
   仍挂在 0137，等 0115/0112 落 main 时会与本文件在 0137 上撞出双头
   （协调侧点名：并行信息可见时不许制造可预见冲突）。因此改为**预挂
   §4 声明的 A 链顶**：``down_revision="0112"``。这是本文件所在 worktree
   的纯 git 历史里唯一能看到的链——0115/0112 两个文件此刻并不存在于本
   worktree（它们在另一条并行工作流里，尚未合入 main），本迁移的
   ``down_revision`` 因此暂时指向一个在本地历史上不存在的 revision id，
   ``test_migrations.py``/``check_alembic_revisions.py`` 在本 worktree
   跑会因缺 0112 而红——这是预期的过渡态，不是本文件的错误，合入 main
   时由审查会话核验 0137→0115→0112→0118 整条链能否连上（3B3-1 任务的
   验证清单已按协调指示剔除这两项）。

链条现在应为（合入 main 后）``...→0116→0137→0115→0112→0118``（本文件）。
若后续再出现并行会话在 0112 之后也挂了一个 head，按「后落地者重挂」
惯例处理，不是本文件的责任。

唯一约束随 ``op.create_table`` 内联声明（不用建完表后 ``op.
create_unique_constraint``——SQLite 方言不支持,新建表场景下内联声明
避开这个坑,与 0106/0117 既有写法一致）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0118"
down_revision: Union[str, None] = "0112"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("reward_specs"):
        op.create_table(
            "reward_specs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("spec_key", sa.String(128), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("kind", sa.String(24), nullable=False,
                      server_default="scalar"),
            sa.Column("objective_expr", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("terms", sa.JSON(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("approved_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("approval_reason", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("proposal_ref", sa.String(128), nullable=False,
                      server_default=""),
            sa.UniqueConstraint(
                "tenant_id", "spec_key", "version",
                name="uq_reward_specs_tenant_key_version"),
        )
        op.create_index(
            "ix_reward_specs_tenant_key",
            "reward_specs", ["tenant_id", "spec_key"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("reward_specs"):
        op.drop_table("reward_specs")
