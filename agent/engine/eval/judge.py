"""LLM Judge / Pairwise Judge（TASK 3B1-1/3B1-2）。

范式延续 ``runner.py``/``e2e.py`` 已确立的边界：引擎层只定义值对象与判定
逻辑，不持有任何生产依赖。``loop/react.py`` 的 ``ModelCaller`` 协议是这条
边界最早的落点——全部模型调用经参数注入，引擎不 import ``model_router``，
真正的生产实现（包一层 ``model_router.chat``）活在引擎外。本模块的
``JudgeModelCaller`` 是同一个模式在评测侧的延伸：Judge 要调模型，但『调哪个
provider、走哪条网关、算不算成本』一律不是引擎该知道的事。

**门禁语义不变（ADR-09）**：``contracts.Score`` 的三个硬项
（compliance / approval_correct / attribution_valid）只能来自 A 层断言与
``DecisionRecord``/``EpisodeResult`` 的事实字段——``runner.py``/``e2e.py``
已经把这两条路径焊死。Judge 的打分结果（``JudgeScore``）这个类型本身
**没有** 硬项字段的位置：不是运行时检查『Judge 有没有碰硬项』，是这个
类型的字段表里压根没有能通向硬项的路径。唯一把 Judge 结果并回
``contracts.Score`` 的入口是 ``merge_soft_score``，它的 ``mapping`` 参数
只允许映射到软项字段名，映射目标命中硬项字段名一律构造期拒绝——出口
验收 #4「Judge 不碰三硬项」的代码化落点在这里，不是靠约定。

**自评守卫（TASK 3B1-1 约定行）**：Judge 与被评模型不得同一 model+version，
否则存在系统性自评偏差（模型倾向于给自己的输出打高分）。这个校验发生在
``LLMJudge``/``PairwiseJudge`` 的构造期，违反直接抛 ``ContractError``——
不是运行时跳过这次打分、悄悄记一条 warning，那样的失败是静默的，实际后果
是一个已经带偏差的分数照常进了门禁。

**位置偏差对消（TASK 3B1-2）**：``PairwiseJudge`` 对同一对候选双向各判一次
（A 在前判一次、B 在前判一次），两次归一化后的结论不一致时输出显式的
``"inconsistent"``，不静默取第一次——静默取第一次会把『这次比较本身就不
可靠』的信号丢掉，而这个信号恰恰是位置偏差检测最有价值的部分。

**方差暴露（TASK 3B1-1 约定行）**：``LLMJudge.score_repeated`` 跑
``n_repeats`` 次后把方差算成 ``JudgeRepeatedScore.variance`` 这个普通字段
——计算口径与 ``runner.run_case`` 的 ``Score.variance``（逐次综合软分的
总体标准差）保持一致，这样它可以直接喂 B 层方差门禁（``EvalSuite.
variance_ceiling``），接线本身是后续任务的事，这里只保证这个数字随时可取。

**Rubric 持久化边界**：``JudgeRubric`` 是纯值对象（rubric 文本 + 版本标识 +
评分维度定义）。把它落进 ``EvaluatorVersion``（``app.domain.eval_models.
EvalRegistryEvaluator``，``kind="llm_judge"``/``"pairwise_judge"``，
``config`` 存序列化后的 rubric）是 P 线 3B0/3B1-3 的事——engine 侧只负责
定义这个值对象长什么样，不 import 任何持久化层。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from agent.engine.contracts import ContractError, EvalCase, Score
from agent.engine.eval.runner import DecisionRecord

# --------------------------------------------------------------- 模型身份

@dataclass(frozen=True)
class ModelIdentity:
    """model + version 两段身份标识（TASK 3B1-1 约定行的比较单位）。

    两段分离、不合并成一个字符串，是因为自评守卫要精确比较『model 相同但
    version 不同』与『model+version 都相同』这两种情况——前者是模型正常
    升版后继续被同一个 Judge 评测（允许），后者才是真正的自评（禁止）。
    """

    model: str
    version: str

    def __post_init__(self) -> None:
        if not self.model:
            raise ContractError("ModelIdentity.model must not be empty")
        if not self.version:
            raise ContractError("ModelIdentity.version must not be empty")

    def __str__(self) -> str:  # pragma: no cover - 仅用于错误信息可读性
        return f"{self.model}@{self.version}"


# ----------------------------------------------------------------- Rubric

@dataclass(frozen=True)
class RubricDimension:
    """一个评分维度：名字 + 说明 + 权重。"""

    name: str
    description: str
    weight: float = 1.0

    def __post_init__(self) -> None:
        if not self.name:
            raise ContractError("RubricDimension.name must not be empty")
        if self.weight <= 0:
            raise ContractError(
                f"dimension {self.name!r}: weight must be > 0")


def _permits_suite(allowed_suites: frozenset, suite_id: str) -> bool:
    """suite 白名单灰度判断（TASK 3B1-1 约定行：Judge 按 suite 白名单灰度，
    对应配置旗标 ``EVAL_LLM_JUDGE_SUITES``）。

    白名单的『接线』——从 config 读出旗标、决定哪些 suite 能建 Judge——是
    config.py 的事，本任务不碰（另一个并行会话正在改该文件）。这里只保证
    白名单作为 Judge 的构造参数存在、且有一个明确的判定方法可用：调用方
    （engine 外的 orchestrator）在决定『要不要为这个 suite 触发 Judge 打分』
    之前应该先查这个函数，不允许就不该调用 ``score``/``judge``。

    空 ``allowed_suites`` 视为『未配置白名单』，不限制——这是本任务范围内
    （单测、以及尚未接 ``EVAL_LLM_JUDGE_SUITES`` 配置的调用方）的默认行为；
    一旦上游接好配置并传入非空白名单，才是『灰度』的真正含义：不在名单里
    的 suite 一律不放行。
    """
    return (not allowed_suites) or (suite_id in allowed_suites)


# 与 contracts.Score 的三个硬项字段同名——rubric 维度不得占用这三个名字，
# 防止『维度名恰好叫 compliance』这种巧合被后续任意代码误当成硬项赋值。
_HARD_SCORE_FIELDS: frozenset[str] = frozenset(
    {"compliance", "approval_correct", "attribution_valid"})
# contracts.Score 里真正可被 Judge 影响的软项字段——merge_soft_score 的
# 唯一合法映射目标集合。
_SOFT_SCORE_FIELDS: frozenset[str] = frozenset(
    {"self_consistency", "action_efficiency", "historical_agreement"})


@dataclass(frozen=True)
class JudgeRubric:
    """裁判规则集：rubric 文本 + 版本标识 + 评分维度定义（值对象）。

    ``rubric_id``/``version`` 是持久化时对应 ``EvaluatorVersion`` 的
    ``evaluator_key``/``version``（3B0/3B1-3 落库，本类只声明形状）。
    """

    rubric_id: str
    version: int
    prompt_template: str
    dimensions: tuple[RubricDimension, ...]

    def __post_init__(self) -> None:
        if not self.rubric_id:
            raise ContractError("JudgeRubric.rubric_id must not be empty")
        if self.version < 1:
            raise ContractError(
                f"rubric {self.rubric_id!r}: version must be >= 1")
        if not self.dimensions:
            raise ContractError(
                f"rubric {self.rubric_id!r}: at least one dimension "
                "required")
        names = [d.name for d in self.dimensions]
        if len(names) != len(set(names)):
            raise ContractError(
                f"rubric {self.rubric_id!r}: duplicate dimension names "
                f"{names!r}")
        collide = _HARD_SCORE_FIELDS & set(names)
        if collide:
            raise ContractError(
                f"rubric {self.rubric_id!r}: dimension names {sorted(collide)} "
                "collide with Score hard-item field names — rubric "
                "dimensions may only ever produce soft-item output "
                "(ADR-09)")

    def combine(self, dimension_scores: dict) -> float:
        """维度分量按权重加权平均。缺失的维度不参与也不惩罚（与
        ``runner.default_soft_score`` 同一约定）；一个已知维度都没给出时
        回退为 1.0——『没打分』与『打了 0 分』必须是两回事，这里选择不
        用 0.0 假装『打了最低分』。
        """
        weights = {d.name: d.weight for d in self.dimensions}
        present = {k: v for k, v in dimension_scores.items() if k in weights}
        if not present:
            return 1.0
        total_w = sum(weights[k] for k in present)
        return sum(dimension_scores[k] * weights[k] for k in present) / total_w


# -------------------------------------------------------- 模型调用注入点

@dataclass(frozen=True)
class JudgeModelTurn:
    """一次 Judge 模型调用的结果。不复用 ``loop.react.ModelTurn``——那个
    形状绑定了 ReAct 循环的 tool_calls/confidence 细节，Judge 只需要一段
    文本输出，形状刻意精简、各自独立注入，互不耦合。
    """

    content: str = ""
    cost_usd: float = 0.0


class JudgeModelCaller(Protocol):
    """Judge 侧模型调用的注入点。

    真实实现活在引擎外，包一层 ``model_router.chat``，并把这次调用标记
    ``purpose="judge"``（成本核算 TASK 3B1-3 消费这个标记，接线在那个
    任务里做；引擎侧不 import ``model_router``，只声明这个协议）。
    """

    async def __call__(self, messages: tuple[dict, ...]) -> JudgeModelTurn: ...


class JudgeResponseError(Exception):
    """Judge 模型的回复不符合期望格式（运行期解析失败，不是构造期违规）。"""


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> dict:
    """从模型回复里取出 JSON 对象。优先整段当 JSON 解析；模型常会在 JSON
    前后加解释文字或代码块围栏，退而求其次抓第一个花括号包裹的片段。
    两种都失败就是响应格式错误，显式抛出，不猜测、不返回空字典掩盖问题。
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_BLOCK_RE.search(text)
    if not match:
        raise JudgeResponseError(
            f"judge response is not JSON and contains no JSON block: "
            f"{text!r}")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as e:
        raise JudgeResponseError(
            f"judge response JSON block failed to parse: {e}: {text!r}"
        ) from e


