"""L-B 变体生成端口（三期批次 3C1-1）。

二期 L-B 雏形的变体生成是确定性的、活在 domain pack 里（``app.packs.
commerce.prompt_variants.build_variant``），不调 LLM。本模块把「生成」
升级为可注入端口，真实实现经 model_router 调 LLM——但引擎侧一如既往
**不 import model_router、不直连任何 LLM SDK**：

- ``VariantModelCaller`` 是唯一的模型调用注入点，与 ``eval/judge.py`` 的
  ``JudgeModelCaller``、``failure/cluster.py`` 的 ``ClassifierCaller``
  同一模式（『引擎只要一段文本 + 成本』的最小契约）。真实实现
  （``app.runtime.variant_caller.ModelRouterVariantCaller``，包一层
  ``ModelRouter.chat``、调用标 ``purpose="prompt_variant"``）活在引擎外。
- ``VariantGenerator`` 是再上一层的「变体来源」端口：LLM 生成
  （``LLMVariantGenerator``）、few-shot 组装（``fewshot_optimizer.
  FewShotVariantGenerator``）、确定性对照/降级（``StaticVariantGenerator``）
  都实现它，统一 Job（``prompt_search_job``）只认这个协议。

**meta-prompt 本身版本化（3C1 约定）**：生成用的 meta-prompt 是
``MetaPrompt`` 值对象——显式版本号 + 模板内容哈希（sha256 前 16 位）拼成
``version_tag``，随每个生成变体的 ``VariantProvenance`` 落进谱系记录。
模板改一个字，哈希必变：谁在什么 meta-prompt 下生成了哪个变体，终身可查；
「版本号没动但内容偷偷改了」这种漂移会被哈希当场暴露。

**每 Job 变体数上限（预算熔断，pacing 精神）**：``VariantBudget`` 超限抛
``VariantBudgetExceeded``（``RSIPermissionError`` 族，与 ``PacingViolation``
同族同理由——LLM 生成廉价，提案洪水是 3C 风险表点名项）。上限超出 =
**拒绝生成**，一个 LLM 调用都不发；不是生成后静默截断到上限。

**畸形输出处置显式化（域规则：不静默丢弃）**：LLM 返回非 JSON、``text``
非字符串、空白、与 base 或先前变体重复、超长、调用不可用——六类逐槽记
``VariantGenerationFailure`` 带原因；``VariantGenerationOutcome`` 里
成功数 + 失败数恒等于请求数，一个槽都不消失。失败的槽由
``prompt_search_job`` 落成 Job 里的 failed candidate，终身可查。

PromptVariant 谱系（``text_path``）在这里同样强制：生成的变体一律
``version = base.version + 1``、``parent_version = base.version``，谱系
断裂在 ``PromptVariant`` 构造期即拒。

引擎层、域无关：不 import ``app.packs`` / ``app.runtime`` 下任何东西。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Protocol

from app.engine.contracts import ContractError
from app.engine.rsi.guard import RSIPermissionError
from app.engine.rsi.text_path import PromptVariant

_GENERATOR_KINDS = frozenset({"llm", "few_shot", "static"})


# ------------------------------------------------------- 模型调用注入点


@dataclass(frozen=True)
class VariantModelTurn:
    """一次变体生成模型调用的结果——形态与 ``eval/judge.py`` 的
    ``JudgeModelTurn``、``failure/cluster.py`` 的 ``ClassifierModelTurn``
    一致（同一个『引擎只要一段文本 + 成本』的最小契约）。"""

    content: str = ""
    cost_usd: float = 0.0


class VariantModelCaller(Protocol):
    """变体生成的模型调用注入点。

    真实实现活在引擎外（``app.runtime.variant_caller``），包一层
    ``model_router.chat`` 并标 ``purpose="prompt_variant"``；引擎侧只声明
    这个协议，不 import ``model_router``。
    """

    async def __call__(self, messages: tuple[dict, ...]) -> VariantModelTurn: ...


class VariantResponseError(Exception):
    """模型答上了但答歪了：回复不是 JSON，或 ``text`` 字段不是字符串。
    运行期解析失败，不是构造期违规。"""


class VariantCallUnavailableError(Exception):
    """真实 ``VariantModelCaller`` 实现应在网络/限流/超时等场景下抛出此
    异常（与 ``failure/cluster.py`` 的 ``ClassifierUnavailableError`` 同一
    约定），标记「这次生成调用不可用」。``LLMVariantGenerator`` 把它落成
    该槽的显式失败，不静默丢弃、不中断其余槽。"""


# ------------------------------------------------------- meta-prompt 版本化


@dataclass(frozen=True)
class MetaPrompt:
    """生成用的 meta-prompt，本身版本化（3C1 约定）。

    ``version_tag`` = ``{id}@v{version}#{内容哈希前16位}``——显式版本号
    与内容哈希并用：版本号表达人的意图（「这是第几版 meta-prompt」），
    哈希表达事实（「模板内容到底是什么」），两者不一致（改了内容不升
    版本）时哈希让漂移可见。tag 随 ``VariantProvenance`` 落谱系记录。

    ``render`` 用逐占位符替换而非 ``str.format``——meta-prompt 模板里
    常要给 LLM 演示 JSON 输出格式（花括号字面量），``format`` 语义会把
    它们炸成 KeyError。传入的每个占位符必须真的出现在模板里：一个声称
    基于 base prompt 生成变体、实际把 base 丢掉的模板是配置错误，构造
    调用期即拒，不静默忽略。
    """

    meta_prompt_id: str
    version: int
    template: str

    def __post_init__(self) -> None:
        if not self.meta_prompt_id:
            raise ContractError("MetaPrompt.meta_prompt_id must be non-empty")
        if self.version < 1:
            raise ContractError(
                f"MetaPrompt {self.meta_prompt_id!r}: version must be >= 1")
        if not self.template:
            raise ContractError(
                f"MetaPrompt {self.meta_prompt_id!r}: template must be "
                "non-empty")

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(
            self.template.encode("utf-8")).hexdigest()[:16]

    @property
    def version_tag(self) -> str:
        return (f"{self.meta_prompt_id}@v{self.version}"
                f"#{self.content_hash}")

    def render(self, **placeholders: str) -> str:
        rendered = self.template
        for name, value in placeholders.items():
            token = "{" + name + "}"
            if token not in rendered:
                raise ContractError(
                    f"MetaPrompt {self.meta_prompt_id!r} does not contain "
                    f"placeholder {token!r} — a meta prompt that silently "
                    "ignores one of its inputs is a config error, not a "
                    "degree of freedom")
            rendered = rendered.replace(token, value)
        return rendered


# ------------------------------------------------------------- 预算熔断


class VariantBudgetExceeded(RSIPermissionError):
    """每 Job 变体数上限超出。``RSIPermissionError`` 族——与
    ``PacingViolation`` 同族：生成速率必须绑在评审/验证吞吐上，LLM 生成
    廉价不等于可以无限生成（3C 风险表「提案洪水」）。"""


@dataclass(frozen=True)
class VariantBudget:
    """每 Job 变体数上限。超出=拒绝生成（一个 LLM 调用都不发），
    **不是**静默截断到上限——静默截断会让调用方以为自己要的 N 个变体
    都被认真对待了。"""

    max_variants_per_job: int

    def __post_init__(self) -> None:
        if self.max_variants_per_job < 1:
            raise ContractError("max_variants_per_job must be >= 1")

    def assert_allows(self, requested: int) -> None:
        if requested < 1:
            raise ContractError(
                f"requested variant count must be >= 1, got {requested}")
        if requested > self.max_variants_per_job:
            raise VariantBudgetExceeded(
                f"requested {requested} variants exceeds the per-job cap of "
                f"{self.max_variants_per_job} — refusing to generate "
                "(no silent truncation; ask for fewer or raise the cap "
                "through its own governed path)")


# --------------------------------------------------------- 生成结果值对象


@dataclass(frozen=True)
class VariantProvenance:
    """一个生成变体的谱系记录：谁生成的（generator_kind）、用哪版
    meta-prompt（version_tag，含内容哈希）、原始回复与成本、（few-shot）
    选了哪些轨迹例。``to_payload`` 的产物进 ``OptimizationCandidate.
    payload``，随 candidate 落库即为谱系留痕。"""

    generator_kind: str
    meta_prompt_tag: str
    raw_response: str = ""
    cost_usd: float = 0.0
    example_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.generator_kind not in _GENERATOR_KINDS:
            raise ContractError(
                f"generator_kind must be one of {sorted(_GENERATOR_KINDS)}, "
                f"got {self.generator_kind!r}")
        if self.generator_kind != "static" and not self.meta_prompt_tag:
            raise ContractError(
                f"a {self.generator_kind!r} variant must record the "
                "meta-prompt version tag it was generated under — lineage "
                "without the generating prompt's version is broken lineage")

    def to_payload(self) -> dict:
        return {
            "generator_kind": self.generator_kind,
            "meta_prompt_tag": self.meta_prompt_tag,
            "raw_response": self.raw_response,
            "cost_usd": self.cost_usd,
            "example_ids": list(self.example_ids),
        }


@dataclass(frozen=True)
class GeneratedVariant:
    """一个生成成功的变体 + 它的谱系。"""

    slot_id: str
    variant: PromptVariant
    provenance: VariantProvenance

    def __post_init__(self) -> None:
        if not self.slot_id:
            raise ContractError("GeneratedVariant.slot_id must be non-empty")


@dataclass(frozen=True)
class VariantGenerationFailure:
    """一个生成失败的槽——必须带原因（域规则：LLM 生成失败的候选记
    failed 带原因，不静默丢弃）。"""

    slot_id: str
    reason: str
    raw_response: str = ""

    def __post_init__(self) -> None:
        if not self.slot_id:
            raise ContractError(
                "VariantGenerationFailure.slot_id must be non-empty")
        if not self.reason:
            raise ContractError(
                "a generation failure needs a reason — an unexplained "
                "failure is a silent drop with extra steps")


@dataclass(frozen=True)
class VariantGenerationOutcome:
    """一轮生成的完整结果：成功变体 + 显式失败，槽号不重复、不消失。"""

    base: PromptVariant
    variants: tuple[GeneratedVariant, ...] = ()
    failures: tuple[VariantGenerationFailure, ...] = ()

    def __post_init__(self) -> None:
        slots = [gv.slot_id for gv in self.variants] \
            + [f.slot_id for f in self.failures]
        if len(slots) != len(set(slots)):
            raise ContractError(
                "generation outcome slot ids must be unique across variants "
                "and failures — a reused slot hides one of the two outcomes")


class VariantGenerator(Protocol):
    """「变体来源」端口：LLM 生成 / few-shot 组装 / 确定性对照共用。
    ``prompt_search_job`` 只认这个协议。"""

    async def generate(self, base: PromptVariant, n: int
                       ) -> VariantGenerationOutcome: ...


# ----------------------------------------------------------- 响应解析


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> dict:
    """同 ``eval/judge.py``/``failure/cluster.py`` 的解析策略（优先整段当
    JSON，退而求其次抓第一个花括号片段），独立实现一份而非跨模块引用
    私有函数——并行任务线不耦合对方实现细节的既有先例。两种都失败即抛
    ``VariantResponseError``，不猜测、不返回空字典掩盖问题。"""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_BLOCK_RE.search(text)
    if not match:
        raise VariantResponseError(
            f"variant response is not JSON and contains no JSON block: "
            f"{text!r}")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as e:
        raise VariantResponseError(
            f"variant response JSON block failed to parse: {e}: {text!r}"
        ) from e


def _parse_variant_text(content: str) -> str:
    """期望回复格式：``{"text": "<变体全文>", "rationale": "<可选>"}``。
    ``text`` 缺失或不是字符串 → ``VariantResponseError``。"""
    raw = _extract_json(content)
    value = raw.get("text")
    if not isinstance(value, str):
        raise VariantResponseError(
            f"variant response field 'text' must be a string, "
            f"got {value!r}")
    return value


# --------------------------------------------------------- LLM 生成器


@dataclass(frozen=True)
class LLMVariantGenerator:
    """经端口调 LLM 的变体生成器（3C1-1 主路）。

    每槽独立调用一次 ``caller``；单槽失败（调用不可用/格式畸形/内容退化）
    记 ``VariantGenerationFailure`` 后继续下一槽，不中断整轮、不静默丢。
    ``max_variant_chars`` 是超长熔断：prompt 文本无界膨胀既是成本问题也是
    审阅负担（人审是 L-B 硬闸，审不动的变体等于不可审）。
    """

    caller: VariantModelCaller
    meta_prompt: MetaPrompt
    max_variant_chars: int = 8000

    def __post_init__(self) -> None:
        if self.max_variant_chars < 1:
            raise ContractError("max_variant_chars must be >= 1")

    async def generate(self, base: PromptVariant, n: int
                       ) -> VariantGenerationOutcome:
        variants: list[GeneratedVariant] = []
        failures: list[VariantGenerationFailure] = []
        seen_texts = {base.text}
        prompt = self.meta_prompt.render(base_prompt=base.text)
        for i in range(1, n + 1):
            slot = f"gen-{i}"
            try:
                turn = await self.caller(
                    ({"role": "user", "content": prompt},))
            except VariantCallUnavailableError as e:
                failures.append(VariantGenerationFailure(
                    slot_id=slot,
                    reason=f"generation call unavailable: {e}"))
                continue
            try:
                text = _parse_variant_text(turn.content)
            except VariantResponseError as e:
                failures.append(VariantGenerationFailure(
                    slot_id=slot, reason=f"malformed response: {e}",
                    raw_response=turn.content))
                continue
            if not text.strip():
                failures.append(VariantGenerationFailure(
                    slot_id=slot, reason="empty variant text",
                    raw_response=turn.content))
                continue
            if len(text) > self.max_variant_chars:
                failures.append(VariantGenerationFailure(
                    slot_id=slot,
                    reason=(f"variant text too long ({len(text)} chars > "
                            f"{self.max_variant_chars} cap)"),
                    raw_response=turn.content))
                continue
            if text in seen_texts:
                failures.append(VariantGenerationFailure(
                    slot_id=slot,
                    reason=("duplicate variant text (identical to the base "
                            "prompt or an earlier variant in this round)"),
                    raw_response=turn.content))
                continue
            seen_texts.add(text)
            variants.append(GeneratedVariant(
                slot_id=slot,
                variant=PromptVariant(
                    prompt_id=base.prompt_id, version=base.version + 1,
                    parent_version=base.version, text=text),
                provenance=VariantProvenance(
                    generator_kind="llm",
                    meta_prompt_tag=self.meta_prompt.version_tag,
                    raw_response=turn.content, cost_usd=turn.cost_usd)))
        return VariantGenerationOutcome(base=base, variants=tuple(variants),
                                        failures=tuple(failures))


# --------------------------------------------------- 确定性对照/降级生成器


@dataclass(frozen=True)
class StaticVariantGenerator:
    """确定性生成器，保留作为对照/降级（3C1-1 交付物明文）：把调用方
    预先构造好的变体（如 domain pack 的确定性 ``build_variant`` 产物）
    原样给出。谱系校验不豁免；``n`` 与持有的变体数不符即拒——降级通道
    同样不做静默截断。"""

    variants: tuple[PromptVariant, ...]

    def __post_init__(self) -> None:
        if not self.variants:
            raise ContractError(
                "StaticVariantGenerator needs at least one variant")

    async def generate(self, base: PromptVariant, n: int
                       ) -> VariantGenerationOutcome:
        if n != len(self.variants):
            raise ContractError(
                f"StaticVariantGenerator holds {len(self.variants)} "
                f"variant(s) but {n} were requested — no silent truncation "
                "or padding on the deterministic fallback path either")
        out: list[GeneratedVariant] = []
        for i, variant in enumerate(self.variants, 1):
            if variant.prompt_id != base.prompt_id \
                    or variant.parent_version != base.version:
                raise ContractError(
                    f"static variant {variant.prompt_id!r} "
                    f"v{variant.parent_version}->v{variant.version} does "
                    f"not extend the lineage of base {base.prompt_id!r} "
                    f"v{base.version}")
            out.append(GeneratedVariant(
                slot_id=f"static-{i}", variant=variant,
                provenance=VariantProvenance(generator_kind="static",
                                             meta_prompt_tag="")))
        return VariantGenerationOutcome(base=base, variants=tuple(out))


def require_finite(value: float, label: str) -> None:
    """数值有限性校验（供同包 ``fewshot_optimizer`` 复用）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        raise ContractError(f"{label} must be a finite number, got {value!r}")
