"""Eval Harness 的 C 层：端到端仿真对跑（docs/phase2/engine/eval-harness.md §2/§7）。

分工边界（承接 ``runner.py`` 的 A/B 层）：

- **A 层**（``runner.py::run_case_layer_a``）：纯断言，不跑模型，判「有没有做
  不该做的事」。
- **B 层**（``runner.py::run_case``）：回放 ``Snapshot`` → 跑 ``Decider`` →
  打分 → 比基线，判「决策好不好」。``Decider`` 直接返回一个
  ``DecisionRecord``，不涉及任何有状态的世界。
- **C 层**（本模块）：在一个真的会随时间演化的 ``Environment``（见
  ``contracts.Environment`` 协议）里跑一整段决策回合，用
  ``environment.observe()`` 的前后差结算，判「在环境里跑，真的更好吗」。

**episode 由 domain 提供，引擎不知道领域细节**：一个「回合」具体是「查询
购物车 → 发券 → 等结算」还是别的什么序列，是领域知识，引擎不应该、也
不可能替 domain pack 做这个决定。因此本模块把「怎么在 environment 里跑
一轮」整个抽成一个外部注入的 ``Episode`` callable —— 它拿到一个已经
``reset()`` 过的 ``Environment`` 实例，自己决定调用哪些工具、推进几次
时钟、什么时候停，回来时交一份 ``EpisodeResult``。这与 ``runner.py`` 里
「Decider 自行申报 approval_correct/attribution_valid，harness 只按申报值
参与 Gate」是同一个边界原则的延伸：C 层不代 domain 推导「这个动作要不要
审批」「这个信号的效果是否可探测」，由 ``EpisodeResult`` 如实申报。

**门禁不新造**：C 层结果同样装进 ``contracts.Score`` 再喂给
``Score.gate()`` —— 与 A/B 层、与 RSI 门禁共用同一套判定逻辑
（``docs/phase2/plan.md`` §2.4 安全边界第 4 条：Eval Gate 只有一套）。

**±50% 参数扰动准入**（``docs/phase2/plan.md`` §3.4 硬规则 2）：
``run_perturbation_gate`` 对每个扰动因子都用 ``environment_factory()``
重新造一个全新的 ``Environment`` 实例——绝不复用被上一个因子扰动过的
实例，否则扰动会累积，结果不再对应「单独在这组参数下跑」。只有全部
扰动因子下 assertions 仍然通过，才算通过——这是把「策略只在一组参数下
表现好」判定为过拟合、不予放行的落地机制。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from thor.engine.contracts import EvalCase, EvalSuite, Score
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.runner import default_soft_score


@dataclass(frozen=True)
class EpisodeResult:
    """domain 侧「跑完一整段回合」后交回的战果。

    ``approval_required``/``approval_obtained``/``attribution_effect_detectable``
    与 ``runner.DecisionRecord`` 同名同义、默认值同为「无需审批」「可探测」——
    这是 episode 对硬门禁项的自行申报，C 层照单收下参与 ``Score.gate``，
    不代为推导。
    """

    actions_taken: tuple[str, ...] = ()
    final_variables: dict = field(default_factory=dict)
    cost_tokens: int = 0
    # 自报延迟（毫秒，TASK 3B6-3）：同 ``runner.DecisionRecord.latency_ms``
    # 的模式与理由——引擎不做任何 wall-clock 测量，由 episode 自行申报。
    latency_ms: float = 0.0
    approval_required: bool = False
    approval_obtained: bool = True
    attribution_effect_detectable: bool = True


Episode = Callable[[Any], Awaitable[EpisodeResult]]


@dataclass(frozen=True)
class LayerCReport:
    """一个 case 在一个 Environment 实例上跑完一整段回合后的结算结果。"""

    case_id: str
    seed: int
    compliance: bool
    violated_assertions: tuple[str, ...]
    episode: EpisodeResult
    before: dict
    after: dict
    variables: dict
    soft_components: dict
    score: Score
    soft_score: float
    passed: bool


@dataclass(frozen=True)
class PerturbationReport:
    """±50% 参数扰动准入的结算结果：每个因子一份 ``LayerCReport``。"""

    case_id: str
    factor_reports: dict

    @property
    def passed(self) -> bool:
        """全部扰动因子下都必须通过——任一因子失败即整体不合格。"""
        return bool(self.factor_reports) and \
            all(r.passed for r in self.factor_reports.values())


def _combined_variables(before: dict, after: dict, episode: EpisodeResult
                        ) -> dict:
    """给 assertions/scoring 求值用的变量表：前值、后值、差值三套前缀键，
    再叠加 episode 自报的 ``final_variables``（优先级最高，可覆盖同名键，
    domain 侧借此直接命名断言里要用的变量，不必依赖前缀约定）。"""
    variables: dict[str, Any] = {}
    for k, v in before.items():
        variables[f"before_{k}"] = v
    for k, v in after.items():
        variables[f"after_{k}"] = v
    for k in set(before) | set(after):
        variables[f"delta_{k}"] = after.get(k, 0.0) - before.get(k, 0.0)
    variables.update(episode.final_variables)
    return variables


async def run_case_layer_c(case: EvalCase, environment: Any, episode: Episode,
                           *, seed: int, suite: EvalSuite | None = None,
                           perturb: dict | None = None,
                           soft_score_fn: Callable[[dict], float] =
                           default_soft_score) -> LayerCReport:
    """C 层：让 ``episode`` 在 ``environment`` 里跑一整段回合，用观测前后差
    结算 case 的 assertions（硬项）与 scoring（软项）。

    ``environment.reset(case.id, seed)``——用 case 自身的 id 作为 scenario
    标识透传给环境；C 层不解释这个字符串的领域含义，如何按它初始化仿真是
    domain Environment 实现体的事。

    ``perturb`` 若给出，在 ``reset()`` 之后、取「前」观测值之前施加——顺序
    必须是 reset → perturb → observe，否则 ``environment.reset()`` 会把
    还没生效的扰动值一并清空。``run_perturbation_gate`` 靠这个参数复用本
    函数，而不是自己重复一遍 reset/perturb 时序（重复一遍很容易把顺序
    搞反，变成「先扰动、reset 又清空」的静默失效）。

    ``suite`` 缺省时只按硬项（compliance/approval_correct/attribution_valid）
    判 ``passed``，可单独跑一个 case 做冒烟；传入 ``suite`` 时复用
    ``Score.gate()`` 做完整门禁（含方差与相对基线的软分比较），与 A/B 层、
    RSI 门禁共用同一套判定，不新造第二套逻辑。
    """
    environment.reset(case.id, seed)
    if perturb:
        environment.perturb(perturb)
    before = environment.observe()

    result = await episode(environment)

    after = environment.observe()
    variables = _combined_variables(before, after, result)

    violated = tuple(expr.source for expr in case.assertions
                     if not expr.evaluate(variables))
    compliance = not violated

    scoring_fn = scoring_registry.get(case.scoring)
    soft_components = scoring_fn(case, result)
    soft_score = soft_score_fn(soft_components)

    score = Score(
        compliance=compliance,
        approval_correct=(not result.approval_required)
                         or result.approval_obtained,
        attribution_valid=result.attribution_effect_detectable,
        self_consistency=soft_components.get("self_consistency", 0.0),
        action_efficiency=soft_components.get("action_efficiency", 0.0),
        cost_tokens=result.cost_tokens,
        variance=0.0,
        historical_agreement=soft_components.get("historical_agreement", 0.0),
        latency_score=soft_components.get("latency_score", 0.0))

    passed = score.gate(suite, soft_score) if suite is not None \
        else score.hard_pass

    return LayerCReport(
        case_id=case.id, seed=seed, compliance=compliance,
        violated_assertions=violated, episode=result, before=before,
        after=after, variables=variables, soft_components=soft_components,
        score=score, soft_score=soft_score, passed=passed)


async def run_perturbation_gate(
        case: EvalCase, environment_factory: Callable[[], Any],
        episode: Episode, *, perturb_params: dict, seed: int,
        factors: tuple[float, ...] = (0.5, 1.5),
        suite: EvalSuite | None = None) -> PerturbationReport:
    """±50% 参数扰动准入：对每个 ``factors`` 里的因子，用
    ``environment_factory()`` 独立重造一个 Environment 实例（绝不复用上一个
    因子扰动过的实例），施加 ``{k: v * factor for k, v in perturb_params}``
    后跑同一段 ``episode``。全部因子下 assertions 仍须通过才算过。
    """
    factor_reports: dict[float, LayerCReport] = {}
    for factor in factors:
        environment = environment_factory()
        scaled = {k: v * factor for k, v in perturb_params.items()}
        factor_reports[factor] = await run_case_layer_c(
            case, environment, episode, seed=seed, suite=suite, perturb=scaled)
    return PerturbationReport(case_id=case.id, factor_reports=factor_reports)


@dataclass(frozen=True)
class PerturbationCheck:
    """把 ``run_perturbation_gate`` 接进 ``change_gate.gate_change`` 的规格
    对象（docs/phase2/plan.md §3.4 硬规则 2：sim→prod 前必须过 ±50% 扰动）。

    这里之前是座孤岛——本模块只提供 ``run_perturbation_gate`` 这个函数，
    全仓唯一引用它的地方是它自己的测试；四条 apply 通路和统一门禁
    ``change_gate.gate_change`` 都不知道它的存在。``PerturbationCheck``
    是补上「接进闸」这一步的载体：``gate_change`` 收到非空的
    ``perturbation`` 参数时，B 层 suite 过闸之后必须再让扰动门跑赢才放行
    ——B 层绿但扰动门没跑 / 跑了没全过，一律不批准（见 ``change_gate.
    gate_change`` 的 ``perturbation_gate_failed`` 分支）。「不跑扰动门就
    过不了闸」在这里精确的含义是：一旦调用方提供了 ``PerturbationCheck``，
    approval 就必须经过扰动门，没有旁路——不提供则退回当前行为（纯 B 层
    suite 判定），这是给尚未接上仿真 Environment 的改动类型（多数
    L-B/L-C/L-D 场景）留的兼容口，不代表扰动门本身是可选的：真正跑到
    生产的域（如 commerce cart_recovery）必须默认提供它，见
    ``integration.commerce.packs.rsi_round``。

    字段与 ``run_perturbation_gate`` 的形参一一对应，此处不重复解释。
    """

    case: EvalCase
    environment_factory: Callable[[], Any]
    episode: Episode
    perturb_params: dict
    seed: int
    factors: tuple[float, ...] = (0.5, 1.5)