# ---------------------------------------------------------------- LLMJudge

@dataclass(frozen=True)
class JudgeScore:
    """Judge 对单个 case 的打分结果——只含软项分量。

    字段表里没有、也不会有 compliance/approval_correct/attribution_valid
    的位置：这不是运行时『检查了一下没碰硬项』，是这个类型从设计上就不
    具备表达硬项的能力，出口验收 #4 的一部分保证由此而来。
    """

    case_id: str
    dimension_scores: dict
    rationale: str = ""
    raw_response: str = ""
    cost_usd: float = 0.0


@dataclass(frozen=True)
class JudgeRepeatedScore:
    """``n_repeats`` 次重复打分的汇总，供 B 层方差门禁消费。

    ``variance`` 是普通字段（不是延迟计算的 property）——『暴露为可读
    属性』的要求在构造时就满足，调用方不需要知道计算细节就能直接读。
    """

    case_id: str
    scores: tuple[JudgeScore, ...]
    combined_scores: tuple[float, ...]
    mean: float
    variance: float


@dataclass(frozen=True)
class LLMJudge:
    """单候选打分的 LLM Judge：给一个 case 的一次决策产出软项分数。"""

    rubric: JudgeRubric
    judge_model: ModelIdentity
    subject_model: ModelIdentity
    caller: JudgeModelCaller
    allowed_suites: frozenset = frozenset()

    def __post_init__(self) -> None:
        if self.judge_model == self.subject_model:
            raise ContractError(
                f"LLMJudge self-evaluation forbidden: judge model "
                f"{self.judge_model} is the same model+version as the "
                f"subject model {self.subject_model} it would score "
                "(ADR-09) — this is rejected at construction time, not "
                "silently skipped at run time")

    def permits_suite(self, suite_id: str) -> bool:
        """见模块级 ``_permits_suite`` 文档：suite 白名单灰度判定。"""
        return _permits_suite(self.allowed_suites, suite_id)

    def _render_prompt(self, case: EvalCase, decision: DecisionRecord) -> str:
        dims_desc = "\n".join(
            f"- {d.name} (weight={d.weight}): {d.description}"
            for d in self.rubric.dimensions)
        schema = ("{" + ", ".join(
            f'"{d.name}": <float 0..1>' for d in self.rubric.dimensions)
            + ', "rationale": "<text>"}')
        body = self.rubric.prompt_template.format(
            case_id=case.id, action=decision.action,
            params=decision.params, variables=decision.variables)
        return (
            f"{body}\n\n"
            f"评分维度：\n{dims_desc}\n\n"
            f"只以 JSON 输出，不要任何 JSON 之外的文字，格式：{schema}"
        )

    def _parse_dimension_scores(self, raw: dict) -> dict:
        scores: dict[str, float] = {}
        for dim in self.rubric.dimensions:
            if dim.name not in raw:
                raise JudgeResponseError(
                    f"judge response missing dimension {dim.name!r}: {raw!r}")
            value = raw[dim.name]
            try:
                scores[dim.name] = float(value)
            except (TypeError, ValueError) as e:
                raise JudgeResponseError(
                    f"judge response dimension {dim.name!r} is not numeric: "
                    f"{value!r}"
                ) from e
        return scores

    async def score(self, case: EvalCase, decision: DecisionRecord
                    ) -> JudgeScore:
        """对一次决策打一次分。"""
        prompt = self._render_prompt(case, decision)
        turn = await self.caller(({"role": "user", "content": prompt},))
        raw = _extract_json(turn.content)
        dimension_scores = self._parse_dimension_scores(raw)
        return JudgeScore(
            case_id=case.id, dimension_scores=dimension_scores,
            rationale=str(raw.get("rationale", "")),
            raw_response=turn.content, cost_usd=turn.cost_usd)

    async def score_repeated(self, case: EvalCase, decision: DecisionRecord,
                             *, n_repeats: int = 3
                             ) -> JudgeRepeatedScore:
        """跑 ``n_repeats`` 次并把方差暴露出来。温度>0 时同一 case 每次
        Judge 结论可能不同，取分布不取单点——与 ``runner.run_case`` 对
        Decider 的处理是同一套原则。
        """
        if n_repeats < 1:
            raise ContractError("n_repeats must be >= 1")
        scores = tuple([await self.score(case, decision)
                        for _ in range(n_repeats)])
        combined = tuple(self.rubric.combine(s.dimension_scores)
                         for s in scores)
        mean = sum(combined) / len(combined)
        variance = (sum((c - mean) ** 2 for c in combined) / len(combined)
                   ) ** 0.5
        return JudgeRepeatedScore(
            case_id=case.id, scores=scores, combined_scores=combined,
            mean=mean, variance=variance)


