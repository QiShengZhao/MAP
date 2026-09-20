"""血缘边写入/查询 helper（三期批次 3A6-1，ADR-22）。

== H8 冻结物 =============================================================

``parallel-plan.md`` §5 H8：「lineage_edges 写入约定（edge_type 全枚举）
P → 全部写入方，冻结物 = 枚举 + 写入 helper」。冻结的是**本模块四个函数
的签名与幂等/best-effort 语义**（``record_edge``/``record_edge_sync``/
``edges_from``/``edges_to``），加上 ``thor.domain.lineage_models.EdgeType``
枚举本体。冻结后改签名 = 变更单（parallel-plan.md §5 底部违约处理），不
静默改。**枚举值本身允许追加**（新批次接入新环节是预期用法，钩子原话
「先占位，用的时候只需要在自己的写入点调用 record_edge」）；**函数签名
与幂等语义不允许静默改**。

== 两个写入函数：为什么是 async + sync 各一个，不是一个 ==================

``record_edge``（async）是主入口，给全部跑在 ``AsyncSession`` 上的调用方
用（settler.py 等绝大多数场景）。``record_edge_sync``（sync）只为一种
特殊上下文存在：SQLAlchemy 的 ``SessionEvents.before_flush`` 钩子——
``thor.domain.version_models._version_before_flush`` 在这个钩子里落
AgentVersion 版本行，钩子本身是**同步**回调，即使背后是
``AsyncSession``（``before_flush`` 实际绑定在 ``AsyncSession.sync_session``
上，见该模块 docstring），钩子内部不能 ``await``。

两者的幂等实现策略因此**故意不同**（如实记录，不是疏漏）：

- ``record_edge``：add + flush，撞 ``IntegrityError`` 时用
  ``session.begin_nested()``（SAVEPOINT）兜底——只回滚这一条边的这次尝试,
  不牵连同一 session 里其它待提交的改动。这是仓库里已有先例
  （``app.scheduling.scheduler._append_new_tracking_events``、
  ``app.api.routes_platform`` 均用同一 ``async with session.begin_nested():
  ... except IntegrityError:`` 写法），本函数沿用而非发明新模式。
- ``record_edge_sync``：**不** flush、**不**用 SAVEPOINT——因为
  ``before_flush`` 触发时 session 正处于一次外层 flush 的准备阶段,
  在这个时间点手工调用 ``flush()``/``begin_nested()`` 是否安全没有
  SQLAlchemy 官方文档背书（``before_flush`` 明确允许 ``session.add()``
  新对象随当前这次 flush 一起落库,但没有承诺嵌套 flush 的可重入行为）,
  贸然 flush 有把外层 AgentVersion 写入连带打断的风险,与本任务「best
  effort、不得污染主动作」的要求直接冲突。改用「先查后加」：调用方
  （``version_models``）传入的 ``src_id`` 永远是本次 flush 里刚生成的
  新 ``uid()``,历史上不可能已存在同名边,存在性预检查（普通 SELECT,
  不依赖唯一约束兜底并发场景）已经足够安全——这不是通用并发安全的
  idempotent-write,是「已知调用方特征下安全」的降级实现,仅限
  ``record_edge_sync`` 这一条路径,``record_edge`` 不受影响。

两者共享同一份行校验（``edge_type`` 必须在 ``EdgeType.ALL`` 内、
``src_id``/``dst_id`` 非空）与同一张表,唯一约束
``uq_lineage_edges_dedupe`` 是两条路径共同的最终防线。

== 幂等语义："撞唯一约束不是错误" ========================================

血缘边的重复写入是预期场景（重试/补偿/多个调用点各自尝试记同一条边）,
不代表数据损坏或调用方的 bug。两个写入函数在检测到重复时都只记
``DEBUG`` 级日志、返回 ``None``,不抛异常、不告警——调用方不需要（也不
应该）用 try/except 包裹正常的重复写入场景。

== 调用方约束：``record_edge`` 的 rollback 半径 =========================

``record_edge`` 冲突时只回滚到 SAVEPOINT,不影响同一 session 里更早的
其它待提交改动——这是它区别于 ``agent.intelligence.outcome.settler.
_settle_one``（整个 session 级 rollback,因为那里 outcome 行是这次事务
里唯一的待提交对象）的地方,专门为「和别的写入共享同一个未提交事务」
的调用场景设计。

== 五连问原语：``edges_from``/``edges_to`` ==============================

plan.md §14「验收标准 = 五连问一键可答（lineage 反向遍历视图）」——
``edges_to(dst_type=X, dst_id=Y)`` 答"是什么产生了 Y"（反向溯源），
``edges_from(src_type=X, src_id=Y)`` 答"Y 产生了什么"（正向影响面）。
两者都是纯查询,不修改数据,支持按 ``edge_type``/``tenant_id`` 缩窄。
"""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from thor.domain.lineage_models import EdgeType, LineageEdge

log = logging.getLogger("lineage")


class LineageError(Exception):
    """血缘边构造期契约违反：未知 ``edge_type``、空 ``src_id``/``dst_id``。

    与 ``thor.domain.preference_models.PreferencePairError`` 同一分工——
    这是写入前就能判定的形状错误,不是运行期状态冲突（那类走幂等静默
    跳过,不是异常,见模块 docstring）。
    """


