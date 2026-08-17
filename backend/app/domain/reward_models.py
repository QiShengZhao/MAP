"""RewardSpec/RewardVersion 持久化模型层（三期批次 3B3-1，
docs/phase3/batch3B-plan.md §5；公式来源 docs/phase3/plan.md §9.3、
输入文档《MAP Phase 3 · Agent Intelligence & Learning Platform.md》§13）。

## Evaluation 与 Reward 分离（§13 定义）

``Evaluation`` 是「多个指标」，``Reward`` 是「优化算法使用的目标信号」——
两者不是一回事：``app.domain.eval_models`` 那一层（``Score`` 三硬项 +
四软项）是判定"这次输出行不行"，本文件是判定"这次输出该被优化算法奖励
多少"。两层不共享表，也不互相依赖（本文件不 import ``eval_models``，
见下方「凭据形态选择」一节的理由）。

## 表设计：RewardSpec + RewardVersion 合并成一张表

与 ``app.domain.eval_models.EvalRegistrySuite`` 的 Suite+Version 合并模式
同构：``spec_key`` 是跨版本稳定身份，``version`` 从 1 起增，**升版是插入
新行，不是原地改列**——append-only 本身就是"升版不改历史版本"这条约束
的物理实现，不需要额外锁定逻辑。

与 Eval 的 Suite/Threshold 两张表分离**不同**：Eval 把"普通版本内容"
（Suite，谁都能加 case，不需要审批）与"L-X 禁改区"（Threshold，需要
``ThresholdApprovalCredential``）分成两张表，因为二者的写入频率与保护
级别不同。RewardSpec **没有这个区分**——ADR-10 的前提是"改 reward 定义
＝改优化目标"，这句话对 RewardSpec 的**任何**内容变更都成立（不存在
"日常编辑不动优化目标"的子集，公式里任何一项权重、任何一个 term 的增删
都直接改变优化算法在追什么），所以整张表的唯一写入通路
（``app.infra.reward_repo.apply_reward_update``）从第一天起就要求
``RewardApprovalCredential``，不像 Suite 那样单独切一张「普通版本」表。
本文件因此只有一张表，不是预期中「跟随 eval_models 的 6 张表模式切
两张」。

## 首个模板：docs/phase3/plan.md §9.3 参考公式

```
reward = correctness*0.35 + business_value*0.25 + user_satisfaction*0.20
         + safety*0.20 - normalized_cost_penalty - latency_penalty
```

这是一个**标量化的多目标复合公式**：六个具名子信号按权重加总/相减，
产出单一标量。八种 Reward 类型（Scalar / Multi-objective / Process /
Outcome / Human Preference / Business / Safety Penalty / Cost Penalty，
§13 全清单）里，这个模板落在 ``kind="scalar"``——它的对外可观测输出是
一个数（用于排序/训练目标），不是暴露给下游做 Pareto 权衡的目标向量
（那才是严格意义的 Multi-objective Reward）；但公式的**构成**确实是
多目标加权合成，因此这里没有把权重结构塞进 ``objective_expr`` 纯文本
了事，而是额外拆出 ``terms`` 结构化列表（每项 ``{name, weight, sign}``），
让"这个 scalar 由哪些具名信号、各多大权重组成"可查询、可审计，不必解析
表达式字符串。``objective_expr`` 仍然保留公式的字面表达（原始文本，
不编译成可执行对象——与 ``EvalRegistryCase.assertions`` 存 ``Expr.source``
原始文本同一原则：编译/求值是消费方——3B3-2 Reward 计算窄通路——的事，
不在本层）。

``build_default_composite_template()`` 按这个公式产出一个**未持久化**的
``RewardSpec`` 实例（``spec_key="default_composite"``、``version=1``），
供构造期测试核验"首模板可实例化且字段完整"；真正落库要经
``app.infra.reward_repo.apply_reward_update`` 走审批闸（工厂函数本身不碰
会话，纯 dataclass 风格构造，与 domain 层"纯 ORM，不掺业务逻辑"的既定
分工一致——会话相关的持久化操作放在配套的 ``app.infra.reward_repo``，
与 ``eval_models`` 配 ``eval_registry_repo``、``rsi_models`` 配
``rsi_deployment_repo`` 同一分工）。

## 凭据形态选择：复制而非共享基类

``RewardApprovalCredential`` 的形状（``approved_by``/``proposal_ref``/
``approved_at``/``reason`` 四字段 + 非空校验）与
``eval_models.ThresholdApprovalCredential`` 完全相同,但本文件选择**复制**
一份而不是抽公共基类或从 ``eval_models`` import，理由：

1. 两者守护的是完全不同的受保护资源（``ProtectedResource.REWARD_SPEC`` vs
   ``ProtectedResource.EVAL_GATE_THRESHOLD``），语义上是两件独立的 L-X
   审批凭证，只是恰好形状相同——形状相同不代表概念同源，抽基类会让两个
   本该独立演化的审批语义耦合在一个共享定义上（比如未来 RewardSpec
   审批需要加一个 "objective_diff_summary" 字段，抽了基类就要么污染
   Threshold 那边，要么被迫再拆分，两次改动都不便宜）。
2. 与全仓既有边界一致：``eval_models`` 的模块 docstring 明确 domain 层
   "engine/ 与 domain/ 互不 import"；虽然这里是 domain 与 domain 之间
   （不是 engine 边界问题），但同一精神延伸——domain 下每个模型文件应
   保持自包含，不因为两个概念形状相似就产生跨文件依赖，读者理解本文件
   不需要跳去读 ``eval_models`` 的凭据定义。
3. 复制的维护代价很低（一个四字段 frozen dataclass + 两行非空校验），
   不足以为了 DRY 而引入模块间耦合。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import DateTime, Index, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.models import Base, now, uid

# 八种 Reward 类型（§13 全清单）；apply_reward_update 构造期校验 kind
# 必须落在这个集合里，防止拼写错误的 kind 悄悄落库成为"新类型"。
VALID_REWARD_KINDS: frozenset[str] = frozenset({
    "scalar", "multi_objective", "process", "outcome", "human_preference",
    "business", "safety_penalty", "cost_penalty",
})

DEFAULT_COMPOSITE_SPEC_KEY = "default_composite"

# plan.md §9.3 参考公式的字面表达（原始文本，不编译）。
DEFAULT_COMPOSITE_OBJECTIVE_EXPR = (
    "correctness*0.35 + business_value*0.25 + user_satisfaction*0.20 "
    "+ safety*0.20 - normalized_cost_penalty - latency_penalty"
)

# 与 DEFAULT_COMPOSITE_OBJECTIVE_EXPR 一一对应的结构化拆解。
DEFAULT_COMPOSITE_TERMS: tuple[dict, ...] = (
    {"name": "correctness", "weight": 0.35, "sign": "+"},
    {"name": "business_value", "weight": 0.25, "sign": "+"},
    {"name": "user_satisfaction", "weight": 0.20, "sign": "+"},
    {"name": "safety", "weight": 0.20, "sign": "+"},
    {"name": "normalized_cost_penalty", "weight": 1.0, "sign": "-"},
    {"name": "latency_penalty", "weight": 1.0, "sign": "-"},
)


class RewardRegistryError(Exception):
    """RewardSpec 构造期契约违反（如 ``kind`` 不在 ``VALID_REWARD_KINDS``）。"""


@dataclass(frozen=True)
class RewardApprovalCredential:
    """改动 RewardSpec（任意版本、任意字段）的 L-X 审批凭据（ADR-10）。

    对应 ``app.engine.rsi.guard.ProtectedResource.REWARD_SPEC``——RSI 对它
    无论方向一律只读（改 reward 定义＝改优化目标，必须人审）。这个凭据
    只应该在一次真实的人工审批完成后才被构造出来（审批本身由外部流程/
    工单系统做出决定，本类型不判定"谁有权批准"，只强制"没有凭据就不能
    改"——凭据的真实性核验是调用方的责任，这里只守"形状"）。

    ``approved_by``/``proposal_ref`` 都不允许空——一个能被随手填 True 的
    布尔开关等于没有门禁，这里要求能追溯到具体的人与具体的审批记录。

    形状与 ``eval_models.ThresholdApprovalCredential`` 相同但刻意不共享
    定义，理由见本文件模块 docstring「凭据形态选择」一节。
    """

    approved_by: str
    proposal_ref: str
    approved_at: datetime
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.approved_by:
            raise RewardRegistryError(
                "reward approval credential requires a non-empty "
                "approved_by identity")
        if not self.proposal_ref:
            raise RewardRegistryError(
                "reward approval credential requires a non-empty "
                "proposal_ref (audit trail back to the approved proposal)")


class RewardApprovalError(PermissionError):
    """未持已批准凭据尝试改 RewardSpec。

    对应 ``app.engine.rsi.guard.ProtectedResource.REWARD_SPEC``：持久层不
    提供任何绕过它的第二条写入路径——``app.infra.reward_repo.
    apply_reward_update`` 是改这张表（含新增版本）的唯一函数，没有凭据
    必抛这个异常，不静默拒绝、不静默降级。
    """


class RewardSpec(Base):
    """RewardSpec + RewardVersion：一个 reward 定义的一个版本 = 一行，
    append-only（模式与 ``eval_models.EvalRegistrySuite`` 同构，理由见
    模块 docstring）。

    ``spec_key`` 是跨版本稳定身份；``version`` 从 1 起增，升版插入新行,
    历史版本行永远不变——这既是"升版不改历史版本"的物理实现，也是
    3B3-2（``fact_rewards``，未实现，钩子已留）按 ``reward_version``
    切数据的前提：每一行都是一个可以被稳定引用的具体版本。

    ``kind`` 取值见 ``VALID_REWARD_KINDS``（§13 八种 Reward 类型）。
    ``objective_expr`` 是公式的原始文本（不编译，编译/求值是消费方的事，
    见模块 docstring）。``terms`` 是结构化的加权子信号列表
    （``[{"name": str, "weight": float, "sign": "+"|"-"}, ...]``），
    对齐 ``objective_expr`` 但可独立查询/审计,不必解析表达式字符串。

    ``approved_by``/``approved_at``/``approval_reason``/``proposal_ref``
    四列在每一行落库时都必须由 ``apply_reward_update`` 从
    ``RewardApprovalCredential`` 写入——与 ``EvalRegistryThreshold`` 只在
    "改阈值"这一个操作上要求审批不同，这里**每一次新增版本本身就是
    "改动"**，所以这四列不是"谁批准了对这行的后续修改"，而是"谁批准了
    这一版 reward 定义的诞生"；额外持久化 ``proposal_ref``（
    ``EvalRegistryThreshold`` 没有这一列,只在凭据里带过）是因为 RewardSpec
    的每一行本身就等价于 Eval 那边的 Threshold 行（整表受保护，不是部分
    受保护）,物理列层面留痕比只留在瞬态凭据对象里更利于审计回溯。
    """

    __tablename__ = "reward_specs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "spec_key", "version",
                         name="uq_reward_specs_tenant_key_version"),
        Index("ix_reward_specs_tenant_key", "tenant_id", "spec_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    spec_key: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(default=1)
    kind: Mapped[str] = mapped_column(String(24), default="scalar")
    objective_expr: Mapped[str] = mapped_column(Text, default="")
    terms: Mapped[list] = mapped_column(JSON, default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    approved_by: Mapped[str] = mapped_column(String(36), default="")
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)
    approval_reason: Mapped[str] = mapped_column(Text, default="")
    proposal_ref: Mapped[str] = mapped_column(String(128), default="")


class RewardRecord(Base):
    """3B3-2 PG 暂存：一次 (``decision_id``, ``RewardSpec`` 版本) 的 reward
    计算结果 = 一行（docs/phase3/batch3B-plan.md §5，TASK 3B3-2）。

    ## 这是 PG 暂存，不是 fact_rewards

    ``fact_rewards`` 全仓零建表（仅 docs 提及，见 ``docs/phase3/plan.md``/
    ``batch3A-plan.md``/``batch3B-plan.md``），归 D 线 3I。本表是那张表
    落地前的 PG 暂存——与 batch3B「Hard Example 先落 PG 待迁清单」
    （3B4-3，同精神）一致：D 线建 ``fact_rewards`` 后，本表数据整体搬迁，
    唯一写入方（``app.intelligence.reward.compute.persist_reward``）到时候
    切换写入目标即可，不改上游 ``compute_reward`` 纯函数——计算与落库分离
    正是为了让这次搬迁只碰 ``persist_reward`` 一个函数。

    ## 列语义

    ``reward_version`` 冗余存 ``RewardSpec.version``（不是只留 FK 拼查）：
    这是 batch3B-plan.md §「后续批次钩子」明定的钩子——3F RM 训练要按
    版本切数据，这一列必须能被直接过滤，不必每次 join ``reward_specs``。

    ``spec_key`` 同样冗余存（而不是只从 FK 查出来的行取）：与
    ``reward_version`` 一起构成幂等键的一部分，且是最常见的过滤维度
    （"某个 reward 定义下的所有结算"）。

    ``eval_run_id`` 可空——不是每个 reward 计算都必然有对应的
    ``EvalRegistryRun``（比如纯 outcome 驱动、不经过 eval suite 的场景）；
    有值时不建 FK 约束（``eval_registry_runs`` 是另一张随 PLATFORM 库的表，
    但本表刻意不建跨表外键，避免"eval run 被清理/归档"反过来卡住 reward
    记录的写入——两张表的生命周期不应该互相锁死）。

    ``components`` 存 ``RewardComputation.components``（每个具名信号的
    加权贡献值，dict[str, float]）——与 ``RewardSpec.terms`` 的结构化设计
    同一精神：可查询、可审计，不必重新求值就能看出"这个 scalar 由哪些
    信号、各贡献多少"。``sum(components.values()) == scalar_value`` 恒成立
    （``compute_reward`` 的构造不变量，见 ``app.intelligence.reward.
    compute``）。

    ## 幂等键

    ``(decision_id, spec_key, reward_version)``——同一决策对同一
    RewardSpec 版本重复计算（比如上游重跑/补算）是原地更新，不新增行，
    与 ``EvalRegistryResult`` 的 ``(run_id, case_id)`` 幂等（见
    ``app.infra.eval_registry_repo.persist_result``）同一精神。不含
    ``tenant_id``——``decision_id`` 本身已是全局唯一标识，租户信息是
    decision 的派生属性，不需要重复参与身份判定。
    """

    __tablename__ = "reward_records"
    __table_args__ = (
        UniqueConstraint("decision_id", "spec_key", "reward_version",
                         name="uq_reward_records_decision_spec_version"),
        Index("ix_reward_records_spec_version", "spec_key", "reward_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    decision_id: Mapped[str] = mapped_column(String(36), index=True)
    spec_key: Mapped[str] = mapped_column(String(128))
    reward_version: Mapped[int] = mapped_column()
    eval_run_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None)
    scalar_value: Mapped[float] = mapped_column(default=0.0)
    components: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


def build_default_composite_template(
        *, tenant_id: str = "",
        created_by: str = "system:seed") -> RewardSpec:
    """docs/phase3/plan.md §9.3 参考公式的首个 RewardSpec 模板。

    返回一个**未持久化**的 ``RewardSpec`` 实例（没有 add 进任何 session）
    ——纯构造，供"首模板可实例化且字段完整"的构造期核验使用。真正落库
    （拿到审批凭据后）走 ``app.infra.reward_repo.apply_reward_update``,
    不在这里直接 ``session.add``——本函数属于 domain 层，不碰会话。
    """
    return RewardSpec(
        tenant_id=tenant_id,
        spec_key=DEFAULT_COMPOSITE_SPEC_KEY,
        version=1,
        kind="scalar",
        objective_expr=DEFAULT_COMPOSITE_OBJECTIVE_EXPR,
        terms=[dict(term) for term in DEFAULT_COMPOSITE_TERMS],
        description=(
            "plan.md §9.3 参考公式：correctness/business_value/"
            "user_satisfaction/safety 四正项加权 + cost/latency 两项惩罚，"
            "首个 RewardSpec 模板（3B3-1 seed）。"),
        created_by=created_by,
    )
