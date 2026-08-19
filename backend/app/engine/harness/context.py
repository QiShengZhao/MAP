"""Context Assembly（docs/phase2/plan.md §2.1/§2.3）。

现状（plan.md 的诊断）：系统提示 + 记忆注入的拼法硬编码在
``backend/app/execution/runner.py`` 里，散在过程代码中，无法 A/B、
无法被 RSI 优化（L-B 文本级自改进的对象之一）、也没法在不真的跑一次
agent 的情况下单独测试。本模块把它独立成一层：给定原始素材，产出最终
喂给模型的 messages + 一份可审计的「裁剪了什么」记录。

**不接线到 runner.py**——那是 Loop Engine 改造的范围（批次 F）。接线前
先在这里把策略跑稳、评测过；接线本身应该是「切换一个 ContextStrategy」，
不是又一次重写。

策略可插拔：``ContextStrategy`` 是协议，``DefaultContextStrategy`` 是唯一
的初始实现，未来的策略变体（如摘要记忆而非全量拼接）都实现同一协议，
可以互相 A/B、可以被 Eval Harness B 层打分。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


def estimate_tokens(text: str) -> int:
    """字符数 // 4 的粗估——与 ``model_router.ModelRouter.estimate_tokens``
    用同一套经验公式，不引入新的 tokenizer 依赖。用于预算裁剪，不用于计费
    （计费仍以 provider 返回的真实 usage 为准）。"""
    return max(0, len(text) // 4)


@dataclass(frozen=True)
class MemoryItem:
    """喂给组装器的记忆条目（对应 domain.models.MemoryItem 的只读投影）。

    ``pinned`` 优先于一切排序；未 pinned 时按 ``confidence`` 降序、
    ``recency_rank`` 升序（数字越小越新）。
    """

    id: str
    content: str
    confidence: float = 0.6
    pinned: bool = False
    recency_rank: int = 0


@dataclass(frozen=True)
class ContextMaterial:
    """组装前的原始素材，全部来自调用方已经查好的数据——本层不做任何
    数据库/网络读取，纯函数式拼装，这样才能脱离真实 agent 单独测试。"""

    system_prompt: str
    objective: dict[str, Any] | None = None
    signals: dict[str, float] = field(default_factory=dict)
    memory_items: tuple[MemoryItem, ...] = ()
    tool_schemas: tuple[dict, ...] = ()
    user_message: str = ""


@dataclass(frozen=True)
class ContextBudget:
    """预算裁剪的唯一输入。``max_tokens`` 是这次组装允许占用的总量——
    通常是模型上下文窗口减去预留给回复的部分，由调用方算好传入。"""

    max_tokens: int


@dataclass(frozen=True)
class AssembledContext:
    """组装结果 + 可审计的裁剪记录。``dropped_memory_ids`` 非空即说明
    这次组装因预算不够丢了记忆——这本身是一个该被观测的信号（记忆库
    该做摘要压缩了，还是预算该调），不能悄悄发生。"""

    messages: tuple[dict, ...]
    included_memory_ids: tuple[str, ...]
    dropped_memory_ids: tuple[str, ...]
    token_estimate: int
    truncated: bool


class ContextStrategy(Protocol):
    def assemble(self, material: ContextMaterial,
                budget: ContextBudget) -> AssembledContext: ...


def _format_signals(signals: dict[str, float]) -> str:
    if not signals:
        return ""
    lines = [f"- {k}: {v}" for k, v in sorted(signals.items())]
    return "Current signals:\n" + "\n".join(lines)


def _format_objective(objective: dict[str, Any] | None) -> str:
    if not objective:
        return ""
    import json
    return "Objective:\n" + json.dumps(objective, ensure_ascii=False)


def _memory_sort_key(item: MemoryItem) -> tuple:
    # pinned 先出（False < True，取反排序），置信度降序，recency_rank 升序
    return (not item.pinned, -item.confidence, item.recency_rank)


class DefaultContextStrategy:
    """唯一的初始策略：system 段（提示+目标+信号）永远完整保留——那是
    agent「知道自己是谁、要做什么」的基础，裁剪它等于让 agent 失忆式決策，
    比少几条参考记忆危险得多。预算不够时先裁记忆（按上面的排序从尾部丢），
    工具 schema 不裁——没有它模型连调用格式都不知道，裁了等于让 agent 失能。
    """

    def assemble(self, material: ContextMaterial,
                budget: ContextBudget) -> AssembledContext:
        system_parts = [material.system_prompt]
        obj_text = _format_objective(material.objective)
        if obj_text:
            system_parts.append(obj_text)
        sig_text = _format_signals(material.signals)
        if sig_text:
            system_parts.append(sig_text)
        system_text = "\n\n".join(p for p in system_parts if p)
        base_tokens = estimate_tokens(system_text)
        for schema in material.tool_schemas:
            base_tokens += estimate_tokens(str(schema))
        if material.user_message:
            base_tokens += estimate_tokens(material.user_message)

        ordered = sorted(material.memory_items, key=_memory_sort_key)
        included: list[MemoryItem] = []
        dropped: list[MemoryItem] = []
        used = base_tokens
        for item in ordered:
            cost = estimate_tokens(item.content)
            if used + cost > budget.max_tokens:
                dropped.append(item)
                continue
            included.append(item)
            used += cost

        if included:
            # Keep the established runner prompt marker so ContextStrategy is
            # a wire-compatible seam, not a prompt rewrite.
            memory_text = "## Relevant Long-Term Memory\n" + "\n".join(
                f"- {m.content}" for m in included)
            system_text = (system_text + "\n\n" + memory_text
                          if system_text else memory_text)

        messages: list[dict] = [{"role": "system", "content": system_text}]
        if material.user_message:
            messages.append({"role": "user", "content": material.user_message})

        return AssembledContext(
            messages=tuple(messages),
            included_memory_ids=tuple(m.id for m in included),
            dropped_memory_ids=tuple(m.id for m in dropped),
            token_estimate=used,
            truncated=bool(dropped))
