"""版本表（三期批次 3A0-4，P4 不可追溯项）。

背景（见 ``docs/phase3/batch3A-plan.md`` §2.3 TASK 3A0-4）：``AgentDef``/
``WorkflowDef``/``Skill`` 的 ``instructions``/定义字段一直是就地覆盖——
UPDATE 一次，旧内容就永久丢失，没有任何代码路径落过历史行。``Playbook``
更彻底：它只活在 YAML 文件与 ``engine.contracts.Playbook``（frozen
dataclass）的内存态里，从未落库，重启即靠重新解析 YAML 重建，没有可查询
的持久 Authority。

本模块补四张表：``agent_versions`` / ``workflow_versions`` / ``skill_versions``
/ ``playbooks``。前三张挂在对应主表上，靠 SQLAlchemy ORM 事件在真正发生
UPDATE 时自动落一行「即将被覆盖的旧内容」；```playbooks`` 没有主表可挂
（Playbook 概念上不是这仓库里任何 ORM 类），所以它既是历史表也是当前
Authority——本文件同时给它一个显式的写入服务函数（``write_playbook_version``），
接线 ``engine`` 侧的 YAML 加载器去调用它是后续任务，这里不动 ``engine/``。

放在这里而不是 ``domain/models.py``：三期新表一律不进 ``models.py``
（见 ``docs/phase3/parallel-plan.md`` §3 第 1 条热点协议），``rsi_models.py``
（F-28）开的先例本文件照做——同样只依赖 ``app.domain.models`` 的
``Base``/``now``/``uid``，不反向被 ``models.py`` 引用。

版本号**不**存在主表上（``models.py`` 被禁止改动，AgentDef/WorkflowDef/
Skill 都没有、也不会新增 ``version`` 列）：当前版本号永远是
``MAX(version) WHERE entity_id = ...`` 的动态查询结果，下一次更新时再
``+1``。这也是为什么下面的自动落版本机制完全不需要碰 ``models.py``。

自动落版本的语义——「快照的是哪一份内容」：
    监听器在 ``before_flush`` 时刻对每个脏对象做逐列 diff（用
    ``sqlalchemy.orm.attributes.get_history``，而不是简单看
    ``session.dirty``——后者对「同值原样赋回」也会显示脏，必须真正比较
    新旧值才能满足「内容未变不加版本」)。真正变了内容时，写入的版本行
    存的是**即将被覆盖的旧值**（historical snapshot，「快照正在丢失的
    东西」），不是新值——这样版本表的语义在整个生命周期里保持一致：
    version 1 = 从「有版本追踪」那一刻起最早已知的内容，version N =
    第 N 次编辑覆盖掉的内容；当前生效的内容永远只在主表行里，不在版本
    表里重复一份。存量数据迁移回填的 v1 走的是同一套语义的特例：迁移
    时点的当前内容就是「已知最早」的内容（再往前的历史本来就已经
    不可追溯，回填只能止损，不能复原）。

为什么用 ``SessionEvents.before_flush`` 而不是任务规格字面提到的
``MapperEvents.before_update``：两者都能满足「任何直接 ORM 更新都产生
版本行，无旁路」——``before_update``/``before_insert``/``before_delete``
这三个 mapper 级钩子官方文档明确说明不保证支持在钩子内 ``session.add()``
一个**不相关**的新对象并让它随当前这次 flush 一起落库（这属于会在
already-computed 的 flush 依赖图之外的操作，行为未定义）；
``before_flush`` 则是 SQLAlchemy 官方版本历史范例明确推荐的钩子，专门
为「在别的对象 flush 前追加历史行」设计。用它挂在 ``Session`` 类本身
（而不是某个 sessionmaker 实例）上，效果与挂三个 mapper 级钩子等价——
逐个检查 ``session.dirty`` 里是不是 AgentDef/WorkflowDef/Skill 实例——
但技术上是文档认可、可靠可用的写法。

3A6-1 追加：``AgentVersion`` 每次自动落版本行时，若存在前一版本，同一
``before_flush`` 里再搭车写一条 ``AgentVersion(n) -> AgentVersion(n-1)``
血缘边（``lineage_edges``，H8 冻结写入方，见
``_record_agent_version_lineage_edge`` 与 ``agent.intelligence.lineage``
模块 docstring）——只覆盖 ``AgentVersion``，不含 Workflow/Skill/Playbook
三张版本表的版本链。

RLS：四张表都带 ``tenant_id`` 列，``app.infra.db.RLS_SQL``
在迁移里对全部「有 ``tenant_id`` 列的基表」动态扫描并启用
``ENABLE/FORCE ROW LEVEL SECURITY`` + ``tenant_isolation`` 策略，新表
不需要额外代码就能纳管——迁移文件只需在 postgres 方言下照旧执行一次
``RLS_SQL`` 即可。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import (DateTime, Integer, JSON, String, Text,
                        UniqueConstraint, event, func, select)
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.orm.attributes import get_history

from thor.domain.lineage_models import EdgeType
from thor.domain.models import AgentDef, Base, Skill, WorkflowDef, now, uid
from thor.intelligence.lineage import record_edge_sync

log = logging.getLogger("version-models")

# ---------- 三张主表各自的「内容列」清单 ----------
# 有意排除 id（主键，不是内容）、tenant_id（理论上不会变，变了也不该算
# 「内容编辑」）；WorkflowDef 另排除 created_at/updated_at——两者是纯
# 记账字段，updated_at 还带 onupdate 回调，不该被当成「用户改的内容」。
_AGENT_CONTENT_FIELDS: tuple[str, ...] = (
    "name", "description", "instructions", "model", "tools", "handoffs",
    "as_tool", "enabled")
# is_default 有意不算「内容」（验收裁定 2026-08-17）：它是路由标志位而非会丢失的
# 定义内容，且 routes_agent 的兄弟重置走 Core 批量 UPDATE 天然绕过 ORM 监听——
# 与其留一个「ORM 路径版本化、批量路径静默漏掉」的不一致，不如统一不版本化。
_WORKFLOW_CONTENT_FIELDS: tuple[str, ...] = (
    "name", "description", "nodes", "edges", "enabled", "on_complete")
_SKILL_CONTENT_FIELDS: tuple[str, ...] = (
    "name", "description", "instructions", "enabled")


class AgentVersion(Base):
    """``AgentDef`` 每次内容被覆盖前的快照。"""

    __tablename__ = "agent_versions"
    __table_args__ = (
        UniqueConstraint("entity_id", "version",
                         name="uq_agent_versions_entity_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    entity_id: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    change_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class WorkflowVersion(Base):
    """``WorkflowDef`` 每次内容被覆盖前的快照。"""

    __tablename__ = "workflow_versions"
    __table_args__ = (
        UniqueConstraint("entity_id", "version",
                         name="uq_workflow_versions_entity_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    entity_id: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    change_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class SkillVersion(Base):
    """``Skill`` 每次内容被覆盖前的快照。"""

    __tablename__ = "skill_versions"
    __table_args__ = (
        UniqueConstraint("entity_id", "version",
                         name="uq_skill_versions_entity_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    entity_id: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    change_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PlaybookVersion(Base):
    """Playbook YAML 加载态的持久化 Authority + 历史。

    表名按规格定为 ``playbooks``（不是 ``playbook_versions``）——因为
    这仓库里没有一张「playbooks 主表」，本表本身就同时是历史表与当前
    Authority 的落地。类名特意不叫 ``Playbook``：
    ``agent.engine.contracts.Playbook`` 已经是那个 frozen dataclass 的名字
    （YAML 解析出的内存态契约对象），两者概念上一一对应但不是同一层的
    东西，撞名只会增加读者的心智负担。

    ``entity_id``/``playbook_id`` 两列取值始终相同——``entity_id`` 是与
    另外三张版本表对齐的通用列（未来跨实体类型查版本历史时统一字段
    名），``playbook_id`` 是规格里明确要求、面向 engine 侧读者的自解释
    别名（对应 ``engine.contracts.Playbook.id``）。``version`` 同理对应
    ``Playbook.version``——与另外三张表不同，Playbook 的版本号是 YAML
    作者在源文件里自己声明、自己递增的，不是本模块计算出来的，所以
    ``write_playbook_version`` 要求调用方显式传入 ``version``，不做
    ``max+1`` 的自动计算。
    """

    __tablename__ = "playbooks"
    __table_args__ = (
        UniqueConstraint("entity_id", "version",
                         name="uq_playbooks_entity_version"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    entity_id: Mapped[str] = mapped_column(String(200), index=True)
    playbook_id: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    change_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ---------- 自动落版本：before_flush 全局钩子 ----------
_TRACKED: tuple[tuple[type, type, tuple[str, ...]], ...] = (
    (AgentDef, AgentVersion, _AGENT_CONTENT_FIELDS),
    (WorkflowDef, WorkflowVersion, _WORKFLOW_CONTENT_FIELDS),
    (Skill, SkillVersion, _SKILL_CONTENT_FIELDS),
)


def _pre_update_snapshot(target: Any, content_fields: tuple[str, ...]
                         ) -> dict[str, Any] | None:
    """重建这一行「即将被覆盖」的完整旧内容快照；没有真实变化则返回 None。

    对每个内容列：真正变了（新旧值不同）就取旧值（``history.deleted``）；
    没变就直接读当前值（此时当前值 == 旧值 == 新值）。只要有一列真的
    变了才返回非 None——这是「内容未变不加版本」的判据本体，比只看
    ``session.dirty``（同值原样赋回也会显示脏）准确。
    """
    changed = False
    snapshot: dict[str, Any] = {}
    for field in content_fields:
        hist = get_history(target, field)
        if hist.deleted and hist.added and hist.deleted[0] != hist.added[0]:
            snapshot[field] = hist.deleted[0]
            changed = True
        elif hist.added and not hist.deleted:
            # UPDATE 场景理论上不会走到这（列一直有值），稳妥起见仍按
            # 「变了」处理，但没有旧值可记，记 None 而不是让整行快照丢失。
            snapshot[field] = None
            changed = True
        else:
            snapshot[field] = getattr(target, field)
    return snapshot if changed else None


def _next_version(session: Session, version_cls: type, entity_id: str) -> int:
    current_max = session.execute(
        select(func.max(version_cls.version)).where(
            version_cls.entity_id == entity_id)
    ).scalar()
    return (current_max or 0) + 1


def _record_version(session: Session, target: Any, version_cls: type,
                    content_fields: tuple[str, ...]) -> None:
    snapshot = _pre_update_snapshot(target, content_fields)
    if snapshot is None:
        return
    next_version = _next_version(session, version_cls, target.id)
    # id 显式生成（而不是交给列的 default=uid 延迟到 flush 时解析）：
    # 3A6-1 的 AgentVersion(n)->AgentVersion(n-1) 血缘边需要在这一行真正
    # 落库前就知道它的 id，见下方 _record_agent_version_lineage_edge。
    new_id = uid()
    session.add(version_cls(
        id=new_id, tenant_id=target.tenant_id, entity_id=target.id,
        version=next_version, content_snapshot=snapshot,
        created_by=str(session.info.get("version_created_by") or ""),
        change_reason=str(session.info.get("version_change_reason") or ""),
    ))
    if version_cls is AgentVersion and next_version > 1:
        _record_agent_version_lineage_edge(
            session, target=target, new_id=new_id, next_version=next_version)


def _record_agent_version_lineage_edge(
        session: Session, *, target: Any, new_id: str,
        next_version: int) -> None:
    """写一条 ``AgentVersion(n) -> AgentVersion(n-1)`` 血缘边（3A6-1 首批
    写入方②，H8）。只对 ``AgentVersion`` 生效——``WorkflowVersion``/
    ``SkillVersion``/``PlaybookVersion`` 的版本链不在本任务范围内（任务
    原文只点名 AgentVersion，未来若要扩展，同样的调用可以照抄）。

    ``next_version == 1`` 时没有前一版本可指，不产生边（该实体第一次被
    追踪，是链的起点）。best-effort：查询/写入任何一步失败都只记日志，
    不能反过来打断正在进行的主 flush（AgentDef 的更新 + 本条版本行）——
    与 ``intelligence.outcome.settler._backfill_trajectory`` 同一取舍，
    只是这里是同步上下文（``before_flush``），见
    ``agent.intelligence.lineage`` 模块 docstring「两个写入函数」一节。
    """
    try:
        prev_id = session.execute(select(AgentVersion.id).where(
            AgentVersion.entity_id == target.id,
            AgentVersion.version == next_version - 1)).scalar()
        if prev_id is None:
            # 结构性缺口（比如回填 v1 之前就有更早的版本号被跳过），不是
            # 这次调用的错误——没有前一版本行就没有边可挂，安静跳过。
            return
        record_edge_sync(
            session, tenant_id=target.tenant_id, src_type="agent_version",
            src_id=new_id, dst_type="agent_version", dst_id=prev_id,
            edge_type=EdgeType.AGENT_VERSION_SUPERSEDES)
    except Exception:  # noqa: BLE001 —— best-effort，不得打断主版本写入
        log.exception(
            "agent_version lineage edge failed entity=%s version=%s",
            target.id, next_version)


def _version_before_flush(session: Session, flush_context: Any,
                          instances: Any) -> None:
    """挂在 ``Session`` 类本身：任何直接 ORM 更新都会经过这里，无旁路。"""
    for obj in list(session.dirty):
        for main_cls, version_cls, fields in _TRACKED:
            if isinstance(obj, main_cls):
                _record_version(session, obj, version_cls, fields)
                break


event.listen(Session, "before_flush", _version_before_flush)


# ---------- Playbook 写入服务（engine 侧接线是后续任务，这里只保证
#            「调用了就正确」） ----------
async def write_playbook_version(
    session: Any, *, tenant_id: str, playbook_id: str, version: int,
    definition: dict, created_by: str = "", change_reason: str = "",
) -> PlaybookVersion:
    """把一次 YAML 加载态的 Playbook 定义持久化为一行 Authority 记录。

    幂等：``(playbook_id, version)`` 已存在且内容相同 —— 直接返回既有行，
    不新增、不报错。已存在但内容不同 —— 拒绝：版本号一旦落库即不可变，
    与另外三张版本表「历史行不可改写」同一条纪律；改内容应当提升
    ``version``，而不是静默覆盖同一版本号下的内容（那正是这批次反复
    强调要防的「静默做错事」）。

    不在这里 ``commit``——事务边界交给调用方（未来的 engine 接线任务），
    与仓库里其它 service 函数的一贯风格一致。
    """
    existing = (await session.execute(select(PlaybookVersion).where(
        PlaybookVersion.entity_id == playbook_id,
        PlaybookVersion.version == version,
    ))).scalar_one_or_none()
    if existing is not None:
        if existing.content_snapshot == definition:
            return existing
        raise ValueError(
            f"playbook {playbook_id!r} version {version} 已存在且内容不同："
            "版本号落库后不可变，改内容请提升 version 而不是复用旧版本号")
    row = PlaybookVersion(
        tenant_id=tenant_id, entity_id=playbook_id, playbook_id=playbook_id,
        version=version, content_snapshot=definition,
        created_by=created_by, change_reason=change_reason)
    session.add(row)
    await session.flush()
    return row