def _validate(*, edge_type: str, src_id: str, dst_id: str) -> None:
    if edge_type not in EdgeType.ALL:
        raise LineageError(
            f"unknown edge_type {edge_type!r} — must be one of "
            f"thor.domain.lineage_models.EdgeType.ALL (H8 冻结枚举，新环节"
            "请先在该枚举里追加值，不要传自造字符串)")
    if not src_id or not dst_id:
        raise LineageError(
            "record_edge requires non-empty src_id/dst_id — an edge "
            "without a real endpoint on either side is not a valid "
            "lineage fact")


def _new_row(*, tenant_id: str, src_type: str, src_id: str, dst_type: str,
            dst_id: str, edge_type: str) -> LineageEdge:
    _validate(edge_type=edge_type, src_id=src_id, dst_id=dst_id)
    return LineageEdge(
        tenant_id=tenant_id, src_type=src_type, src_id=src_id,
        dst_type=dst_type, dst_id=dst_id, edge_type=edge_type)


def _log_dupe(row: LineageEdge) -> None:
    log.debug(
        "lineage edge already exists, skipping (not an error): "
        "tenant=%s %s:%s -> %s:%s (%s)",
        row.tenant_id, row.src_type, row.src_id, row.dst_type, row.dst_id,
        row.edge_type)


# ---------------------------------------------------------------- 写入（async）

async def record_edge(
        session: Any, *, tenant_id: str, src_type: str, src_id: str,
        dst_type: str, dst_id: str, edge_type: str) -> LineageEdge | None:
    """写一条血缘边（``AsyncSession`` 调用方，H8 冻结签名）。

    幂等：``(src_type, src_id, dst_type, dst_id, edge_type)`` 已存在 ——
    ``IntegrityError`` 在 SAVEPOINT 内被吸收，记 DEBUG 日志，返回
    ``None``；不影响同一 session 里其它待提交的改动（见模块 docstring
    「调用方约束」）。不存在 —— 新建并返回该行（已 ``flush``，未
    ``commit``，事务边界交给调用方，与仓库其它 service 层函数——如
    ``thor.domain.guard_models.record_guard_target``——同一约定）。

    ``edge_type`` 必须是 ``EdgeType.ALL`` 里的已知值，``src_id``/``dst_id``
    必须非空——两者都是构造期即拒绝的形状错误（``LineageError``），不是
    幂等场景，不会被静默吞掉。
    """
    row = _new_row(tenant_id=tenant_id, src_type=src_type, src_id=src_id,
                   dst_type=dst_type, dst_id=dst_id, edge_type=edge_type)
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        _log_dupe(row)
        return None
    return row


# ---------------------------------------------------------------- 写入（sync）

def record_edge_sync(
        session: Any, *, tenant_id: str, src_type: str, src_id: str,
        dst_type: str, dst_id: str, edge_type: str) -> LineageEdge | None:
    """写一条血缘边（同步 ``Session`` 调用方，专为 ``before_flush`` 钩子
    存在——见模块 docstring「两个写入函数」一节的完整解释）。

    实现是「先查后加」而非「加了撞约束再兜底」：不 flush、不开
    SAVEPOINT，只用一次只读 SELECT 判断是否已存在，不存在才
    ``session.add()``（不 flush，让它随外层正在进行的 flush 一起落库，
    与 ``version_models._record_version`` 对主版本行的既有写法一致）。
    这在「已知调用方特征」（``src_id`` 是本次 flush 新生成的
    ``uid()``，不可能撞历史行）下是安全的幂等实现，但**不是**通用并发
    安全——两个并发事务的 ``before_flush`` 同时执行这个存在性检查、
    都判断"不存在"、都各自 add 的话，唯一约束会在真正 flush 时报错并
    冒泡（不会被本函数吞掉）。这是刻意的取舍：``record_edge``（async）
    才是通用安全路径，本函数只服务于 ``before_flush`` 这一个已知安全
    的调用场景。
    """
    row = _new_row(tenant_id=tenant_id, src_type=src_type, src_id=src_id,
                   dst_type=dst_type, dst_id=dst_id, edge_type=edge_type)
    exists = session.execute(select(LineageEdge.id).where(
        LineageEdge.src_type == src_type, LineageEdge.src_id == src_id,
        LineageEdge.dst_type == dst_type, LineageEdge.dst_id == dst_id,
        LineageEdge.edge_type == edge_type)).scalar()
    if exists is not None:
        _log_dupe(row)
        return None
    session.add(row)
    return row


# ---------------------------------------------------------------- 查询（五连问原语）

async def edges_from(
        session: Any, *, src_type: str, src_id: str,
        edge_type: str | None = None,
        tenant_id: str | None = None) -> list[LineageEdge]:
    """给定一个节点，它产生了什么（正向遍历一跳）。"""
    stmt = select(LineageEdge).where(
        LineageEdge.src_type == src_type, LineageEdge.src_id == src_id)
    if edge_type is not None:
        stmt = stmt.where(LineageEdge.edge_type == edge_type)
    if tenant_id is not None:
        stmt = stmt.where(LineageEdge.tenant_id == tenant_id)
    return list((await session.scalars(stmt)).all())


async def edges_to(
        session: Any, *, dst_type: str, dst_id: str,
        edge_type: str | None = None,
        tenant_id: str | None = None) -> list[LineageEdge]:
    """给定一个节点，是什么产生了它（反向溯源一跳）。"""
    stmt = select(LineageEdge).where(
        LineageEdge.dst_type == dst_type, LineageEdge.dst_id == dst_id)
    if edge_type is not None:
        stmt = stmt.where(LineageEdge.edge_type == edge_type)
    if tenant_id is not None:
        stmt = stmt.where(LineageEdge.tenant_id == tenant_id)
    return list((await session.scalars(stmt)).all())
