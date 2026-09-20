"""EvalRegistry 持久化模型层（三期批次 3B0-1，docs/phase3/batch3B-plan.md §2）。

引擎层 ``agent.engine.eval.*``（change_gate / scoring / held_out / runner）与
``agent.engine.contracts``（``EvalSuite`` / ``EvalCase`` / ``Score`` / ``Score.
gate()``）是判定本体，二期已完整（docs/phase2/engine/eval-harness.md）。
本文件只解决「判定结果与判定输入存在哪」——引擎不写库，这里补的是那张
落库通道，风格与既定先例 ``app.domain.rsi_models`` 一致：纯 ORM 定义，
不掺业务逻辑；需要会话的持久化操作（幂等落库 / 构造期校验 / gate 阈值
的审批闸）放在配套的 ``app.infra.eval_registry_repo``，与 ``rsi_models.
RsiDeploymentRecord`` 配 ``infra.rsi_deployment_repo`` 同一分工。

## 实体 → 物理表映射（11 实体 → 6 张表）

规划要点（batch3B-plan.md §2）给的合并提示是「版本实体并入主表带 version
维度、Gate 配置并入 Threshold」，预期约 5 张表；这里落地成 6 张，比预期
多 1 张，原因写在下面每张表的说明里——核心是 **Threshold 没有并入
Suite**：gate 阈值是 L-X 禁改区（``agent.engine.rsi.guard.ProtectedResource.
EVAL_GATE_THRESHOLD``），如果和 Suite 的普通版本内容（case 列表、
描述）混在同一行里，任何一次「加个 case」式的日常编辑都会共享同一条
写入通路，"改阈值必须走审批" 这条约束就没有独立的物理边界可守——必须
单开一张表，让**唯一**改动它的入口是 ``eval_registry_repo.
apply_threshold_update``（要求已批准的 ``ThresholdApprovalCredential``）。

| # | 实体 | 表 | 合并说明 |
|---|---|---|---|
| 1 | EvalSuite | ``eval_registry_suites`` | 与 EvalVersion 合并：version 维度做成列，每次升版是新增一行（append-only），不是原地改列 |
| 2 | EvalVersion | ``eval_registry_suites`` | 同上 |
| 3 | EvalDataset | ``eval_registry_cases`` | 与 EvalCase 合并：Dataset 在这里是一个分组标签（``dataset_key``/``source``），不是独立生命周期的实体——三期尚无迹象表明 Dataset 需要脱离 case 单独增删改（真正的 Dataset Registry 是 3E 的事，见 batch3B-plan.md §6 3B4-3 "Dataset Registry 3E 前先落 PG 待迁清单"） |
| 4 | EvalCase | ``eval_registry_cases`` | 同上；versioned（``case_key`` + ``version``），suite 通过 ``case_refs`` 按 (case_key, version) 精确引用某一版本 |
| 5 | Evaluator | ``eval_registry_evaluators`` | 与 EvaluatorVersion 合并，version 维度同 Suite |
| 6 | EvaluatorVersion | ``eval_registry_evaluators`` | 同上 |
| 7 | EvalRun | ``eval_registry_runs`` | 独立表；``suite_id`` 指向 Suite 的具体版本行（不是 suite_key），历史 run 因此天然不受后续升版影响 |
| 8 | EvalResult | ``eval_registry_results`` | 与 Evidence 合并：Evidence 在 B 层评测场景里是"这条结果为什么这么判"的辅助材料（各次 repeat 的决策记录 / judge 说理），与结果是 1:1 关系，没有独立查询/生命周期需求，折成一个 JSON 列（``evidence``）比开一张只有一条外键的表更省一次 JOIN |
| 9 | Evidence | ``eval_registry_results`` | 同上 |
| 10 | Threshold | ``eval_registry_thresholds`` | 见上方总述——刻意不并入 Suite |
| 11 | Gate 配置 | ``eval_registry_thresholds`` | 与 Threshold 合并（``gate_status``/``frozen_*`` 列），这正是规划提示里"Gate 配置并入 Threshold"那一条 |

## 与引擎层的关系（ADR-09 前提，不可越界）

``Score.gate()``（``agent.engine.contracts.Score.gate``）是唯一门禁判定
函数。本文件的表只存判定所需的配置（``eval_registry_thresholds`` 的
``baseline_score``/``gate_threshold``/``variance_ceiling``）与判定产出的
结果快照（``eval_registry_results`` 的 ``passed``/``compliance`` 等列），
不重新实现任何判定逻辑，也不提供第二条判定路径。3B0-3（Eval API，
不在本任务范围）把 Registry 行组装回 ``contracts.EvalSuite``/``Score``
时,仍然要调 ``Score.gate()`` 得出 ``passed``,这里只负责存那个已经算好
的布尔值。

## 钩子

``EvalRegistryRun.candidate_id`` 可空——3C optimizer 需要按 candidate
关联 eval 结果做 lineage 排序,这里先留列,现在不产生任何行为耦合
（没有 3C 代码依赖它,单纯是一列可空外键标识）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (DateTime, ForeignKey, Index, JSON, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class EvalRegistryError(Exception):
    """EvalRegistry 构造期契约违反。

    典型场景："suite 版本引用了不存在的 case 版本"——必须在构造 suite
    版本这一步就响（``app.infra.eval_registry_repo.create_suite_version``
    的职责），不能留到运行期 ``run_suite`` 遍历 case 时悄悄跳过。悄悄跳过
    会把"eval 集缩水了"伪装成"eval 集本来就这么小"，是 eval-harness.md
    §6 明确要防的静默失效模式的一个变体——判据本身不出错，但判据在错误
    的（缩水的）输入上运行。
    """


@dataclass(frozen=True)
class ThresholdApprovalCredential:
    """gate 阈值变更的 L-X 审批凭据。

    ``eval_registry_thresholds.gate_threshold`` 对应
    ``agent.engine.rsi.guard.ProtectedResource.EVAL_GATE_THRESHOLD``——RSI
    对它无论方向一律只读（``guard.assert_rsi_may_apply`` 见到这个资源
    标记直接拒绝，不区分 tighten/loosen）。人工改动因此必须走一条与 RSI
    提案完全分开的通路：这个凭据只应该在一次真实的人工审批完成后才被
    构造出来（审批本身由外部流程/工单系统做出决定，本类型不判定"谁有
    权批准"，只强制"没有凭据就不能改"——凭据的真实性核验是调用方
    的责任，这里只守"形状"：必须有非空的审批人与可追溯的提案引用）。

    ``approved_by``/``proposal_ref`` 都不允许空——一个能被随手填 True 的
    布尔开关等于没有门禁，这里要求能追溯到具体的人与具体的审批记录。
    """

    approved_by: str
    proposal_ref: str
    approved_at: datetime
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.approved_by:
            raise EvalRegistryError(
                "threshold approval credential requires a non-empty "
                "approved_by identity")
        if not self.proposal_ref:
            raise EvalRegistryError(
                "threshold approval credential requires a non-empty "
                "proposal_ref (audit trail back to the approved proposal)")


class ThresholdApprovalError(PermissionError):
    """未持已批准凭据尝试改 gate 阈值。

    对应 ``agent.engine.rsi.guard.ProtectedResource.EVAL_GATE_THRESHOLD``：
    持久层不提供任何绕过它的第二条写入路径——
    ``app.infra.eval_registry_repo.apply_threshold_update`` 是改这张表
    数值列的唯一函数，没有凭据必抛这个异常，不静默拒绝、不静默降级。
    """


class EvalRegistrySuite(Base):
    """EvalSuite + EvalVersion：一个 suite 的一个版本 = 一行，append-only。

    ``suite_key`` 是跨版本稳定的身份，``version`` 从 1 起增；升版是插入
    新行而不是原地改列，历史 ``EvalRegistryRun.suite_id`` 指向的具体版本
    行永远不变——这就是 "EvalVersion 升版不改历史 run" 这条约束的物理
    实现方式，不需要额外的"锁定"逻辑，append-only 本身就是这个保证。

    ``case_refs`` 是 ``[{"case_key": str, "version": int}, ...]``，按
    (case_key, version) 精确锁定这个 suite 版本用的是哪些 case 的哪个
    版本；构造这一行之前，调用方（``eval_registry_repo.
    create_suite_version``）必须先确认每一个引用都存在，不存在直接
    ``EvalRegistryError``（构造期报错，不是运行期静默跳过）。
    """

    __tablename__ = "eval_registry_suites"
    __table_args__ = (
        UniqueConstraint("tenant_id", "suite_key", "version",
                         name="uq_eval_registry_suites_tenant_key_version"),
        Index("ix_eval_registry_suites_tenant_key", "tenant_id", "suite_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    suite_key: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(default=1)
    domain: Mapped[str] = mapped_column(String(32), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    case_refs: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_by: Mapped[str] = mapped_column(String(36), default="")


class EvalRegistryCase(Base):
    """EvalCase + EvalDataset：一个 case 的一个版本 = 一行，append-only。

    ``dataset_key``/``source`` 是折进来的 Dataset 属性——eval-harness.md
    §5 的四个来源（种子集/生产捕获/仿真挖掘/RSI 提议）落在 ``source``。

    ``input_snapshot``/``assertions``/``scoring_fn`` 对应
    ``agent.engine.contracts.EvalCase`` 的同名字段（``assertions`` 存的是
    ``Expr.source`` 原始表达式文本，不是编译后的对象——编译/求值是引擎层
    ``contracts.Expr`` 的事，这里只存文本，回放重建时再编译）。
    """

    __tablename__ = "eval_registry_cases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "case_key", "version",
                         name="uq_eval_registry_cases_tenant_key_version"),
        Index("ix_eval_registry_cases_tenant_dataset", "tenant_id",
             "dataset_key"),
        Index("ix_eval_registry_cases_tenant_domain", "tenant_id", "domain"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    case_key: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(default=1)
    dataset_key: Mapped[str] = mapped_column(String(128), default="")
    source: Mapped[str] = mapped_column(String(16), default="seed")
    domain: Mapped[str] = mapped_column(String(32), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    input_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    assertions: Mapped[list] = mapped_column(JSON, default=list)
    scoring_fn: Mapped[str] = mapped_column(String(128), default="")
    n_repeats: Mapped[int] = mapped_column(default=3)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EvalRegistryEvaluator(Base):
    """Evaluator + EvaluatorVersion：一个评测器的一个版本 = 一行。

    ``kind`` 区分评测器类型（A 层断言 / B 层打分函数 / 3B1 的 LLM Judge /
    Pairwise Judge / 人工标注）——本任务只落表，不实现任何一种评测器本身
    （那是 3B1/3B5 的事）；``config`` 是留给具体评测器的不透明配置
    （比如未来 judge 的 rubric 版本、模型标识），本层不解释其内容。
    """

    __tablename__ = "eval_registry_evaluators"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "evaluator_key", "version",
            name="uq_eval_registry_evaluators_tenant_key_version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    evaluator_key: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(default=1)
    kind: Mapped[str] = mapped_column(String(24), default="layer_b_scoring")
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EvalRegistryRun(Base):
    """EvalRun：一次 suite 执行。

    ``suite_id`` 指向 ``EvalRegistrySuite`` 的具体版本行（不是
    ``suite_key``）——历史 run 因此不受后续升版影响，见
    ``EvalRegistrySuite`` 文档字符串。

    ``run_key`` 是调用方提供的幂等键；``eval_registry_repo.persist_run``
    对同一 ``(tenant_id, run_key)`` 重复调用只更新既有行，不新增——同一次
    run 的结果被重试/补跑上报时,Registry 里不应该长出第二条 run。

    ``candidate_id`` 可空——3C optimizer lineage 钩子，见模块 docstring
    「钩子」一节。
    """

    __tablename__ = "eval_registry_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "run_key",
                         name="uq_eval_registry_runs_tenant_run_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    suite_id: Mapped[str] = mapped_column(
        ForeignKey("eval_registry_suites.id"), index=True)
    run_key: Mapped[str] = mapped_column(String(128))
    trigger: Mapped[str] = mapped_column(String(16), default="")
    change_type: Mapped[str | None] = mapped_column(
        String(16), nullable=True, default=None)
    candidate_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True, default=None)
    include_held_out: Mapped[bool] = mapped_column(default=True)
    gate_passed: Mapped[bool | None] = mapped_column(nullable=True, default=None)
    pass_rate: Mapped[float | None] = mapped_column(nullable=True, default=None)
    visible_pass_rate: Mapped[float | None] = mapped_column(
        nullable=True, default=None)
    held_out_pass_rate: Mapped[float | None] = mapped_column(
        nullable=True, default=None)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EvalRegistryResult(Base):
    """EvalResult + Evidence：一次 run 里一个 case 的结果 = 一行。

    列名对齐 ``agent.engine.contracts.Score`` 的字段（硬项三个 + 软项四个
    + 参考项一个），加 ``passed``/``held_out``/``soft_score`` 三个 runner
    层派生量（对齐 ``agent.engine.eval.runner.CaseResult``）。``evidence``
    折进了 Evidence 实体：与结果 1:1，无独立生命周期，存成一个不透明
    JSON 列（典型形状是每次 repeat 的决策记录摘要 / judge 说理），本层
    不解释其内容，也不依赖 ``agent.engine.harness.evidence.EvidenceRecord``
    ——domain 层不导入 engine 层类型（与全仓既有边界一致：engine/ 与
    domain/ 互不 import，见 agent.engine.contracts 与本文件均无对方 import）。

    ``(run_id, case_id)`` 唯一——``eval_registry_repo.persist_result`` 对
    同一对重复调用是原地更新，不新增行，这是"run 结果落库幂等"的物理
    实现方式。
    """

    __tablename__ = "eval_registry_results"
    __table_args__ = (
        UniqueConstraint("run_id", "case_id",
                         name="uq_eval_registry_results_run_case"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("eval_registry_runs.id"), index=True)
    case_id: Mapped[str] = mapped_column(
        ForeignKey("eval_registry_cases.id"), index=True)
    evaluator_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_registry_evaluators.id"), nullable=True, default=None)
    held_out: Mapped[bool] = mapped_column(default=False)
    passed: Mapped[bool] = mapped_column(default=False)
    soft_score: Mapped[float] = mapped_column(default=0.0)
    compliance: Mapped[bool] = mapped_column(default=True)
    approval_correct: Mapped[bool] = mapped_column(default=True)
    attribution_valid: Mapped[bool] = mapped_column(default=True)
    self_consistency: Mapped[float] = mapped_column(default=0.0)
    action_efficiency: Mapped[float] = mapped_column(default=0.0)
    cost_tokens: Mapped[int] = mapped_column(default=0)
    variance: Mapped[float] = mapped_column(default=0.0)
    historical_agreement: Mapped[float] = mapped_column(default=0.0)
    violated_assertions: Mapped[list] = mapped_column(JSON, default=list)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EvalRegistryThreshold(Base):
    """Threshold + Gate 配置：一个 suite 当前生效的门禁配置 = 一行。

    数值列对齐 ``agent.engine.contracts.EvalSuite`` 的门禁字段
    （``baseline_score``/``gate_threshold``/``variance_ceiling``/
    ``held_out_ratio``/``held_out_salt``）；``Score.gate()`` 仍是唯一判定
    函数（ADR-09），这张表只存判定要用的配置，3B0-3 把这行与
    ``EvalRegistrySuite`` 的 case 列表一起组装回 ``contracts.EvalSuite``
    喂给 ``Score.gate()``,本层不重新实现判定逻辑。

    ``gate_threshold`` 对应 ``agent.engine.rsi.guard.ProtectedResource.
    EVAL_GATE_THRESHOLD``——**唯一**允许改这一行数值列的入口是
    ``app.infra.eval_registry_repo.apply_threshold_update``，该函数要求
    ``ThresholdApprovalCredential``，无凭据直接拒绝。本文件不提供任何
    其它写入这张表数值列的路径。

    ``gate_status``/``frozen_*`` 是 Gate 配置部分：3B2-1（背离监控，尚未
    实现）背离超阈时把这个 suite 的 gate 资格冻结，状态落在这里——冻结
    是"收紧"（不需要审批,``eval_registry_repo.freeze_gate`` 直接执行）；
    解冻是"放松"，必须走同一条 ``apply_threshold_update`` 审批通路。

    ``suite_key`` 不是数据库级外键（不指向 ``eval_registry_suites`` 的
    任何一行主键——那张表按版本分行，同一 ``suite_key`` 有多行，而门禁
    配置是"当前生效的一份"，与具体版本行是逻辑关联而非物理外键）；
    每个 ``(tenant_id, suite_key)`` 至多一行。
    """

    __tablename__ = "eval_registry_thresholds"
    __table_args__ = (
        UniqueConstraint("tenant_id", "suite_key",
                         name="uq_eval_registry_thresholds_tenant_suite"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    suite_key: Mapped[str] = mapped_column(String(128))
    baseline_score: Mapped[float] = mapped_column(default=0.0)
    gate_threshold: Mapped[float] = mapped_column(default=1.0)
    variance_ceiling: Mapped[float] = mapped_column(default=0.25)
    held_out_ratio: Mapped[float] = mapped_column(default=0.2)
    held_out_salt: Mapped[str] = mapped_column(String(64), default="")
    gate_status: Mapped[str] = mapped_column(String(16), default="active")
    frozen_reason: Mapped[str] = mapped_column(Text, default="")
    frozen_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)
    approved_by: Mapped[str] = mapped_column(String(36), default="")
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)
    approval_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EvalRegistryDivergenceReport(Base):
    """Eval-prod 背离监控周报（三期批次 3B2-1，batch3B-plan.md §4）——本任务
    新增的第 7 张物理表，不在 3B0-1 原始「11 实体 → 6 张表」映射之列。

    背离监控（``agent.intelligence.eval_registry.divergence``）比较的是「suite
    近窗口的 eval 分数」与「同期 prod 结算 verdict（``DecisionOutcome``，
    CATALOG 库）」——这条判定的两个输入分别来自两个不同的逻辑库
    （eval_registry_* 随 PLATFORM，agent_decisions/decision_outcomes 随
    CATALOG），判定结果本身却只有一个自然的家：它是 Eval 治理产物，与
    ``eval_registry_thresholds`` 的 gate 冻结状态是同一类"引擎/平台级治理
    概念"（db_bindings.py 对 eval_registry_* 六张表的既有归属理由同样适用
    于这张表），所以随 PLATFORM，不随 CATALOG——不能因为判定用到了 CATALOG
    的数据就把结论也搬过去，那样会让"这个 suite 现在背离没有"这个问题的
    权威答案分裂在两个库里。

    ``report_key`` 是幂等键：``{suite_id}:{ISO 年-周}``（如
    ``"<uuid>:2026-W34"``）——用 ISO 日历周而不是原始时间戳分桶，是因为
    这本来就是一份「周报」,同一自然周内不管定时任务被 tick 了几次
    （见 ``divergence_job.py`` 的每日巡检节奏)、还是被人工重跑,都应该
    落成同一行的原地更新,而不是每 tick 一行——``eval_registry_repo.
    persist_divergence_report`` 对同一 ``(tenant_id, suite_key,
    report_key)`` 的重复调用是原地更新,不新增行,与 ``persist_run`` 同一
    幂等语义。

    ``status`` 是背离监控的四态之一（``diverged``/``aligned``/
    ``insufficient_samples``/``not_applicable``,判定规则见
    ``divergence.py`` 模块 docstring),字符串而非布尔——不确定性
    （样本不足/suite 无 prod 对应）与确定性结论（背离/一致）必须可区分,
    不能被压扁成"过 / 不过"两态。

    ``alerted``/``gate_frozen`` 记录的是"这份报告生成时实际发生了什么副
    作用"（是否真的发过一次告警、是否真的调用过一次
    ``eval_registry_repo.freeze_gate``),供审计复核——不是判定输入,只是
    执行记录。``detail`` 是人类可读的一句话摘要,与 ``regression.
    MetricVerdict.detail``/``RegressionVerdict`` 同一"判据要能被非统计
    背景的人看懂"的取舍。
    """

    __tablename__ = "eval_registry_divergence_reports"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "suite_key", "report_key",
            name="uq_eval_registry_divergence_tenant_suite_report"),
        Index("ix_eval_registry_divergence_tenant_suite",
             "tenant_id", "suite_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    suite_key: Mapped[str] = mapped_column(String(128))
    domain: Mapped[str] = mapped_column(String(32), default="")
    report_key: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(24), default="")
    window_days: Mapped[int] = mapped_column(default=0)
    window_start: Mapped[datetime] = mapped_column(DateTime)
    window_end: Mapped[datetime] = mapped_column(DateTime)
    eval_run_count: Mapped[int] = mapped_column(default=0)
    eval_pass_rate: Mapped[float | None] = mapped_column(
        nullable=True, default=None)
    prod_settled_count: Mapped[int] = mapped_column(default=0)
    prod_hit_count: Mapped[int] = mapped_column(default=0)
    prod_miss_count: Mapped[int] = mapped_column(default=0)
    prod_hit_rate: Mapped[float | None] = mapped_column(
        nullable=True, default=None)
    gap: Mapped[float | None] = mapped_column(nullable=True, default=None)
    divergence_threshold: Mapped[float] = mapped_column(default=0.0)
    min_settled_samples: Mapped[int] = mapped_column(default=0)
    correlation: Mapped[float | None] = mapped_column(
        nullable=True, default=None)
    correlation_n_buckets: Mapped[int] = mapped_column(default=0)
    alerted: Mapped[bool] = mapped_column(default=False)
    gate_frozen: Mapped[bool] = mapped_column(default=False)
    detail: Mapped[str] = mapped_column(Text, default="")
    generated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
