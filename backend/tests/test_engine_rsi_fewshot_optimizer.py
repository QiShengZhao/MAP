"""engine/rsi/fewshot_optimizer.py：Few-shot Optimizer 窄通路（3C1-2）。

从成功轨迹选 few-shot 例，作为 prompt 变体的一种来源：
- 轨迹数据源经端口注入（``TrajectorySource``），测试用假轨迹；
- 选例确定性：按 (score 降序, trajectory_id 升序) 取 top-k；
- 合格轨迹不足 → 显式失败（VariantGenerationFailure 带原因），不静默；
- few-shot 组装模板也是 MetaPrompt——版本 tag 落谱系，选中的轨迹 id
  一并进 provenance。
"""
import pytest

from agent.engine.contracts import ContractError
from agent.engine.rsi.fewshot_optimizer import (FewShotVariantGenerator,
                                              TrajectoryExample)
from agent.engine.rsi.text_path import PromptVariant
from agent.engine.rsi.variant_generation import MetaPrompt


def _base() -> PromptVariant:
    return PromptVariant(prompt_id="alpha.prompt.one", version=1,
                         parent_version=0, text="base wording v1")


def _meta() -> MetaPrompt:
    return MetaPrompt(
        meta_prompt_id="alpha.meta.fewshot", version=1,
        template="{base_prompt}\n\nexamples:\n{few_shot_block}")


def _example(tid: str, score: float) -> TrajectoryExample:
    return TrajectoryExample(trajectory_id=tid, task_summary=f"task {tid}",
                             action_summary=f"action {tid}",
                             outcome_score=score)


class _FakeSource:
    """假轨迹源——真实数据源接口留位见 TrajectorySource docstring。"""

    def __init__(self, examples):
        self.examples = tuple(examples)
        self.calls = []

    async def fetch(self, *, limit: int):
        self.calls.append(limit)
        return self.examples[:limit]


async def test_fewshot_selects_top_k_deterministically():
    source = _FakeSource([
        _example("traj-c", 0.9), _example("traj-a", 0.7),
        _example("traj-b", 0.9), _example("traj-d", 0.2),
    ])
    gen = FewShotVariantGenerator(source=source, meta_prompt=_meta(),
                                  k=3, min_score=0.5)
    outcome = await gen.generate(_base(), 1)

    assert not outcome.failures
    [gv] = outcome.variants
    # score 降序、同分按 id 升序：b(0.9), c(0.9), a(0.7)；d 低于 min_score
    assert gv.provenance.example_ids == ("traj-b", "traj-c", "traj-a")
    assert gv.variant.version == 2 and gv.variant.parent_version == 1
    assert "base wording v1" in gv.variant.text
    assert "action traj-b" in gv.variant.text
    assert "action traj-d" not in gv.variant.text
    # few-shot 组装模板的版本进谱系
    assert gv.provenance.meta_prompt_tag == _meta().version_tag
    assert gv.provenance.generator_kind == "few_shot"


async def test_fewshot_insufficient_trajectories_fails_explicitly():
    source = _FakeSource([_example("traj-a", 0.9), _example("traj-b", 0.1)])
    gen = FewShotVariantGenerator(source=source, meta_prompt=_meta(),
                                  k=2, min_score=0.5)
    outcome = await gen.generate(_base(), 1)

    assert not outcome.variants
    [failure] = outcome.failures
    assert "1" in failure.reason and "2" in failure.reason  # 有几条/要几条
    assert failure.reason  # 不静默


async def test_fewshot_yields_exactly_one_variant_per_round():
    gen = FewShotVariantGenerator(source=_FakeSource([]), meta_prompt=_meta(),
                                  k=1)
    with pytest.raises(ContractError, match="one variant"):
        await gen.generate(_base(), 2)


def test_fewshot_constructor_validation():
    with pytest.raises(ContractError):
        FewShotVariantGenerator(source=_FakeSource([]), meta_prompt=_meta(),
                                k=0)
    with pytest.raises(ContractError):
        FewShotVariantGenerator(source=_FakeSource([]), meta_prompt=_meta(),
                                k=5, fetch_limit=3)


def test_trajectory_example_validation():
    with pytest.raises(ContractError):
        TrajectoryExample(trajectory_id="", task_summary="t",
                          action_summary="a", outcome_score=1.0)
    with pytest.raises(ContractError):
        TrajectoryExample(trajectory_id="x", task_summary="t",
                          action_summary="a", outcome_score=float("nan"))
