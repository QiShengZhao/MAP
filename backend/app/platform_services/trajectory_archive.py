"""二期批次 A · N4：轨迹归档（L-E 数据管道，只建管道不训练）。

**为什么现在做**：两年后想做轨迹蒸馏时，如果轨迹没按可训练格式存过，根本没有
数据；而训练本身晚两年做没有任何损失（docs/phase2/batch0-plan.md §4）。这是
典型的「让未来能做」的投资——今天的成本只是把已经在库里的 RunEvent 换个格式
落一份，跳过了就是永久空白。

**三个格式设计点**（§4.1，不要「优化」掉）：

1. ``outcome_verdict`` 先留空，结算后回填——蒸馏要的是「带结果标签的轨迹」，
   无标签的轨迹训练价值极低。
2. ``context_digest`` 存 ID 不存全文，避免归档膨胀；回放时按 ID 重建。
3. ``tool_call.version`` 必须存——工具语义会演进，不记版本的历史轨迹将来
   无法解释「当时这个工具是什么意思」。

== context_digest 三字段回填状态（三期 3A0-6，P2 不可追溯项）====================

``context_digest`` 有三个键：``signals`` / ``memory_ids`` / ``objective_id``。
三个字段分别接了三条不同成熟度的真实数据源，**接不上的如实留空，不假装齐全**：

- ``signals``（已接通，值当前恒为空）：来源是与该 run 关联的
  ``AgentDecision.snapshot_json["signals"]``（同 outcome 结算器
  ``settler.py::_baseline_value`` 读的同一个键，参见其 docstring
  「baseline 缺失」条）。**接通≠有数据**——目前生产唯一的 AgentDecision
  写入方（``services/shop_erp/api.py`` 的人工驳回端点）写的
  ``snapshot_json`` 只有 ``{input, plan, output}`` 三个 legacy 键，从不写
  ``signals``；而且这个写入方本身走的是 ERP 人工驳回路径，多数 run 根本
  没有关联的 AgentDecision（Playbook 引擎批次 F 才会让「每个决策都有
  run」成立）。所以现状是「查询逻辑真实存在、真实执行」，但绝大多数轨迹
  查出来仍是空字典——这不是本任务没做完，是上游数据本就没生成，缺口在
  批次 F Playbook 引擎（决策快照要真正捕获 signals）与 AgentDecision.
  run_id 的产出量本身。
- ``memory_ids``（已接通，有真实数据）：来源是 run 自身事件流里的
  ``memory_search`` 工具调用——``agent/runtime/tools.py::memory_search``
  返回 ``[{"id": ..., ...}, ...]``，``ToolRegistry.execute()`` 把它
  ``json.dumps`` 成字符串存进对应 ``tool.result`` 事件的 ``output`` 字段
  （不是空事件，是真实产出的 RunEvent）。本模块按事件时间序解析这些
  ``tool.result``、取回 id 列表、按「到这一步为止已经检索过的记忆」累计
  写进每个 step 的 ``memory_ids``（不是「整个 run 用到的记忆」一次性列全，
  未来那一步还没发生的检索不该出现在更早 step 的上下文摘要里）。名字兼容
  legacy 注册表的 ``memory_search`` 与统一注册表的 ``platform.memory.
  search``（3C6-1 核实生产 Runner 切换到哪张注册表消费之前，两个都收）。
- ``objective_id``（**未接通，如实留空**）：``engine.contracts.Objective``
  与 ``engine.contracts.Playbook`` 是两个独立契约，Playbook 定义里没有
  objective_id 字段，二者的关联目前只存在于各 domain pack 的源码里（如
  ``packs/commerce/pricing.py::build_objective``），从未在运行时落进任何
  与 Run 挂钩的记录。要接通它需要 Playbook 引擎先把「这次决策服务于哪个
  Objective」写进 AgentDecision 或等价记录——这是批次 F Playbook 引擎接线
  的范围，不是本任务能诚实接上的东西，本模块显式留 ``""``。

== AgentTrajectory.decision_id 联结键（3A0-6 首轮验收补交）================

查 ``signals`` 顺带找到的那个 AgentDecision（若存在）的 id，现在也落进
``AgentTrajectory.decision_id``（见 ``_decision_context``）。这不是
context_digest 的字段，但同一次查询捎带手做——不写这一列，3A0-5 结算器
``outcome/settler.py::_backfill_trajectory`` 按 ``decision_id`` 反查轨迹
行、回填 ``outcome_verdict`` 的更新语句永远匹配不到归档器写的行（``UPDATE
... WHERE decision_id = :decision_id`` 对着一列恒为空串的表，等价于「结算
器认为这个 run 没有轨迹」），学习链在这一节点仍然是断的，哪怕 P2/P5 两个
任务各自都测得全绿。查不到关联 AgentDecision 时维持 ``""``（多数 run 现状
如此，见上方 signals 条），行为与此前一致。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from sqlalchemy import select

from app.config import settings
from app.domain.models import AgentDecision, AgentTrajectory, Run, RunEvent, RunStatus

log = logging.getLogger("trajectory-archive")

# 一个 step 由「模型产出 / 工具调用 / 终局」构成；这些之外的事件（心跳、审批、
# 暂停等）不进轨迹——它们描述运行时状态而非决策过程，喂进训练只是噪声。
_STEP_EVENTS = frozenset({"tool.call", "run.completed", "run.failed"})

# 工具语义版本。批次 F 的 ToolSpec 落地后从注册表取真实版本；在那之前统一记 1，
# 但**必须记**——留空的话将来无法区分「v1 的语义」和「忘了记」。
_LEGACY_TOOL_VERSION = 1

# memory_search 工具在两套注册表下的调用名（见模块 docstring
# 「context_digest 三字段回填状态」memory_ids 条）：legacy 注册表
# （agent/runtime/tools.py）注册名是 "memory_search"；统一注册表
# （app/packs/platform/tools.py::LEGACY_NAME_MAP）声明的新名是
# "platform.memory.search"。3C6-1 核实生产 Runner 实际消费哪张表之前，
# 两个都识别，不赌哪个已经切完。
_MEMORY_SEARCH_TOOL_NAMES = frozenset({"memory_search", "platform.memory.search"})


def _memory_ids_from_tool_result(payload: dict) -> list[str]:
    """从 memory_search 的 ``tool.result`` 载荷里取出命中的 memory item id。

    真实数据源：``agent/runtime/tools.py::memory_search`` 调用
    ``MemoryService.search`` 后返回 ``[{"id": ..., "scope":..., ...}, ...]``；
    ``ToolRegistry.execute()``（同文件）把这个列表 ``json.dumps`` 成字符串
    存进 ``tool.result.output``——所以这里要 ``json.loads`` 解回来，不是
    裸取字段。解析失败或形状不对时返回空列表而不是抛异常：这段解析建立在
    「工具输出格式没变过」这个假设上，假设一旦不成立，归档不该被它带崩
    （同 ``build_steps`` 模块级的「事件缺失时降级为字段留空」纪律）。
    """
    output = payload.get("output")
    if not isinstance(output, str):
        return []
    try:
        items = json.loads(output)
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    return [str(item["id"]) for item in items
            if isinstance(item, dict) and item.get("id")]


def trajectory_key(env: str, tenant_id: str, run_id: str,
                   when: datetime) -> str:
    """``trajectories/{env}/{tenant}/{yyyy}/{mm}/{dd}/{run_id}.jsonl``

    env 在路径最前面：sim 与 prod 的轨迹要能整段隔离取用/删除，混在同一前缀下
    就没法只喂 prod 数据训练，也没法一键清掉一批仿真数据。
    """
    return (f"trajectories/{env}/{tenant_id}/{when:%Y}/{when:%m}/{when:%d}/"
            f"{run_id}.jsonl")


def build_steps(run: Run, events: list[RunEvent], *,
                signals: dict | None = None) -> list[dict]:
    """RunEvent 序列 → 可蒸馏的 step 列表。

    工具结果按 call id 回填到对应的 tool_call 上；模型名从 model.provider 带过来。
    事件缺失时降级为字段留空而不是丢掉整个 step——不完整的轨迹仍有训练价值，
    丢掉就什么都没有了。

    ``signals`` 是调用方（``archive_run``）已经查好的决策快照信号字典
    （见模块 docstring「context_digest 三字段回填状态」）——本函数保持纯
    函数、不碰数据库，查询留给调用方，方便脱离真实 DB 单独测试
    （``tests/test_trajectory_archive.py::test_build_steps_keeps_the_three_
    mandated_fields`` 就是这么测的）。
    """
    model = ""
    results: dict[str, dict] = {}
    for e in events:
        payload = e.payload or {}
        if e.type == "model.provider":
            model = payload.get("model", "") or model
        elif e.type == "tool.result" and payload.get("id"):
            results[payload["id"]] = payload

    usage = run.usage or {}
    decision_signals = dict(signals) if signals else {}
    steps: list[dict] = []
    # memory_ids 按事件时间序累计：一旦某个 memory_search 调用有了对应的
    # tool.result，它命中的 id 就并入累计列表，从这一步起出现在
    # context_digest 里（详见模块 docstring memory_ids 条——不是「整个 run
    # 用到的记忆」一次性列全）。
    memory_ids_seen: list[str] = []
    memory_ids_set: set[str] = set()
    for e in events:
        p = e.payload or {}
        if e.type == "tool.call" and p.get("name") in _MEMORY_SEARCH_TOOL_NAMES:
            res = results.get(p.get("id", ""))
            if res is not None:
                for mid in _memory_ids_from_tool_result(res):
                    if mid not in memory_ids_set:
                        memory_ids_set.add(mid)
                        memory_ids_seen.append(mid)
        if e.type not in _STEP_EVENTS:
            continue
        step: dict = {
            "run_id": run.id,
            "step": e.seq,
            "ts": e.created_at.isoformat() if e.created_at else "",
            "role": "assistant",
            # 存 ID 不存全文。signals/memory_ids 已接通真实数据源（值是否
            # 非空取决于上游是否真的产出了数据，见模块 docstring）；
            # objective_id 未接通，如实留空——见同一段落。
            "context_digest": {"signals": dict(decision_signals),
                               "memory_ids": list(memory_ids_seen),
                               "objective_id": ""},
            "messages": [],
            "tool_call": None,
            "tool_result": None,
            "model": model,
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            # 批次 F 的引擎产出 AgentDecision 后回填；结算后再回填 verdict。
            "decision_id": "",
            "outcome_verdict": None,
        }
        if e.type == "tool.call":
            step["tool_call"] = {"name": p.get("name", ""),
                                 "version": _LEGACY_TOOL_VERSION,
                                 "args": p.get("args", {})}
            res = results.get(p.get("id", ""))
            if res is not None:
                step["tool_result"] = {"ok": True,
                                       "output": res.get("output", "")}
        else:
            step["role"] = "final"
            step["messages"] = [{"role": "assistant",
                                 "content": p.get("content", "")
                                 or p.get("error", "")}]
        steps.append(step)
    return steps


async def _decision_context(run: Run) -> tuple[str, dict]:
    """查该 run 关联的 AgentDecision，一次查询拿回归档要用的两样东西：
    ``(decision_id, signals)``。

    ``decision_id`` 落到 ``AgentTrajectory.decision_id`` 上——这是
    3A0-5 结算器 ``outcome/settler.py::_backfill_trajectory`` 按
    ``decision_id`` 反查轨迹行、回填 ``outcome_verdict`` 的唯一联结键；
    不写它，归档器产出的行永远不会被结算器找到，学习链在这个节点断开
    （3A0-6 首轮验收打回项，如实记在这里）。``signals`` 是
    ``decision.snapshot_json["signals"]``，用于 context_digest（见模块
    docstring「context_digest 三字段回填状态」signals 条）。两者来自
    同一次查询、同一个 decision 行，不为了少一个字段就多打一次库
    （调用方 ``archive_run`` 的既有约束）。

    ``agent_decisions`` 属 CATALOG 逻辑库（``infra/db_bindings.py``），
    ``archive_run`` 收到的 ``db`` 会话是 PLATFORM 会话（调用链见
    ``scheduling/scheduler.py::trajectory_archive_loop`` 用
    ``db_mod.session_factory()`` 开的默认会话）——两库不通，不能借用调用方
    会话去查，必须独立开会话（与 ``outcome/settler.py::_backfill_trajectory``
    反向的同一约束：那边是从 CATALOG 会话独立开 PLATFORM 会话回填轨迹）。

    一个 run 理论上可能关联 0 或多个 AgentDecision（当前生产唯一写入方是
    人工驳回端点，通常 0 个）；取最新一条。查不到 / 查询失败（包括分库
    尚未就绪、连接问题等）都返回 ``("", {})`` 而不是向上抛——这是归档主
    流程的一个旁路增强，不能让它把整份轨迹归档带崩，与下面 S3 put 失败的
    处理同一纪律。
    """
    try:
        from app.infra import db as db_mod
        from app.infra.db_bindings import CATALOG
        async with db_mod.session_for(CATALOG) as cdb:
            decision = await cdb.scalar(
                select(AgentDecision)
                .where(AgentDecision.run_id == run.id)
                .order_by(AgentDecision.created_at.desc()))
            if decision is None:
                return "", {}
            return decision.id, (decision.snapshot_json or {}).get(
                "signals") or {}
    except Exception:
        log.warning("trajectory decision context lookup failed run=%s",
                    run.id, exc_info=True)
        return "", {}


async def archive_run(db, run: Run, *, env: str = "prod") -> bool:
    """归档一个已完成 run。已归档过则跳过（幂等）。

    返回是否真的写了一份新归档。任何失败都只记日志并返回 False——归档是旁路，
    绝不能让它把 run 的收尾流程带崩（§4.3：归档失败不影响 run 成功）。
    """
    try:
        existing = await db.scalar(select(AgentTrajectory.id).where(
            AgentTrajectory.run_id == run.id))
        if existing:
            return False

        events = list((await db.scalars(
            select(RunEvent).where(RunEvent.run_id == run.id)
            .order_by(RunEvent.seq))).all())
        decision_id, signals = await _decision_context(run)
        steps = build_steps(run, events, signals=signals)
        if not steps:
            return False

        when = run.finished_at or run.created_at or datetime.utcnow()
        key = trajectory_key(env, run.tenant_id, run.id, when)
        body = "\n".join(json.dumps(s, ensure_ascii=False)
                         for s in steps).encode("utf-8")
        try:
            from app.infra.object_storage import object_storage
            await object_storage.put(key, body, mime="application/x-ndjson")
        except Exception:
            # S3 不可用时仍然落库：turns 里已经有完整轨迹，S3 只是给离线管道
            # 用的那一份。两者都丢才是真的丢数据。
            log.warning("trajectory s3 put failed run=%s key=%s", run.id, key,
                        exc_info=True)
            key = ""

        db.add(AgentTrajectory(
            tenant_id=run.tenant_id, env=env, run_id=run.id,
            decision_id=decision_id,   # 结算器按此键回填，见 _decision_context
            agent_type=(run.agent_config or {}).get("name", ""),
            model=steps[0].get("model", ""), turns=steps,
            outcome_verdict=""))   # 结算后回填，见模块 docstring 第 1 点
        await db.flush()
        log.info("archived trajectory run=%s steps=%d key=%s",
                 run.id, len(steps), key or "(db-only)")
        return True
    except Exception:
        log.exception("trajectory archive failed run=%s", run.id)
        return False


async def archive_finished_runs(db, *, limit: int = 100,
                                env: str = "prod") -> int:
    """扫描已完成但未归档的 run 并归档，返回归档条数。

    以「没有 AgentTrajectory 行」为未归档判据，而不是给 Run 加标记列：
    归档是旁路能力，不该往核心表上挂它的状态。
    """
    if not settings.TRAJECTORY_ARCHIVE_ENABLED:
        return 0
    rows = (await db.scalars(
        select(Run)
        .where(Run.status.in_([RunStatus.completed, RunStatus.failed]),
               Run.id.notin_(select(AgentTrajectory.run_id)))
        .order_by(Run.finished_at).limit(limit))).all()
    n = 0
    for run in rows:
        if await archive_run(db, run, env=env):
            n += 1
    if n:
        await db.commit()
    return n
