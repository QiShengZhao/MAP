"""结构化证据链（docs/phase2/plan.md §2.3 交付第 4 条）。

现状（plan.md 的诊断）：RunEvent 目前是日志形态——一段文本 + 一个 payload
字典，事后想搞清楚「agent 当时看到了什么、想了什么、调了哪些工具、批没批、
结果是什么」，只能去拼凑散落的日志行，拼不全，也没法拿去重放评测。

本模块把「一次决策的完整证据」收敛成一个自包含的值对象 ``EvidenceRecord``：
输入快照（复用 ``contracts.Snapshot``，保证与 Eval Harness 的
``EvalCase.input_snapshot`` 同一份自包含契约）+ 模型推理文本 + 工具调用序列
+ Critic 反对意见（如果有）。它是「落 ``RunEvent.payload`` 的序列化面」，
不是新的存储机制。

**不接线到 runner/DB**——那是后续接线里程碑的事。理由：先把「证据长什么样」
的形状钉死、测清楚往返无损与重放性，接线时只是把 runner 现有的日志拼装
换成构造这个值对象，出错空间小很多；反过来先接线再补形状，形状不合适时
要连着调用点一起返工，代价更大。

**校验发生在构造期**，同 ``contracts.py`` 的哲学：违反不变量直接抛
``ContractError``。这里守的不变量是「没批就不该有执行结果」——
一次工具调用如果 ``approval_required=True`` 但 ``approval_obtained=False``，
它就不可能真的执行过，若这时 ``result`` 非空，说明要么是先斩后奏被
事后包装成了「正常证据」，要么是审批状态记错了。两种情况都必须在构造期
炸出来，不能等到审计时才发现——证据链本身若能撒谎，证据链就没有意义。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.engine.contracts import ContractError, Snapshot


@dataclass(frozen=True)
class ToolCallEvidence:
    """一次工具调用的完整证据。

    ``version`` 对齐 ``contracts.ToolSpec.version``——工具语义会升版，
    证据里不记版本号，回放时就不知道当时调的是哪个语义。
    """

    name: str
    version: int
    args: dict[str, Any]
    result: dict[str, Any] | None
    approval_required: bool
    approval_obtained: bool

    def __post_init__(self) -> None:
        if not self.name:
            raise ContractError("tool call evidence: name is required")
        if self.version < 1:
            raise ContractError(
                f"tool call evidence {self.name!r}: version must be >= 1")
        # 没批就不该有执行结果——防「先斩后奏被记成正常证据」。
        if self.approval_required and not self.approval_obtained \
                and self.result is not None:
            raise ContractError(
                f"tool call evidence {self.name!r}: approval required but not "
                "obtained, yet result is present — an unapproved call cannot "
                "have executed")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "args": dict(self.args),
            "result": dict(self.result) if self.result is not None else None,
            "approval_required": self.approval_required,
            "approval_obtained": self.approval_obtained,
        }

    @staticmethod
    def from_dict(data: dict) -> "ToolCallEvidence":
        try:
            result = data["result"]
            return ToolCallEvidence(
                name=data["name"],
                version=data["version"],
                args=dict(data["args"]),
                result=dict(result) if result is not None else None,
                approval_required=data["approval_required"],
                approval_obtained=data["approval_obtained"],
            )
        except KeyError as e:
            raise ContractError(
                f"malformed tool call evidence: missing field {e}") from e


@dataclass(frozen=True)
class CriticObjection:
    """Critic 节点的反对意见（plan.md §2.1 Critic 节点的证据槽位）。

    本类型只表达「Critic 说了什么」，不表达「Critic 跑没跑」——那件事
    由 ``EvidenceRecord.critic_ran`` 单独记录。两者组合成三态：

    - ``critic_ran=False``                        Critic 没跑（未过闸）
    - ``critic_ran=True,  critic=None``            Critic 跑过，无异议放行
    - ``critic_ran=True,  critic=CriticObjection`` Critic 跑过，且提出了反对

    早期版本只用 ``critic is None`` 这一个槽位区分「没跑」与「跑过无异议」，
    这两者在证据上完全不可区分——而 plan.md §2.1 要求高风险动作执行前
    必须过 Critic，审计/回放时必须能证明「Critic 跑过且放行」，否则
    「跳过了 Critic」和「Critic 放行」看起来一样，Critic 门禁就等于
    不可审计。所以「跑没跑」必须是独立于「说了什么」的必填字段。
    """

    reason: str
    confidence: float

    def __post_init__(self) -> None:
        if not self.reason:
            raise ContractError("critic objection: reason is required")
        if not 0.0 <= self.confidence <= 1.0:
            raise ContractError(
                f"critic objection: confidence must be in [0, 1], "
                f"got {self.confidence!r}")

    def to_dict(self) -> dict:
        return {"reason": self.reason, "confidence": self.confidence}

    @staticmethod
    def from_dict(data: dict) -> "CriticObjection":
        try:
            return CriticObjection(reason=data["reason"],
                                   confidence=data["confidence"])
        except KeyError as e:
            raise ContractError(
                f"malformed critic objection: missing field {e}") from e


@dataclass(frozen=True)
class EvidenceRecord:
    """一次决策的完整可回放证据：输入快照 + 推理 + 工具调用 + 结果。

    ``env`` 没有默认值——env 隔离是硬规则（sim 与 prod 的证据绝不可混合
    统计或训练，见 ``AgentDecision`` 的同类约束），给它一个默认值等于
    给「忘了传 env」开了一条静默作弊的路。

    ``created_at`` 是 ISO 字符串而不是靠 ``datetime.now()`` 默认值算出来——
    默认值意味着「构造这个对象的时刻」被当成了「决策发生的时刻」，两者在
    重放/回填场景下（比如从历史日志重建证据）根本不是一回事，必须由调用方
    显式传入它认为正确的时间戳。
    """

    snapshot: Snapshot
    reasoning: str
    tool_calls: tuple[ToolCallEvidence, ...]
    critic: CriticObjection | None
    critic_ran: bool
    env: str
    run_id: str
    playbook_id: str
    playbook_version: int
    created_at: str

    def __post_init__(self) -> None:
        if not self.env:
            raise ContractError(
                "evidence record: env is required (sim/prod isolation is a "
                "hard rule — no silent default)")
        if not self.run_id:
            raise ContractError("evidence record: run_id is required")
        if not self.created_at:
            raise ContractError("evidence record: created_at is required")
        if self.playbook_version < 1:
            raise ContractError(
                "evidence record: playbook_version must be >= 1")
        # 「跑没跑」与「说了什么」必须一致：有反对意见却说没跑过，
        # 是自相矛盾的证据——反对意见不可能凭空出现在一次未执行的 Critic 上。
        if self.critic is not None and not self.critic_ran:
            raise ContractError(
                "evidence record: critic_ran is False but critic objection "
                "is present — an objection cannot exist without Critic "
                "having run")

    def to_dict(self) -> dict:
        """落 ``RunEvent.payload`` 的序列化面。"""
        return {
            "snapshot": self.snapshot.to_dict(),
            "reasoning": self.reasoning,
            "tool_calls": [tc.to_dict() for tc in self.tool_calls],
            "critic": self.critic.to_dict() if self.critic is not None else None,
            "critic_ran": self.critic_ran,
            "env": self.env,
            "run_id": self.run_id,
            "playbook_id": self.playbook_id,
            "playbook_version": self.playbook_version,
            "created_at": self.created_at,
        }

    @staticmethod
    def from_dict(data: dict) -> "EvidenceRecord":
        """纯数据重建，绝不触发任何外部读取——这是回放性的前提。

        对畸形输入要 fail loud：宁可在构造期抛 ``ContractError``，
        也不能悄悄补一个默认值让残缺证据看起来完整。
        """
        try:
            snap_data = data["snapshot"]
            snapshot = Snapshot(
                signals=dict(snap_data["signals"]),
                memory_hits=tuple(dict(m) for m in snap_data["memory_hits"]),
                objective_id=snap_data["objective_id"],
                available_tools=tuple(snap_data["available_tools"]),
                playbook_id=snap_data["playbook_id"],
                playbook_version=snap_data["playbook_version"],
                clock=snap_data["clock"],
            )
            critic_data = data["critic"]
            critic = (CriticObjection.from_dict(critic_data)
                     if critic_data is not None else None)
            return EvidenceRecord(
                snapshot=snapshot,
                reasoning=data["reasoning"],
                tool_calls=tuple(ToolCallEvidence.from_dict(tc)
                                 for tc in data["tool_calls"]),
                critic=critic,
                critic_ran=data["critic_ran"],
                env=data["env"],
                run_id=data["run_id"],
                playbook_id=data["playbook_id"],
                playbook_version=data["playbook_version"],
                created_at=data["created_at"],
            )
        except KeyError as e:
            raise ContractError(
                f"malformed evidence record: missing field {e}") from e
