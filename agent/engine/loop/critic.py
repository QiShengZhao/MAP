"""Critic 节点（docs/phase2/plan.md §2.1 交付第 2 条）：高风险动作
**执行前**强制自我批判，产出「反对理由 + 置信度」进证据链。

与 ``agent.engine.loop.reflexion``（Reflexion，执行后批判重试）的区别：
Reflexion 批判的是「已经产生的结果」，用来决定要不要重来；这里批判的是
「即将执行的动作」，用来决定要不要拦下这次执行——是执行前否决，不是
执行后重试。两者职责不同、互不替代，一个 run 里可以同时接两者。

``objection``/``confidence`` 复用 ``agent.engine.harness.evidence`` 的
``CriticObjection`` 类型，不再造一个同构类型——``CriticObjection`` 已经是
``EvidenceRecord`` 证据链认的类型（``critic``/``critic_ran`` 三态槽位），
Critic 节点的产出必须能直接填进那个槽位，不需要转换层。

模型调用由外部注入（``CriticCaller``）——引擎不直连 LLM，同
``agent.engine.loop.react.ModelCaller`` 的哲学，保持 ``engine/`` 域无关、
可用纯函数测试，不依赖真实网络/模型服务。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from agent.engine.contracts import ContractError
from agent.engine.harness.evidence import CriticObjection

_SYSTEM_PROMPT = (
    "You are a critic reviewing a high-risk action before it is executed. "
    "You will be given the action's name, its parameters, and its risk "
    "level. Decide whether you object to letting it execute. "
    "Reply with exactly one JSON object and nothing else: "
    '{"objection": <string or null>, "confidence": <number between 0 and 1>}. '
    "Set objection to null when you have no objection. Otherwise objection "
    "must be a concrete, specific reason. confidence expresses how sure "
    "you are about the objection (it is ignored when objection is null).")


@dataclass(frozen=True)
class CriticPrompt:
    """喂给 Critic 模型的批判请求。措辞域无关——只谈「动作名/参数/风险级」，
    不掺入任何具体业务术语（同 ``engine/`` 全域「无领域字面量」的约束，见
    ``tests/test_engine_contracts.py`` 的 AST 扫描）。"""

    action_name: str
    args: dict[str, Any]
    risk_level: str

    def __post_init__(self) -> None:
        if not self.action_name:
            raise ContractError("critic prompt: action_name is required")
        if not self.risk_level:
            raise ContractError("critic prompt: risk_level is required")

    def to_messages(self) -> tuple[dict[str, str], ...]:
        """渲染成 chat-completions 风格的消息序列，交给外部注入的
        ``CriticCaller`` 实现去调真实模型——这里只管措辞，不管怎么发请求。"""
        user = (
            f"action: {self.action_name}\n"
            f"risk_level: {self.risk_level}\n"
            f"args: {json.dumps(self.args, ensure_ascii=False, sort_keys=True)}")
        return (
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user},
        )


@dataclass(frozen=True)
class CriticVerdict:
    """Critic 的一次判定结果。

    ``available=False`` 表示「Critic 没能给出一个可信的判定」——模型调用
    失败、超时，或响应解析失败（不是合法 JSON、缺字段、字段类型不对、
    confidence 越界）。这三类情况一律折叠成同一个「不可用」态，绝不能让
    一个格式错误的响应被误判成「无异议放行」：那样会把「Critic 坏了」和
    「Critic 说 OK」混成同一件事，审计上不可区分，也违背了「故障要么显式
    暴露、要么显式降级，不能悄悄冒充成功」的原则。
    """

    objection: CriticObjection | None
    available: bool = True

    @staticmethod
    def unavailable() -> "CriticVerdict":
        return CriticVerdict(objection=None, available=False)


CriticCaller = Callable[[CriticPrompt], Awaitable[CriticVerdict]]


def parse_verdict(raw: str) -> CriticVerdict:
    """把模型原始响应文本解析成 ``CriticVerdict``。

    任何解析失败都按「模型不可用」降级处理（见 ``CriticVerdict.available``
    的文档）——纯函数，不做网络调用，供外部 ``CriticCaller`` 实现在拿到
    模型响应文本之后调用。
    """
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return CriticVerdict.unavailable()
        objection_text = data.get("objection")
        if objection_text is None:
            return CriticVerdict(objection=None, available=True)
        if not isinstance(objection_text, str) or not objection_text:
            return CriticVerdict.unavailable()
        confidence = float(data["confidence"])
        objection = CriticObjection(reason=objection_text, confidence=confidence)
        return CriticVerdict(objection=objection, available=True)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, ContractError):
        return CriticVerdict.unavailable()


def should_block(verdict: CriticVerdict, *, min_confidence: float) -> bool:
    """有反对且置信度达到阈值才拦；不可用/无反对/置信度不足一律放行
    （放行 != 无条件信任——放行之后仍然要走现有审批流，Critic 只是
    在审批之前多加一道否决闸，不是审批的替代品）。

    纯函数，不带默认阈值：调用方必须显式决定「多高置信度才算数」，
    与 ``termination.py`` 的哲学一致（不靠纯函数默认参数静默生效）。
    """
    if not verdict.available:
        return False
    if verdict.objection is None:
        return False
    return verdict.objection.confidence >= min_confidence
