"""engine/rsi/variant_generation.py：L-B 变体生成端口（3C1-1）。

覆盖任务字面要求：
1. meta-prompt 本身版本化——显式版本号 + 内容哈希进 version_tag，模板一改
   哈希必变；version_tag 落进每个生成变体的谱系记录（provenance）。
2. 每 Job 变体数上限——``VariantBudget`` 超限抛 ``VariantBudgetExceeded``
   （RSIPermissionError 族，pacing 精神），拒绝生成而不是静默截断。
3. LLM 返回畸形输出（非 JSON / text 非字符串 / 空 / 重复 / 超长）与调用
   不可用，处置显式化：逐槽记 ``VariantGenerationFailure`` 带原因，
   变体数 + 失败数 == 请求数，一个都不静默丢。
4. 确定性生成器（``StaticVariantGenerator``）保留作为对照/降级，谱系
   校验不豁免。
"""
import ast
from pathlib import Path

import pytest

from agent.engine.contracts import ContractError
from agent.engine.rsi.guard import RSIPermissionError
from agent.engine.rsi.text_path import PromptVariant
from agent.engine.rsi.variant_generation import (GeneratedVariant,
                                               LLMVariantGenerator,
                                               MetaPrompt,
                                               StaticVariantGenerator,
                                               VariantBudget,
                                               VariantBudgetExceeded,
                                               VariantCallUnavailableError,
                                               VariantGenerationFailure,
                                               VariantGenerationOutcome,
                                               VariantModelTurn,
                                               VariantProvenance)


def _base() -> PromptVariant:
    return PromptVariant(prompt_id="alpha.prompt.one", version=1,
                         parent_version=0, text="base wording v1")


def _meta(template: str = "rewrite this: {base_prompt}") -> MetaPrompt:
    return MetaPrompt(meta_prompt_id="alpha.meta.rewrite", version=3,
                      template=template)


