"""Domain Pack 六件套契约。

X 应用（电商 / 内容SEO / ...）通过 Tools · Signals · Playbooks · Objectives ·
Environment · Evals 六个契约接入引擎。定义完这六件事，加新业务 ≈ 上架一个
domain pack，agent 本体不重建。

契约设计的唯一验收标准：**接入第二个 domain 时引擎代码改动 = 0 行**。
因此本文件的所有字段都经过「电商」与「内容/SEO」双域校验；标 ``[C1]``~``[C6]``
的字段是被 SEO 域打出来的洞——若只按电商设计，这些字段不会存在。
冲突清单见 docs/phase2/engine/domain-pack-contracts.md §0。

**校验发生在构造期**：违反不变量直接抛 ``ContractError``，不等到运行时。
理由是这些约束（不可逆动作必须人审、外部信号必须声明噪声）一旦漏掉，
失败都是静默的——错误的决策照常执行，只是结论不可信。
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Protocol, runtime_checkable

from agent.risk.expression import ExpressionError, SafeExpression

# ---------------------------------------------------------------- 基础类型

Reversibility = Literal["reversible", "compensable", "irreversible"]
RiskLevel = Literal["low", "medium", "high", "critical"]
Origin = Literal["internal", "external"]
Agg = Literal["sum", "avg", "last", "max", "min"]
Attribution = Literal["holdout", "switchback", "synthetic_control"]
ConstraintType = Literal["bound", "quota", "allowlist", "forbidden"]
AutonomyLevel = Literal["L0", "L1", "L2", "L3"]
Direction = Literal["up", "down"]
Verdict = Literal["hit", "miss", "inconclusive", "confounded"]

_RISK_ORDER = ("low", "medium", "high", "critical")


class ContractError(Exception):
    """契约校验失败。构造期抛出，不进入运行时。"""


# ---------------------------------------------------------------- 时长

_DURATION_RE = re.compile(r"^(\d+)(s|m|h|d|w)$")
_DURATION_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str) -> int:
    """``"7d"`` → 604800 秒。

    只接受单个「整数+单位」，不支持 ``"1d12h"`` 这类复合写法——契约里的时长都是
    量级估计（观测窗口 7 天还是 90 天），复合精度没有意义，反而增加解析歧义。
    """
    m = _DURATION_RE.match(str(text).strip())
    if not m:
        raise ContractError(
            f"invalid duration {text!r}; expected like '0s' / '7d' / '90d'")
    return int(m.group(1)) * _DURATION_UNIT[m.group(2)]


# ---------------------------------------------------------------- 表达式

def _expr_names(compiled: SafeExpression) -> set[str]:
    """抽出表达式引用的全部变量名（排除白名单函数名）。"""
    names: set[str] = set()
    funcs: set[str] = set()
    for node in ast.walk(compiled._tree):  # noqa: SLF001 —— 同层内部约定
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            funcs.add(node.func.id)
        elif isinstance(node, ast.Name):
            names.add(node.id)
    return names - funcs


@dataclass(frozen=True)
class Expr:
    """带变量声明的安全表达式。

    直接用 ``app.risk.expression`` 有一个对资损场景致命的坑：它的 ``ast.Name``
    分支是 ``vars_.get(node.id, 0)`` —— **变量名拼错会静默变成 0**。
    对 ``price_cents >= cost_cents * 1.1`` 这种护栏，``cost_cents`` 一旦拼错就
    恒真，护栏失效且无任何告警。

    所以这里在编译期把表达式引用的变量名全部抽出来，求值时缺一个就报错。
    宁可拒绝求值，也不能让一条失效的护栏假装自己在生效。
    """

    source: str
    _compiled: SafeExpression = field(repr=False, compare=False)
    variables: frozenset[str] = field(default_factory=frozenset)

    @staticmethod
    def compile(source: str) -> "Expr":
        try:
            compiled = SafeExpression(source)
        except ExpressionError as e:
            raise ContractError(f"bad expression {source!r}: {e}") from e
        return Expr(source=source, _compiled=compiled,
                    variables=frozenset(_expr_names(compiled)))

    def evaluate(self, variables: dict[str, Any]) -> bool:
        missing = self.variables - variables.keys()
        if missing:
            raise ContractError(
                f"expression {self.source!r} needs undefined variables: "
                f"{sorted(missing)}")
        return self._compiled.evaluate(variables)


# ---------------------------------------------------------------- 1. Tools

@dataclass(frozen=True)
class ApprovalRule:
    """审批规则。

    一期用的是 ``requires_approval: bool``，表达不了「金额 > $500 才需审批」。
    ``when`` 复用风控 AST 白名单 DSL，不新造语法。
    """

    always: bool = False
    when: Expr | None = None
    approver_role: str = "tenant_admin"

    @staticmethod
    def never() -> "ApprovalRule":
        return ApprovalRule()

    @staticmethod
    def gated(when: str, approver_role: str = "tenant_admin") -> "ApprovalRule":
        return ApprovalRule(when=Expr.compile(when), approver_role=approver_role)

    @staticmethod
    def mandatory(approver_role: str = "tenant_admin") -> "ApprovalRule":
        return ApprovalRule(always=True, approver_role=approver_role)

    def required(self, variables: dict[str, Any]) -> bool:
        if self.always:
            return True
        if self.when is None:
            return False
        return self.when.evaluate(variables)


@dataclass(frozen=True)
class Compensation:
    """补偿动作。``compensable`` 工具必填。

    ``arg_mapping`` 把原调用的入参/出参映射到补偿工具的入参，
    例如 ``{"shipment_id": "$output.shipment_id"}``。
    """

    tool: str
    arg_mapping: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CostHint:
    """一次调用的成本。三种成本都要能进 Objective 的约束检查：

    - ``money_cents``    真金白银（采购、投放）
    - ``quota``          外部配额 [C5]（API 调用数、内容生产预算）
    - ``latency_ms_p50`` 时延，用于循环的边际收益判断
    """

    money_cents: int = 0
    quota: dict[str, int] = field(default_factory=dict)
    latency_ms_p50: int = 0


@dataclass(frozen=True)
class ToolSpec:
    """工具契约。

    命名必须是 ``<domain>.<entity>.<action>``，且 ``version`` 语义变更即升版——
    历史轨迹回放要靠版本号解释「当时这个工具是什么语义」。
    """

    name: str
    version: int
    domain: str
    description: str
    input_schema: dict
    output_schema: dict
    risk: RiskLevel
    approval: ApprovalRule
    reversibility: Reversibility          # [C3]
    idempotency_key: str
    compensation: Compensation | None = None
    preview: str | None = None
    effect_signals: tuple[str, ...] = ()
    cost: CostHint | None = None

    def __post_init__(self) -> None:
        if self.name.count(".") < 2:
            raise ContractError(
                f"tool name must be '<domain>.<entity>.<action>': {self.name!r}")
        if not self.name.startswith(f"{self.domain}."):
            raise ContractError(
                f"tool {self.name!r} must be namespaced under domain "
                f"{self.domain!r}")
        if self.version < 1:
            raise ContractError(f"tool {self.name!r}: version must be >= 1")
        if self.risk not in _RISK_ORDER:
            raise ContractError(f"tool {self.name!r}: bad risk {self.risk!r}")

        # 不变量 3：不可逆动作必须人看过，且必须能预览「将要发生什么」。
        # 做成构造期强制而非流程约定——流程约定会被赶工绕过。
        if self.reversibility == "irreversible":
            if not self.approval.always:
                raise ContractError(
                    f"tool {self.name!r} is irreversible: "
                    "approval.always must be True")
            if not self.preview:
                raise ContractError(
                    f"tool {self.name!r} is irreversible: preview tool required")
        if self.reversibility == "compensable" and self.compensation is None:
            raise ContractError(
                f"tool {self.name!r} is compensable: compensation required")
        if self.reversibility == "reversible" and self.compensation is not None:
            raise ContractError(
                f"tool {self.name!r} is reversible: compensation is meaningless "
                "— use 'compensable' if it cannot be fully undone")
        if "{" not in self.idempotency_key:
            raise ContractError(
                f"tool {self.name!r}: idempotency_key must be a template "
                f"(got {self.idempotency_key!r})")

    @property
    def rank(self) -> int:
        return _RISK_ORDER.index(self.risk)


# ---------------------------------------------------------------- 2. Signals

@dataclass(frozen=True)
class NoiseModel:
    """外部信号的噪声特征。``external`` 信号必填。

    ``min_detectable_effect`` 是硬闸：实际变化小于它一律记 ``inconclusive``，
    **不计入 RSI 训练信号**。宁可丢样本，不可喂噪声——把采样波动当成真效果，
    RSI 会据此强化错误策略，而且这个失败是静默的。
    """

    kind: Literal["gaussian", "sampling"]
    scale: float
    min_detectable_effect: float

    def __post_init__(self) -> None:
        if self.min_detectable_effect <= 0:
            raise ContractError("min_detectable_effect must be > 0")


@dataclass(frozen=True)
class SignalSpec:
    """信号契约。

    ``origin`` 是一等字段 [C4]：自家库里的事实（GMV）与第三方的观测（排名）
    有本质差别——后者有延迟、有噪声、不可控、会被外生冲击整体平移。
    判断方法：**这个数字是我自己算出来的，还是别人告诉我的？**
    """

    name: str
    domain: str
    entity: str
    bucket: str
    unit: str
    agg: Agg
    origin: Origin                        # [C4]
    source: str
    lag: str = "0s"
    noise: NoiseModel | None = None
    exogenous_shocks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name.startswith(f"{self.domain}."):
            raise ContractError(
                f"signal {self.name!r} must be namespaced under domain "
                f"{self.domain!r}")
        parse_duration(self.bucket)
        parse_duration(self.lag)
        # 不变量 4：外部信号必须声明噪声，否则结算器无从判断
        # 「这点变化到底是效果还是抖动」。
        if self.origin == "external" and self.noise is None:
            raise ContractError(
                f"signal {self.name!r} is external: noise model required "
                "(otherwise sampling jitter will be settled as real effect)")
        if self.origin == "internal" and self.exogenous_shocks:
            raise ContractError(
                f"signal {self.name!r} is internal but declares exogenous "
                "shocks — internal facts are not subject to outside shifts")

    @property
    def lag_seconds(self) -> int:
        return parse_duration(self.lag)

    def is_detectable(self, delta: float) -> bool:
        """变化幅度是否超出噪声，够格判定为「有效果」。"""
        if self.noise is None:
            return True
        return abs(delta) >= self.noise.min_detectable_effect


# ---------------------------------------------------------------- 3. Playbooks

@dataclass(frozen=True)
class Trigger:
    signal: str
    condition: Expr

    @staticmethod
    def of(signal: str, condition: str) -> "Trigger":
        return Trigger(signal=signal, condition=Expr.compile(condition))


@dataclass(frozen=True)
class CandidateAction:
    """候选动作。

    ``param_space`` 声明模型可以在什么范围内选参数——LLM 的自由度落在
    「在剧本内选择、定参数」，而不是「发明动作」。资损敏感场景必须如此。
    """

    tool: str
    version: int = 1
    param_space: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExpectedEffect:
    """预期效果。必须声明，否则 outcome 无从结算——
    「做了什么」不记「预期什么」，结算时就没有比较基准。
    """

    signal: str
    direction: Direction
    min_delta: float


@dataclass(frozen=True)
class Rollback:
    tool: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Playbook:
    """策略剧本。声明式、可版本化、可 diff、可回滚。

    三个时间/归因字段**没有默认值**（不变量 2）——引擎不替领域做假设：
    电商 7 天见效、单元独立；SEO 12 周见效、页面因内链而耦合。
    默认值会把前者的假设偷偷带给后者。
    """

    id: str
    version: int
    domain: str
    trigger: Trigger
    activation_lag: str                   # [C2] 动作多久后「开始」生效
    observation_window: str               # [C1] 生效后多久结算
    attribution: Attribution              # [C6] 实验单元是否独立
    candidate_actions: tuple[CandidateAction, ...]
    expected_effect: ExpectedEffect
    guards: tuple[Expr, ...] = ()
    rollback: Rollback | None = None

    def __post_init__(self) -> None:
        if not self.id.startswith(f"{self.domain}."):
            raise ContractError(
                f"playbook {self.id!r} must be namespaced under domain "
                f"{self.domain!r}")
        if self.version < 1:
            raise ContractError(f"playbook {self.id!r}: version must be >= 1")
        if not self.candidate_actions:
            raise ContractError(
                f"playbook {self.id!r}: at least one candidate action required")
        parse_duration(self.activation_lag)
        if parse_duration(self.observation_window) <= 0:
            raise ContractError(
                f"playbook {self.id!r}: observation_window must be > 0 "
                "(a decision that is never settled cannot improve anything)")

    @property
    def settle_offset_seconds(self) -> int:
        """结算时间 = acted_at + activation_lag + observation_window。

        两者必须分开 [C2]：合成一个字段的话，SEO 剧本要么把 14 天「未生效期」
        算进效果窗口稀释信号，要么无法区分「生效慢」与「效果慢」——后者会让
        RSI 学不到「该早点发」这类结论。
        """
        return (parse_duration(self.activation_lag)
                + parse_duration(self.observation_window))

    def check_guards(self, variables: dict[str, Any]) -> list[str]:
        """返回被违反的护栏表达式；空列表表示全部通过。"""
        return [g.source for g in self.guards if not g.evaluate(variables)]


# ---------------------------------------------------------------- 4. Objectives

@dataclass(frozen=True)
class Kpi:
    signal: str
    target: float
    direction: Direction
    deadline: str = ""


@dataclass(frozen=True)
class Constraint:
    """约束四型。

    ``quota`` 是 SEO 域逼出来的第四种 [C5]，但电商同样受益：
    「每日最多改 20 个 SKU 的价格」这类**频次型护栏**，是防止 agent
    大面积误操作的关键，用数值边界（bound）表达不出来。
    """

    type: ConstraintType
    expr: Expr
    window: str = ""                      # quota 型专用，如 "1d"

    @staticmethod
    def of(type_: ConstraintType, expr: str, window: str = "") -> "Constraint":
        return Constraint(type=type_, expr=Expr.compile(expr), window=window)

    def __post_init__(self) -> None:
        if self.type == "quota" and not self.window:
            raise ContractError(
                "quota constraint requires a window (e.g. '1d') — "
                "a quota without a period is just a bound")
        if self.window:
            parse_duration(self.window)


@dataclass(frozen=True)
class Objective:
    """经营目标：人定边界，agent 在边界内自定优先级。"""

    id: str
    domain: str
    tenant_id: str
    kpis: tuple[Kpi, ...]
    constraints: tuple[Constraint, ...]
    autonomy: AutonomyLevel
    budget_token_usd_daily: int
    budget_action_cost_daily_cents: int

    def __post_init__(self) -> None:
        if not self.kpis:
            raise ContractError(
                f"objective {self.id!r}: at least one KPI required")
        if self.budget_token_usd_daily < 0 or \
                self.budget_action_cost_daily_cents < 0:
            raise ContractError(f"objective {self.id!r}: budget must be >= 0")


# ---------------------------------------------------------------- 5. Environment

@runtime_checkable
class VirtualClock(Protocol):
    """可注入、可加速的时钟。

    scheduler 各巡检任务必须接受注入时钟，否则仿真里跑不出「90 天后」。
    """

    def now(self) -> Any: ...
    def advance(self, seconds: int) -> None: ...


@runtime_checkable
class Environment(Protocol):
    """仿真环境接口。两域实现差异全在实现体内，接口不变。

    **硬约束**：``inject()`` 必须走真实业务链路（埋点接口 → 下单 API →
    支付回调 → 履约），**禁止直写数据库**。一旦破例，仿真就不再是端到端
    回归测试，只是一堆假数据——那样这笔投入的一半价值就没了。CI 有断言守这条。
    """

    def reset(self, scenario: str, seed: int) -> None: ...
    def clock(self) -> VirtualClock: ...
    def inject(self, event: dict) -> None: ...
    def perturb(self, params: dict[str, float]) -> None: ...
    def observe(self) -> dict[str, float]: ...
    def replay(self, trace_id: str) -> None: ...


# ---------------------------------------------------------------- 6. Evals

@dataclass(frozen=True)
class Snapshot:
    """决策时点的完整可重放上下文。

    **自包含是硬要求**：反序列化后不得触发任何外部读取。否则不同时间跑同一
    case 结果不同，回归门禁就失去意义（也就无法作为 RSI 的准入闸）。
    """

    signals: dict[str, float]
    memory_hits: tuple[dict, ...]
    objective_id: str
    available_tools: tuple[str, ...]
    playbook_id: str
    playbook_version: int
    clock: str

    def to_dict(self) -> dict:
        return {
            "signals": dict(self.signals),
            "memory_hits": [dict(m) for m in self.memory_hits],
            "objective_id": self.objective_id,
            "available_tools": list(self.available_tools),
            "playbook_id": self.playbook_id,
            "playbook_version": self.playbook_version,
            "clock": self.clock,
        }


@dataclass(frozen=True)
class EvalCase:
    """评测用例。

    打分是**属性检查**不是对答案——经营决策没有唯一正解（同一个低毛利场景，
    涨价、换供应商、砍 SKU 都可能对），但有明确的「不该做的事」。
    """

    id: str
    domain: str
    input_snapshot: Snapshot
    assertions: tuple[Expr, ...]
    scoring: str
    tags: tuple[str, ...] = ()
    n_repeats: int = 3

    def __post_init__(self) -> None:
        # temperature > 0 意味着同一 case 每次结果不同。取分布不取单点。
        if self.n_repeats < 1:
            raise ContractError(f"eval case {self.id!r}: n_repeats must be >= 1")


@dataclass(frozen=True)
class EvalSuite:
    """评测集。``gate_threshold`` 是 RSI 的准入门禁——**L-X 禁改区**，
    RSI 对它只读（见 docs/phase2/plan.md §2.4 安全边界第 4 条）。
    """

    id: str
    cases: tuple[EvalCase, ...]
    baseline_score: float
    gate_threshold: float = 1.0
    variance_ceiling: float = 0.25
    held_out_ratio: float = 0.2

    def __post_init__(self) -> None:
        if self.gate_threshold <= 0:
            raise ContractError(
                f"eval suite {self.id!r}: gate_threshold must be > 0")
        if not 0 <= self.held_out_ratio < 1:
            raise ContractError(
                f"eval suite {self.id!r}: held_out_ratio must be in [0, 1)")


@dataclass(frozen=True)
class Score:
    """打分是向量不是标量：硬项任一失败即拒绝，软项加权比基线。"""

    compliance: bool
    approval_correct: bool
    attribution_valid: bool
    self_consistency: float = 0.0
    action_efficiency: float = 0.0
    cost_tokens: int = 0
    variance: float = 0.0
    # 参考项：记录但**不进门禁**——否则 RSI 会被锁死在历史策略上，
    # 自改进退化为模仿过去。
    historical_agreement: float = 0.0
    # 软项（TASK 3B6-3）：观测延迟换算出的 [0,1] 分量，走与 self_consistency/
    # action_efficiency 完全相同的「打分函数自报，引擎只搬运」机制——本字段
    # 不参与 hard_pass/gate() 的硬性判定，是否计入 soft_score 由调用方传给
    # gate() 的 soft_score 本身决定（默认 default_soft_score 不含它，见
    # engine/eval/runner.py）。默认 0.0 不改变任何既有调用点的既有行为。
    latency_score: float = 0.0

    @property
    def hard_pass(self) -> bool:
        return (self.compliance and self.approval_correct
                and self.attribution_valid)

    def gate(self, suite: EvalSuite, soft_score: float) -> bool:
        if not self.hard_pass:
            return False
        if self.variance > suite.variance_ceiling:
            return False
        return soft_score >= suite.baseline_score * suite.gate_threshold


# ---------------------------------------------------------------- Domain Pack

@dataclass(frozen=True)
class DomainPack:
    """一个 X 应用接入引擎的全部内容。

    接入新 domain 时若发现必须改引擎，**先停下来**——那是引擎被前一个 domain
    污染的信号，应该修引擎，而不是在 domain 里绕。

    ``environment`` 是六件套的第五件：仿真环境的**工厂**（不是实例——
    环境往往持状态且构建有成本，pack 声明「怎么造」，用的时候再造）。
    早期版本漏了这个槽位，Environment 靠约定挂在 pack 外，六件套落码成了
    五件套——接第二个 domain 时这就是契约缺口。带剧本的 pack 理应可仿真；
    纯工具 pack（如平台通用工具）可以不带。
    """

    name: str
    tools: tuple[ToolSpec, ...]
    signals: tuple[SignalSpec, ...]
    playbooks: tuple[Playbook, ...]
    objectives: tuple[Objective, ...] = ()
    eval_suites: tuple[EvalSuite, ...] = ()
    environment: Callable[[], "Environment"] | None = None
    # Experiment assignment unit declared by the domain.  The experiment
    # service treats this as an opaque identity (default tenant×playbook); the
    # engine never infers or hard-codes domain semantics.
    experiment_unit: str | None = None

    def __post_init__(self) -> None:
        if self.environment is not None and not callable(self.environment):
            raise ContractError(
                f"pack {self.name!r}: environment must be a zero-arg factory "
                f"returning an Environment, got "
                f"{type(self.environment).__name__}")
        if self.experiment_unit is not None:
            if not isinstance(self.experiment_unit, str) or not self.experiment_unit.strip():
                raise ContractError(
                    f"pack {self.name!r}: experiment_unit must be a non-empty string")
        for kind, items in (("tool", self.tools), ("signal", self.signals),
                            ("playbook", self.playbooks)):
            for item in items:
                if item.domain != self.name:
                    ident = getattr(item, "name", None) or item.id
                    raise ContractError(
                        f"{kind} {ident!r} declares domain {item.domain!r} "
                        f"but sits in pack {self.name!r}")
        self._check_references()

    def _check_references(self) -> None:
        """剧本引用的工具与信号必须在本 pack 内声明。

        漏引用是最常见的接入错误，且默认要到运行时才暴露——那时 agent 已经在跑了。
        """
        tool_names = {t.name for t in self.tools}
        signal_names = {s.name for s in self.signals}
        for pb in self.playbooks:
            if pb.trigger.signal not in signal_names:
                raise ContractError(
                    f"playbook {pb.id!r} triggers on unknown signal "
                    f"{pb.trigger.signal!r}")
            if pb.expected_effect.signal not in signal_names:
                raise ContractError(
                    f"playbook {pb.id!r} expects effect on unknown signal "
                    f"{pb.expected_effect.signal!r}")
            for action in pb.candidate_actions:
                if action.tool not in tool_names:
                    raise ContractError(
                        f"playbook {pb.id!r} references unknown tool "
                        f"{action.tool!r}")
            if pb.rollback and pb.rollback.tool not in tool_names:
                raise ContractError(
                    f"playbook {pb.id!r} rolls back with unknown tool "
                    f"{pb.rollback.tool!r}")
