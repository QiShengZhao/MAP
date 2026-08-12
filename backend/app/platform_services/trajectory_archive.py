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
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from sqlalchemy import select

from app.config import settings
from app.domain.models import AgentTrajectory, Run, RunEvent, RunStatus

log = logging.getLogger("trajectory-archive")

# 一个 step 由「模型产出 / 工具调用 / 终局」构成；这些之外的事件（心跳、审批、
# 暂停等）不进轨迹——它们描述运行时状态而非决策过程，喂进训练只是噪声。
_STEP_EVENTS = frozenset({"tool.call", "run.completed", "run.failed"})

# 工具语义版本。批次 F 的 ToolSpec 落地后从注册表取真实版本；在那之前统一记 1，
# 但**必须记**——留空的话将来无法区分「v1 的语义」和「忘了记」。
_LEGACY_TOOL_VERSION = 1


def trajectory_key(env: str, tenant_id: str, run_id: str,
                   when: datetime) -> str:
    """``trajectories/{env}/{tenant}/{yyyy}/{mm}/{dd}/{run_id}.jsonl``

    env 在路径最前面：sim 与 prod 的轨迹要能整段隔离取用/删除，混在同一前缀下
    就没法只喂 prod 数据训练，也没法一键清掉一批仿真数据。
    """
    return (f"trajectories/{env}/{tenant_id}/{when:%Y}/{when:%m}/{when:%d}/"
            f"{run_id}.jsonl")


def build_steps(run: Run, events: list[RunEvent]) -> list[dict]:
    """RunEvent 序列 → 可蒸馏的 step 列表。

    工具结果按 call id 回填到对应的 tool_call 上；模型名从 model.provider 带过来。
    事件缺失时降级为字段留空而不是丢掉整个 step——不完整的轨迹仍有训练价值，
    丢掉就什么都没有了。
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
    steps: list[dict] = []
    for e in events:
        if e.type not in _STEP_EVENTS:
            continue
        p = e.payload or {}
        step: dict = {
            "run_id": run.id,
            "step": e.seq,
            "ts": e.created_at.isoformat() if e.created_at else "",
            "role": "assistant",
            # 存 ID 不存全文：批次 F 接上 Signals/Memory/Objective 后填真实
            # 摘要，现在如实留空而不是塞一份会让归档膨胀的上下文全文。
            "context_digest": {"signals": {}, "memory_ids": [],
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
        steps = build_steps(run, events)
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