class _FakeCaller:
    """按脚本逐次返回/抛出的 VariantModelCaller 假实现。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def __call__(self, messages):
        self.calls.append(messages)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return VariantModelTurn(content=item, cost_usd=0.001)


# ------------------------------------------------------- meta-prompt 版本化


def test_meta_prompt_version_tag_contains_id_version_and_hash():
    meta = _meta()
    assert "alpha.meta.rewrite" in meta.version_tag
    assert "v3" in meta.version_tag
    assert meta.content_hash in meta.version_tag
    assert len(meta.content_hash) == 16


def test_meta_prompt_hash_changes_when_template_changes():
    a = _meta("rewrite this: {base_prompt}")
    b = _meta("rewrite that: {base_prompt}")
    assert a.content_hash != b.content_hash
    assert a.version_tag != b.version_tag


def test_meta_prompt_rejects_empty_template_and_bad_version():
    with pytest.raises(ContractError):
        MetaPrompt(meta_prompt_id="m", version=1, template="")
    with pytest.raises(ContractError):
        MetaPrompt(meta_prompt_id="m", version=0, template="x {base_prompt}")
    with pytest.raises(ContractError):
        MetaPrompt(meta_prompt_id="", version=1, template="x {base_prompt}")


def test_meta_prompt_render_requires_declared_placeholder():
    meta = _meta("no placeholder here")
    with pytest.raises(ContractError, match="placeholder"):
        meta.render(base_prompt="anything")


def test_meta_prompt_render_survives_braces_in_payload():
    # 模板/正文里出现 JSON 花括号不炸（不是 str.format 语义）
    meta = _meta('output JSON {"text": "..."} for: {base_prompt}')
    out = meta.render(base_prompt='body with {braces}')
    assert 'body with {braces}' in out
    assert '{"text": "..."}' in out


# ------------------------------------------------------------- 预算熔断


def test_budget_allows_at_cap_and_refuses_over_cap():
    budget = VariantBudget(max_variants_per_job=3)
    budget.assert_allows(3)  # 到顶=放行
    with pytest.raises(VariantBudgetExceeded, match="refus"):
        budget.assert_allows(4)


def test_budget_exceeded_is_rsi_permission_error():
    # pacing 精神：预算熔断与限速同族，必须响
    assert issubclass(VariantBudgetExceeded, RSIPermissionError)


def test_budget_rejects_non_positive_request_and_cap():
    with pytest.raises(ContractError):
        VariantBudget(max_variants_per_job=0)
    with pytest.raises(ContractError):
        VariantBudget(max_variants_per_job=3).assert_allows(0)


# ------------------------------------------------------- LLM 生成器（端口）


async def test_llm_generator_produces_lineage_correct_variants():
    caller = _FakeCaller(['{"text": "variant one"}', '{"text": "variant two"}'])
    gen = LLMVariantGenerator(caller=caller, meta_prompt=_meta())
    outcome = await gen.generate(_base(), 2)

    assert isinstance(outcome, VariantGenerationOutcome)
    assert len(outcome.variants) == 2 and not outcome.failures
    for gv in outcome.variants:
        assert gv.variant.prompt_id == "alpha.prompt.one"
        assert gv.variant.version == 2
        assert gv.variant.parent_version == 1
        # meta-prompt 版本落谱系记录
        assert gv.provenance.meta_prompt_tag == _meta().version_tag
        assert gv.provenance.generator_kind == "llm"
        assert gv.provenance.cost_usd == pytest.approx(0.001)
    assert outcome.variants[0].variant.text == "variant one"
    # 生成 prompt 里带上了 base 文本
    assert "base wording v1" in caller.calls[0][0]["content"]


async def test_llm_generator_malformed_outputs_fail_explicitly():
    long_text = "x" * 9000
    caller = _FakeCaller([
        "not json at all",                       # 非 JSON
        '{"text": 42}',                          # text 非字符串
        '{"text": "   "}',                       # 空白
        '{"text": "base wording v1"}',           # 与 base 重复
        '{"text": "fresh"}',                     # 合法
        '{"text": "fresh"}',                     # 与前一变体重复
        '{"text": "%s"}' % long_text,            # 超长
        VariantCallUnavailableError("rate limited"),   # 调用不可用
    ])
    gen = LLMVariantGenerator(caller=caller, meta_prompt=_meta(),
                              max_variant_chars=8000)
    outcome = await gen.generate(_base(), 8)

    # 一个都不静默丢：1 成功 + 7 失败 == 8 槽
    assert len(outcome.variants) == 1
    assert len(outcome.failures) == 7
    reasons = {f.slot_id: f.reason for f in outcome.failures}
    assert "gen-1" in reasons and "JSON" in reasons["gen-1"]
    assert "gen-2" in reasons and "string" in reasons["gen-2"]
    assert "gen-3" in reasons and "empty" in reasons["gen-3"]
    assert "gen-4" in reasons and "duplicate" in reasons["gen-4"]
    assert "gen-6" in reasons and "duplicate" in reasons["gen-6"]
    assert "gen-7" in reasons and "too long" in reasons["gen-7"]
    assert "gen-8" in reasons and "unavailable" in reasons["gen-8"]
    for failure in outcome.failures:
        assert failure.reason  # 失败必须带原因


async def test_llm_generator_slot_ids_unique_across_variants_and_failures():
    caller = _FakeCaller(['{"text": "one"}', "garbage", '{"text": "two"}'])
    gen = LLMVariantGenerator(caller=caller, meta_prompt=_meta())
    outcome = await gen.generate(_base(), 3)
    slots = [gv.slot_id for gv in outcome.variants] \
        + [f.slot_id for f in outcome.failures]
    assert len(slots) == len(set(slots)) == 3


# ------------------------------------------------------- 确定性对照/降级


async def test_static_generator_passes_through_and_checks_lineage():
    v2a = PromptVariant(prompt_id="alpha.prompt.one", version=2,
                        parent_version=1, text="hand written a")
    v2b = PromptVariant(prompt_id="alpha.prompt.one", version=2,
                        parent_version=1, text="hand written b")
    gen = StaticVariantGenerator(variants=(v2a, v2b))
    outcome = await gen.generate(_base(), 2)
    assert [gv.variant.text for gv in outcome.variants] \
        == ["hand written a", "hand written b"]
    assert all(gv.provenance.generator_kind == "static"
               for gv in outcome.variants)


async def test_static_generator_rejects_count_mismatch_no_truncation():
    v2 = PromptVariant(prompt_id="alpha.prompt.one", version=2,
                       parent_version=1, text="only one")
    gen = StaticVariantGenerator(variants=(v2,))
    with pytest.raises(ContractError, match="truncat"):
        await gen.generate(_base(), 2)


async def test_static_generator_rejects_foreign_lineage():
    stranger = PromptVariant(prompt_id="alpha.prompt.other", version=2,
                             parent_version=1, text="wrong prompt id")
    gen = StaticVariantGenerator(variants=(stranger,))
    with pytest.raises(ContractError, match="lineage"):
        await gen.generate(_base(), 1)


# ----------------------------------------------------------- 值对象不变量


def test_provenance_requires_meta_tag_unless_static():
    with pytest.raises(ContractError):
        VariantProvenance(generator_kind="llm", meta_prompt_tag="")
    with pytest.raises(ContractError):
        VariantProvenance(generator_kind="mystery", meta_prompt_tag="t")
    # static 无 meta-prompt，可为空
    VariantProvenance(generator_kind="static", meta_prompt_tag="")


def test_failure_requires_reason_and_slot():
    with pytest.raises(ContractError):
        VariantGenerationFailure(slot_id="gen-1", reason="")
    with pytest.raises(ContractError):
        VariantGenerationFailure(slot_id="", reason="why")


def test_outcome_rejects_duplicate_slot_ids():
    base = _base()
    v2 = PromptVariant(prompt_id="alpha.prompt.one", version=2,
                       parent_version=1, text="t")
    gv = GeneratedVariant(slot_id="gen-1", variant=v2,
                          provenance=VariantProvenance(
                              generator_kind="static", meta_prompt_tag=""))
    with pytest.raises(ContractError, match="slot"):
        VariantGenerationOutcome(
            base=base, variants=(gv,),
            failures=(VariantGenerationFailure(slot_id="gen-1",
                                               reason="dup slot"),))


# --------------------------------------------------------------- 引擎纯度


@pytest.mark.parametrize("module_path", [
    "../agent/engine/rsi/variant_generation.py",
    "../agent/engine/rsi/fewshot_optimizer.py",
    "../agent/engine/rsi/prompt_search_job.py",
])
def test_engine_modules_do_not_import_packs_or_llm_runtime(module_path):
    src = Path(module_path).read_text(encoding="utf-8")
    tree = ast.parse(src)
    banned = ("app.packs", "app.runtime", "openai", "anthropic")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(banned), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith(banned), module
