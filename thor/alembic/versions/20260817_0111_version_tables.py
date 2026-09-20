"""三期批次 3A0-4：版本表四张（P4 不可追溯项）。

AgentDef/WorkflowDef/Skill 的 instructions/定义此前就地覆盖即丢——UPDATE
一次旧内容永久消失，全仓没有任何代码路径落过历史行；Playbook 更彻底，
只活在 YAML 文件与内存态对象里，从未落库。本迁移新增
agent_versions/workflow_versions/skill_versions/playbooks 四张表（ORM
定义见 ``app/domain/version_models.py``），并对存量的 agent_defs/
workflow_defs/skills 行回填 version=1（幂等——已有 v1 的实体跳过，可安全
重复执行/重跑）。

四张表结构一致：id/tenant_id/entity_id/version/content_snapshot(JSON)/
created_by/change_reason/created_at，``(entity_id, version)`` 唯一。
playbooks 额外带 playbook_id（与 entity_id 同值的自解释别名，对应
``engine.contracts.Playbook.id``）——它没有对应的「主表」可挂自动版本
钩子，本迁移只建表，写入服务见 ``version_models.write_playbook_version``；
接线 engine 侧 YAML 加载器去调用它是后续任务，本迁移不动 ``engine/``。

回滚：只加表，不改任何既有表结构；downgrade 直接 drop 四张新表即可安全
回退，存量主表数据完全不受影响。
"""
import uuid
from datetime import datetime
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0111"
# 验收校准（2026-08-17，Fable）：3B 会话已先落 0117（down=0110）——本迁移重挂其后，
# 链条 0110→0117→0111→0116 单头；号序≠链序，二期 0064/0065 有先例（parallel-plan §4）。
down_revision: Union[str, None] = "0117"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_VERSION_TABLES = (
    "agent_versions", "workflow_versions", "skill_versions", "playbooks")

# 共享列骨架（顺序与 app/domain/version_models.py 的 ORM 定义一致）。
_SHARED_COLUMNS = (
    ("id", sa.String(36)),
    ("tenant_id", sa.String(36)),
    ("entity_id", sa.String(200)),
    ("version", sa.Integer()),
    ("content_snapshot", sa.JSON()),
    ("created_by", sa.String(36)),
    ("change_reason", sa.Text()),
    ("created_at", sa.DateTime()),
)

# 存量回填读取来源：主表 -> 版本表 -> {内容列: 类型}（类型必须显式声明，
# 否则 JSON/Boolean 列在 sqlite 上会读成裸字符串/整数，快照内容与真实
# 状态对不上——「静默做错事」的又一处易踩坑点，见文件顶部 docstring 与
# TASK 3A0-4 验收记录里反复强调的同一类问题）。
_BACKFILL_PLAN: tuple[tuple[str, str, dict], ...] = (
    ("agent_defs", "agent_versions", {
        "name": sa.String(64), "description": sa.Text(),
        "instructions": sa.Text(), "model": sa.String(64),
        "tools": sa.JSON(), "handoffs": sa.JSON(),
        "as_tool": sa.Boolean(), "is_default": sa.Boolean(),
        "enabled": sa.Boolean(),
    }),
    ("workflow_defs", "workflow_versions", {
        "name": sa.String(64), "description": sa.Text(),
        "nodes": sa.JSON(), "edges": sa.JSON(), "enabled": sa.Boolean(),
        "on_complete": sa.JSON(),
    }),
    ("skills", "skill_versions", {
        "name": sa.String(128), "description": sa.Text(),
        "instructions": sa.Text(), "enabled": sa.Boolean(),
    }),
)


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def _create_version_table(name: str, *, extra_columns=(),
                          extra_index_columns: tuple[str, ...] = ()) -> None:
    """四张版本表共享的列骨架 + ``(entity_id, version)`` 唯一约束。

    存在性判断：全新库跑 0001 时会用当时 ``Base.metadata`` 的 create_all
    把这四张表一并建出来（``app/domain/__init__.py`` 让 version_models 在
    任何 ``app.domain`` 被 import 时就注册进 metadata），这里必须跟
    0109/0110 一样加存在性判断，否则链条在这种「表已由 0001 建好」的
    场景下会直接炸掉（`test_migrations.py` 的注释里记录过同类事故）。
    生产环境走的是「已有数据库升级到 0111」，届时表必然不存在，判断
    照常触发真正的 create_table。
    """
    if _has_table(name):
        return
    columns = [
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("entity_id", sa.String(200), nullable=False),
        *extra_columns,
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("content_snapshot", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("change_reason", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    ]
    op.create_table(
        name, *columns,
        sa.UniqueConstraint("entity_id", "version",
                            name=f"uq_{name}_entity_version"))
    op.create_index(f"ix_{name}_tenant_id", name, ["tenant_id"])
    op.create_index(f"ix_{name}_entity_id", name, ["entity_id"])
    for col in extra_index_columns:
        op.create_index(f"ix_{name}_{col}", name, [col])


def _version_table_proxy(version_table: str) -> sa.Table:
    return sa.table(version_table,
                    *(sa.column(n, t) for n, t in _SHARED_COLUMNS))


def _backfill_v1(conn) -> None:
    """存量 agent_defs/workflow_defs/skills 行回填 version=1（幂等）。

    只用 SQLAlchemy Core（表反射代理），不 import ORM 模型——迁移文件的
    行为不该随以后 ``version_models.py``/``models.py`` 的演进而漂移。
    「幂等」靠显式查询该版本表里已有的 ``version=1`` 的 entity_id 集合
    再排除，可安全重复执行（例如迁移中途失败重跑）。
    """
    inspector = inspect(conn)
    stamp = datetime.utcnow()
    for main_table, version_table, col_types in _BACKFILL_PLAN:
        if not (inspector.has_table(main_table)
                and inspector.has_table(version_table)):
            continue
        content_columns = tuple(col_types)
        main = sa.table(
            main_table,
            sa.column("id", sa.String(36)),
            sa.column("tenant_id", sa.String(36)),
            *(sa.column(c, t) for c, t in col_types.items()))
        ver = _version_table_proxy(version_table)

        already = {
            row[0] for row in conn.execute(
                sa.select(ver.c.entity_id).where(ver.c.version == 1))
        }
        rows = conn.execute(sa.select(main)).mappings().all()
        to_insert = []
        for row in rows:
            if row["id"] in already:
                continue
            to_insert.append({
                "id": str(uuid.uuid4()),
                "tenant_id": row["tenant_id"],
                "entity_id": row["id"],
                "version": 1,
                "content_snapshot": {c: row[c] for c in content_columns},
                "created_by": "",
                "change_reason": "backfill v1（3A0-4，迁移 0111）",
                "created_at": stamp,
            })
        if to_insert:
            conn.execute(ver.insert(), to_insert)


def upgrade() -> None:
    bind = op.get_bind()
    _create_version_table("agent_versions")
    _create_version_table("workflow_versions")
    _create_version_table("skill_versions")
    _create_version_table(
        "playbooks",
        extra_columns=(sa.Column("playbook_id", sa.String(200),
                                 nullable=False),),
        extra_index_columns=("playbook_id",))
    _backfill_v1(bind)
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in _VERSION_TABLES:
        if inspect(bind).has_table(name):
            op.drop_table(name)
