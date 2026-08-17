"""四个来源形态 → ``FailureSignal`` 的映射函数。

TASK 3B4-1 任务简报点名的「现有失败信号四来源」，取材位置（均为只读引用，
本文件不导入/不依赖这些模块，保持 ``engine/failure`` 包不反向依赖
``execution``/``domain``——四个函数只接收调用方已经从那些地方取出来的
朴素值，具体接线在后续任务里做，见下方「建议接线点」）：

1. ``run_error``      —— ``backend/app/domain/models.py:290``
   ``Run.error: Mapped[str]``。填充点在
   ``backend/app/execution/runner.py:1257-1266``（``_fail()``）：
   ``run.status, run.error = RunStatus.failed, reason[:2000]``；``reason``
   的几种真实形态见同文件 328/332/591 行——
   ``f"guardrail blocked: {e}"``、``str(e)``（任意未捕获异常）、
   ``"max agent turns exceeded"``。

2. ``tool_blocked``   —— ``emit(db, "tool.blocked", {"name": call.name,
   "reason": str(e)})``，出现在
   ``backend/app/execution/runner.py:931,1083`` 与
   ``backend/app/execution/workflow.py:2221,2335``；``e`` 是
   ``GuardrailBlocked``（``backend/app/runtime/guardrails.py``/
   ``backend/app/platform_services/policy.py``/
   ``backend/app/platform_services/usage.py`` 里 raise 出来的各种拦截
   原因，比如 ``"dangerous command pattern: ..."``、
   ``"daily token quota exceeded"``、``"SSRF: private network access
   denied"``）。

3. ``critic_blocked`` —— ``emit(db, "critic.blocked", {"name": call.name,
   "reason": objection.reason, "confidence": objection.confidence})``，
   出现在 ``backend/app/execution/runner.py:1033-1035`` 与
   ``backend/app/execution/workflow.py:2291``。

4. ``risk_incident``  —— ``backend/app/domain/models.py:665``
   ``class RiskIncident``；落库处
   ``backend/app/risk/engine.py:265-279``（``_persist_incident``），字段
   ``rule_name``/``severity``/``action``/``context``。``context`` 是自由格式
   字典（风控规则表达式求值用的变量表），不保证含 ``run_id``——本模块
   按「有就用，没有就空」处理，不强求。

**版本四元组的已知缺口**（详见 ``contracts.py`` 模块头）：目前没有任何一处
调用点能同时提供 prompt/model/playbook/tool 四个版本值，四个函数因此把
它们设计成可选关键字参数（默认 ``""``）。**建议接线点**（供后续任务，
本任务不做，因为会碰 ``execution/runner.py``/``workflow.py``，超出
3B4-1 的改动范围）：

- ``model_version``：``execution/runner.py`` 里 ``current.model``（``current``
  是当前 agent 的运行时配置对象）——run_error/tool_blocked/critic_blocked
  三个来源都能在拦截/失败发生的调用帧里拿到。
- ``playbook_version``：``domain/models.py`` 的 ``AgentDecision.playbook_
  version``（已有整数字段）——如果失败信号能关联到同一个 run 产出的
  ``AgentDecision``，从那里取。
- ``prompt_version``：``engine/rsi/text_path.py`` 的 ``PromptVariant.
  version``——目前只在 RSI 改动提案链路里存在，尚无「当前生效 prompt 版本
  是哪个」的运行时查询点；接线前需要先有 Agent Version Registry
  （输入文档 §27）落地，或至少在 ``Run.agent_config`` 里补一个约定字段。
- ``tool_version``：目前仓库里没有任何工具版本概念（``ToolRegistry`` 之类
  尚未存在），四元组这个维度在能接上真实值之前只能持续留空——记录在案，
  不是本任务遗漏。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from app.engine.failure import normalize
from app.engine.failure.contracts import FailureSignal, FailureSource, VersionQuadruple


def _versions(prompt_version: str, model_version: str,
              playbook_version: str, tool_version: str) -> VersionQuadruple:
    return VersionQuadruple(
        prompt_version=prompt_version, model_version=model_version,
        playbook_version=playbook_version, tool_version=tool_version)


def _build(*, source: FailureSource, tenant_id: str, run_id: str,
           raw_error: str, occurred_at: datetime | None,
           versions: VersionQuadruple,
           detail: Mapping[str, Any]) -> FailureSignal:
    normalized = normalize.normalize_error(raw_error)
    failure_class = normalize.classify(source, normalized)
    return FailureSignal(
        source=source,
        failure_class=failure_class,
        tenant_id=tenant_id,
        run_id=run_id,
        occurred_at=occurred_at if occurred_at is not None else datetime.utcnow(),
        raw_error=raw_error,
        normalized_error=normalized,
        versions=versions,
        detail=dict(detail),
    )


def from_run_error(
    *,
    tenant_id: str,
    run_id: str,
    error: str,
    occurred_at: datetime | None = None,
    prompt_version: str = "",
    model_version: str = "",
    playbook_version: str = "",
    tool_version: str = "",
    detail: Mapping[str, Any] | None = None,
) -> FailureSignal:
    """``Run.error`` → ``FailureSignal``。取材：``domain/models.py:290`` +
    ``execution/runner.py:1257-1266``（见模块头 1）。"""
    return _build(
        source=FailureSource.RUN_ERROR,
        tenant_id=tenant_id, run_id=run_id,
        raw_error=error, occurred_at=occurred_at,
        versions=_versions(prompt_version, model_version,
                           playbook_version, tool_version),
        detail=detail or {},
    )


def from_tool_blocked(
    *,
    tenant_id: str,
    run_id: str,
    payload: Mapping[str, Any],
    occurred_at: datetime | None = None,
    prompt_version: str = "",
    model_version: str = "",
    playbook_version: str = "",
    tool_version: str = "",
) -> FailureSignal:
    """``tool.blocked`` 事件负载 → ``FailureSignal``。``payload`` 形态是
    ``{"name": str, "reason": str}``，取材见模块头 2。

    ``raw_error`` 就是原始 ``reason`` 文本本身，**不**拼接
    ``f"tool '{name}' blocked: ..."`` 这类装饰性前缀——``name`` 是被拦截的
    工具名，跟"这次拦截属于哪一类失败"无关；一旦拼进 ``raw_error``，归一化
    /分类阶段会把字面出现的 "tool" 一词误判成 Tool Failure 关键词命中，
    掩盖 ``reason`` 本身更准确的信号（比如同一句里其实写着
    "policy"/"denied"）。``name`` 单独放进 ``detail["tool_name"]``，不丢
    信息，只是不参与分类输入。
    """
    name = str(payload.get("name", ""))
    reason = str(payload.get("reason", ""))
    raw_error = reason or f"tool '{name}' blocked (no reason given)"
    return _build(
        source=FailureSource.TOOL_BLOCKED,
        tenant_id=tenant_id, run_id=run_id,
        raw_error=raw_error, occurred_at=occurred_at,
        versions=_versions(prompt_version, model_version,
                           playbook_version, tool_version),
        detail={"tool_name": name, "reason": reason},
    )


def from_critic_blocked(
    *,
    tenant_id: str,
    run_id: str,
    payload: Mapping[str, Any],
    occurred_at: datetime | None = None,
    prompt_version: str = "",
    model_version: str = "",
    playbook_version: str = "",
    tool_version: str = "",
) -> FailureSignal:
    """``critic.blocked`` 事件负载 → ``FailureSignal``。``payload`` 形态是
    ``{"name": str, "reason": str, "confidence": float}``，取材见模块头 3。

    与 ``from_tool_blocked`` 同理，``raw_error`` 就是 ``objection.reason``
    本身，不拼接 ``name`` ——理由见 ``from_tool_blocked`` 文档串。
    """
    name = str(payload.get("name", ""))
    reason = str(payload.get("reason", ""))
    confidence = payload.get("confidence")
    raw_error = reason or f"critic blocked '{name}' (no reason given)"
    detail: dict[str, Any] = {"tool_name": name, "reason": reason}
    if confidence is not None:
        detail["confidence"] = confidence
    return _build(
        source=FailureSource.CRITIC_BLOCKED,
        tenant_id=tenant_id, run_id=run_id,
        raw_error=raw_error, occurred_at=occurred_at,
        versions=_versions(prompt_version, model_version,
                           playbook_version, tool_version),
        detail=detail,
    )


def from_risk_incident(
    *,
    tenant_id: str,
    incident_id: str,
    rule_name: str,
    severity: str,
    action: str,
    context: Mapping[str, Any] | None = None,
    run_id: str = "",
    occurred_at: datetime | None = None,
    prompt_version: str = "",
    model_version: str = "",
    playbook_version: str = "",
    tool_version: str = "",
) -> FailureSignal:
    """``RiskIncident`` 行 → ``FailureSignal``。取材见模块头 4。

    ``run_id``：优先用调用方显式传入的值；未传且 ``context`` 里带了
    ``"run_id"`` 键时退而取之；两者都没有则留空——风控事件本来就未必
    绑定单次运行（比如租户级速率/花费窗口触发的规则）。
    """
    ctx = dict(context or {})
    subject_run_id = run_id or str(ctx.get("run_id", "") or "")
    raw_error = (f"risk rule '{rule_name}' triggered "
                 f"(severity={severity}, action={action})")
    return _build(
        source=FailureSource.RISK_INCIDENT,
        tenant_id=tenant_id, run_id=subject_run_id,
        raw_error=raw_error, occurred_at=occurred_at,
        versions=_versions(prompt_version, model_version,
                           playbook_version, tool_version),
        detail={"incident_id": incident_id, "rule_name": rule_name,
                "severity": severity, "action": action, "context": ctx},
    )
