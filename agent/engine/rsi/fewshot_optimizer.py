"""Few-shot Optimizer 窄通路（三期批次 3C1-2）。

从**成功轨迹**里选 few-shot 例，把它们组装进 base prompt，产出一个新的
prompt 变体——作为 ``variant_generation.VariantGenerator`` 端口的又一种
来源，与 LLM 生成（3C1-1）、确定性对照（static）并列，统一喂给
``prompt_search_job``。窄通路纪律与 L-B 其余来源完全一致：产出的只是
候选变体，上线仍要过 Eval 打分 → 人审确认 → ``gate_change``（text_path
一道不减）。

**轨迹数据源经端口注入**（``TrajectorySource``）：本模块不知道成功轨迹
存在哪里。测试注入假轨迹；真实数据源的接口在此**留位**——见
``TrajectorySource`` docstring 的接线声明，实现活在引擎外。

**选例确定性**：按 (outcome_score 降序, trajectory_id 升序) 取 top-k，
低于 ``min_score`` 的不合格。合格轨迹不足 k 条 → 显式失败
（``VariantGenerationFailure`` 带「有几条/要几条」），不静默凑数、不拿
不合格轨迹充数——few-shot 例的意义是「成功示范」，凑数即污染。

**few-shot 组装模板也版本化**：组装用的框架文本同样是 ``MetaPrompt``
（占位符 ``{base_prompt}`` / ``{few_shot_block}``），version_tag 与选中
的轨迹 id 一起落 ``VariantProvenance``——「这个变体是在哪版模板下、用
哪些轨迹例组装出来的」终身可查。

引擎层、域无关：不 import ``app.packs`` / ``app.runtime`` 下任何东西。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from agent.engine.contracts import ContractError
from agent.engine.rsi.text_path import PromptVariant
from agent.engine.rsi.variant_generation import (GeneratedVariant, MetaPrompt,
                                               VariantGenerationFailure,
                                               VariantGenerationOutcome,
                                               VariantProvenance,
                                               require_finite)


@dataclass(frozen=True)
class TrajectoryExample:
    """一条可作 few-shot 例的成功轨迹摘要。

    ``outcome_score`` 是这条轨迹的结算得分（来源侧的口径，通常是 3B3
    reward scalar 或结算通过率）——本模块只用它排序与过滤，不重算。
    """

    trajectory_id: str
    task_summary: str
    action_summary: str
    outcome_score: float

    def __post_init__(self) -> None:
        if not self.trajectory_id:
            raise ContractError(
                "TrajectoryExample.trajectory_id must be non-empty")
        if not self.task_summary:
            raise ContractError(
                f"TrajectoryExample {self.trajectory_id!r}: task_summary "
                "must be non-empty")
        if not self.action_summary:
            raise ContractError(
                f"TrajectoryExample {self.trajectory_id!r}: action_summary "
                "must be non-empty")
        require_finite(self.outcome_score,
                       f"TrajectoryExample {self.trajectory_id!r} "
                       "outcome_score")


class TrajectorySource(Protocol):
    """成功轨迹数据源端口。

    **真实数据源接口留位（3C1-2 交付物明文）**：生产实现应活在引擎外
    （``agent.intelligence`` 或 ``app.infra``），从 3A 事实层取数——
    ``decision_outcomes``（结算器判定的成功/失败与得分）关联
    ``fact_tool_calls``（轨迹本体），过滤结算为成功的轨迹并摘要成
    ``TrajectoryExample``。本任务不建这条实现（依赖的结算数据口径归
    3C2 的证据源切换统筹），引擎侧只钉死这个协议；测试注入假轨迹。

    ``fetch`` 返回不多于 ``limit`` 条；排序不作要求（选例排序由
    ``FewShotVariantGenerator`` 确定性完成，不信任来源的顺序）。
    """

    async def fetch(self, *, limit: int) -> tuple[TrajectoryExample, ...]: ...


def _render_example(index: int, example: TrajectoryExample) -> str:
    return (f"[example {index} | trajectory {example.trajectory_id} | "
            f"score {example.outcome_score}]\n"
            f"input: {example.task_summary}\n"
            f"action: {example.action_summary}")


@dataclass(frozen=True)
class FewShotVariantGenerator:
    """few-shot 变体来源：选 top-k 成功轨迹例组装进 base prompt。

    每轮恰好产出 1 个变体（``n`` 必须为 1）——few-shot 组装是确定性的，
    同一批轨迹怎么组都是同一个结果，「多要几个」没有意义；要多样性去
    LLM 来源（3C1-1）。
    """

    source: TrajectorySource
    meta_prompt: MetaPrompt
    k: int
    min_score: float = 0.0
    fetch_limit: int = 50

    def __post_init__(self) -> None:
        if self.k < 1:
            raise ContractError("FewShotVariantGenerator.k must be >= 1")
        if self.fetch_limit < self.k:
            raise ContractError(
                f"fetch_limit ({self.fetch_limit}) must be >= k ({self.k}) "
                "— a fetch window smaller than the selection can never fill "
                "it")
        require_finite(self.min_score, "FewShotVariantGenerator.min_score")

    async def generate(self, base: PromptVariant, n: int
                       ) -> VariantGenerationOutcome:
        if n != 1:
            raise ContractError(
                f"few-shot source yields exactly one variant per round, "
                f"{n} were requested — deterministic assembly has no "
                "second sample to offer")
        slot = "fewshot-1"
        examples = await self.source.fetch(limit=self.fetch_limit)
        qualifying = sorted(
            (e for e in examples if e.outcome_score >= self.min_score),
            key=lambda e: (-e.outcome_score, e.trajectory_id))
        if len(qualifying) < self.k:
            return VariantGenerationOutcome(base=base, failures=(
                VariantGenerationFailure(
                    slot_id=slot,
                    reason=(f"only {len(qualifying)} trajectorie(s) with "
                            f"score >= {self.min_score} available, "
                            f"{self.k} required — refusing to pad the "
                            "few-shot block with sub-threshold examples")),))
        chosen = tuple(qualifying[:self.k])
        block = "\n\n".join(_render_example(i, e)
                            for i, e in enumerate(chosen, 1))
        text = self.meta_prompt.render(base_prompt=base.text,
                                       few_shot_block=block)
        if text == base.text:
            return VariantGenerationOutcome(base=base, failures=(
                VariantGenerationFailure(
                    slot_id=slot,
                    reason=("assembled variant is identical to the base "
                            "prompt — the few-shot template degenerated")),))
        return VariantGenerationOutcome(base=base, variants=(
            GeneratedVariant(
                slot_id=slot,
                variant=PromptVariant(
                    prompt_id=base.prompt_id, version=base.version + 1,
                    parent_version=base.version, text=text),
                provenance=VariantProvenance(
                    generator_kind="few_shot",
                    meta_prompt_tag=self.meta_prompt.version_tag,
                    example_ids=tuple(e.trajectory_id for e in chosen))),))