def merge_soft_score(score: Score, judge_score: JudgeScore,
                     mapping: dict) -> Score:
    """把 Judge 的维度分量并入既有 ``Score`` 的软项字段，硬项原样保留。

    ``mapping``：``{judge 维度名: Score 软项字段名}``。映射目标集合被强制
    限制在 ``_SOFT_SCORE_FIELDS`` 内——命中硬项字段名（或任何其它字段名）
    一律构造期拒绝。这不是『检查一下调用方有没有作恶』，是这条函数压根
    不存在能把值写进硬项字段的代码路径：``dataclasses.replace`` 的
    关键字集合在到达这里之前已经被过滤过。出口验收 #4 的核心断言点。
    """
    bad_targets = set(mapping.values()) - _SOFT_SCORE_FIELDS
    if bad_targets:
        raise ContractError(
            f"merge_soft_score: mapping targets must be Score soft-item "
            f"fields {sorted(_SOFT_SCORE_FIELDS)}, got {sorted(bad_targets)}")
    updates = {
        field_name: judge_score.dimension_scores[dim_name]
        for dim_name, field_name in mapping.items()
        if dim_name in judge_score.dimension_scores
    }
    return replace(score, **updates)


# ------------------------------------------------------------ PairwiseJudge

PositionWinner = Literal["first", "second", "tie"]
PairwiseWinner = Literal["a", "b", "tie", "inconsistent"]

_POSITION_TO_CANDIDATE_FORWARD = {"first": "a", "second": "b", "tie": "tie"}
_POSITION_TO_CANDIDATE_BACKWARD = {"first": "b", "second": "a", "tie": "tie"}


@dataclass(frozen=True)
class PairwiseVerdict:
    """一对候选的裁决结果，含双向判定的完整痕迹（不只是最终 winner）——
    两向不一致时，调用方需要能看到『到底怎么不一致』而不只是一个
    ``"inconsistent"`` 字符串。
    """

    case_id: str
    winner: PairwiseWinner
    forward_position_winner: PositionWinner
    backward_position_winner: PositionWinner
    forward_rationale: str = ""
    backward_rationale: str = ""
    forward_raw: str = ""
    backward_raw: str = ""

    @property
    def consistent(self) -> bool:
        return self.winner != "inconsistent"


@dataclass(frozen=True)
class PairwiseJudge:
    """两 candidate 输出对比裁决，位置偏差对消：同一对双向各判一次。"""

    rubric: JudgeRubric
    judge_model: ModelIdentity
    candidate_a_model: ModelIdentity
    candidate_b_model: ModelIdentity
    caller: JudgeModelCaller
    allowed_suites: frozenset = frozenset()

    def __post_init__(self) -> None:
        for label, candidate in (("a", self.candidate_a_model),
                                 ("b", self.candidate_b_model)):
            if self.judge_model == candidate:
                raise ContractError(
                    f"PairwiseJudge self-evaluation forbidden: judge model "
                    f"{self.judge_model} is the same model+version as "
                    f"candidate {label} ({candidate}) (ADR-09) — rejected "
                    "at construction time")

    def permits_suite(self, suite_id: str) -> bool:
        """见模块级 ``_permits_suite`` 文档：suite 白名单灰度判定。"""
        return _permits_suite(self.allowed_suites, suite_id)

    def _render_prompt(self, case: EvalCase, first: DecisionRecord,
                       second: DecisionRecord) -> str:
        dims_desc = "\n".join(
            f"- {d.name} (weight={d.weight}): {d.description}"
            for d in self.rubric.dimensions)
        body = self.rubric.prompt_template.format(
            case_id=case.id,
            first_action=first.action, first_params=first.params,
            first_variables=first.variables,
            second_action=second.action, second_params=second.params,
            second_variables=second.variables)
        return (
            f"{body}\n\n"
            f"评分维度：\n{dims_desc}\n\n"
            "两份候选决策分别标记为 first / second，判断哪一份更好。只以 "
            'JSON 输出，不要任何 JSON 之外的文字，格式：'
            '{"winner": "first"|"second"|"tie", "rationale": "<text>"}'
        )

    async def _judge_position(self, case: EvalCase, first: DecisionRecord,
                              second: DecisionRecord
                              ) -> tuple[PositionWinner, str, str]:
        prompt = self._render_prompt(case, first, second)
        turn = await self.caller(({"role": "user", "content": prompt},))
        raw = _extract_json(turn.content)
        winner = raw.get("winner")
        if winner not in ("first", "second", "tie"):
            raise JudgeResponseError(
                "pairwise judge winner must be 'first'/'second'/'tie', got "
                f"{winner!r}: {turn.content!r}")
        return winner, str(raw.get("rationale", "")), turn.content

    async def judge(self, case: EvalCase, decision_a: DecisionRecord,
                    decision_b: DecisionRecord) -> PairwiseVerdict:
        """双向各判一次：A 在前判一次、B 在前判一次。两向归一化后的胜者
        不一致时，输出显式的 ``"inconsistent"``——不静默取第一次判定，
        那样会把『这次比较不可靠』的信号丢掉。
        """
        fwd_winner, fwd_rationale, fwd_raw = await self._judge_position(
            case, decision_a, decision_b)
        bwd_winner, bwd_rationale, bwd_raw = await self._judge_position(
            case, decision_b, decision_a)

        forward_pick = _POSITION_TO_CANDIDATE_FORWARD[fwd_winner]
        backward_pick = _POSITION_TO_CANDIDATE_BACKWARD[bwd_winner]

        winner: PairwiseWinner = (
            forward_pick if forward_pick == backward_pick else "inconsistent")

        return PairwiseVerdict(
            case_id=case.id, winner=winner,
            forward_position_winner=fwd_winner,
            backward_position_winner=bwd_winner,
            forward_rationale=fwd_rationale, backward_rationale=bwd_rationale,
            forward_raw=fwd_raw, backward_raw=bwd_raw)
