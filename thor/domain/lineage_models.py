"""通用血缘边表（三期批次 3A6-1，ADR-22）。

背景（``docs/phase3/batch3A-plan.md`` §8 3A6-1 行 + 🪝 钩子「lineage_edges
的 edge_type 枚举含全部 §28 环节」+ ``docs/phase3/plan.md`` §12.2）：三期
要求「双向可查链照建」——``Production Output ↔ Model Version ↔ Training
Run ↔ Dataset Version ↔ Samples ↔ Original Trajectory``，以及输入文档 §28
Full Lineage 全链路：

    User -> Run -> Trajectory -> Outcome -> Evaluation -> Dataset ->
    Training -> Model -> Agent Candidate -> Experiment -> Deployment -> Run ↺

而后续每个批次（3B Eval/Reward、3D Experiment、3E Dataset/Model/Training、
3G Continuous）都会各自产出这条链路上的一段对象，此时链路两端早已分属
不同批次、不同开发者、不同表——没有一张提前存在、跨批次通用的边表，血缘
就是「零起点」（batch3A-plan.md §0 现状表原话），以后每个环节都得各自
发明一套「怎么记这条关系」，字段名、方向语义、幂等策略全部漂移。本文件
补的正是这张通用边表：不预设任何具体业务模型的外键，只记「谁指向谁、
以什么关系」，任何后续批次的对象只要知道自己的 ``(type, id)`` 就能挂边，
不需要认识对方的 ORM 类。

== H8 冻结物的边界：本文件只定 schema + 枚举，不定写入语义 ==============

``EdgeType`` 全枚举是 H8 冻结物的一半（另一半——``record_edge``/
``edges_from``/``edges_to`` 的函数签名——冻结在
``agent.intelligence.lineage``，见该模块 docstring）。枚举**必须覆盖 §28
全部环节**，哪怕本批次暂不消费某个值：后续批次接入时改枚举是「静默做错事
风险」（钩子原话）——先占位，用的时候只需要在自己的写入点调用
``record_edge``，不需要回来改这张表或这个枚举。

== 为什么不建物理外键 ===================================================

血缘链横跨全部四个逻辑库（PLATFORM/CATALOG/ORDER/SUPPORT，见
``app.infra.db_bindings``）与未来的 Doris/Lake（3A2/3A3 之后，事实表/
数据集/模型这些「节点」根本不在 PG 里）。``src_id``/``dst_id`` 因此设计成
裸字符串，不建 ``ForeignKey``——与 ``app.domain.preference_models.
PreferencePair.rejected_decision_id``、``app.domain.annotation_models.
AnnotationTask.target_decision_id`` 同一先例（「跨逻辑库不建物理外键」）,
这里是更彻底的版本：不仅跨库，将来还跨物理存储介质（PG/Doris/Lake）。

== 表归属：随 PLATFORM 库 ================================================

``lineage_edges`` 是治理/可观测性概念（Full Lineage 反向遍历、五连问，
plan.md §14），不属于任何单一业务域，与 ``agent_versions``/
``guard_targets``/``eval_registry_*`` 等既有治理表同一判据，随 PLATFORM
库（``app.infra.db_bindings``）。

**2026-08-17 更正**：本段原先写的是「settler.py 的 Outcome→Decision 边写
在 CATALOG 会话」，并把读者指向 ``agent.intelligence.lineage`` 模块 docstring
的「跨会话写入的当前可行性」一节。两处都不属实，写 ADR-22 时逐行核对发现：

- ``settler.py`` 的 ``record_edge`` 调用在 ``session_for(PLATFORM)`` 块内
  （该文件 477–488 行，异常日志 "trajectory outcome_verdict backfill /
  lineage edge ..." 正在同一块）。同文件 417 行确实有一个
  ``session_for(CATALOG)``，但那是另一段取观测值的逻辑，与血缘边无关——
  原文很可能是把这两处看串了。settler.py 自己的注释（462–467 行）写的
  「``lineage_edges`` 同随 PLATFORM 库」才是对的。
- ``agent.intelligence.lineage`` 的模块 docstring 里没有「跨会话写入的当前
  可行性」这一节，是一条失效引用。

即：写入会话与表归属本来就一致（都是 PLATFORM），**不存在**原文描述的那个
「暂时同库、分库时要收敛」的跨会话限制。保留这段更正而不是直接删掉原文，
是因为原文已经被 ADR 引用过，需要留下可追溯的纠正记录。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class EdgeType:
    """``lineage_edges.edge_type`` 全部合法取值——H8 冻结物之一。

    分三组：

    1. **§28 Full Lineage 相邻环节对**（11 对，覆盖 User 到 Deployment→Run
       回路的全部相邻关系，逐环节都有对应值，供
       ``FULL_LINEAGE_CHAIN``/``FULL_LINEAGE_EDGE_TYPES`` 断言覆盖完整性）。
       本批次实际消费 0 对——上游对象（Run/Trajectory/Evaluation/Dataset/
       Training/Model/Candidate/Experiment/Deployment）大多要到 3B–3G
       才落地,这里只占位,是钩子明确要求的「暂不消费也先定」。
    2. **domain 侧决策概念**（不在 §28 抽象链路里，是本仓库
       ``AgentDecision`` 这个具体落地对象的血缘接口）：
       ``TRAJECTORY_TO_DECISION``（本批次不消费——按任务边界，归档侧
       Trajectory→Decision 边由验收者随 3A5 协调，不在本文件写入范围）、
       ``OUTCOME_TO_DECISION``（本批次消费：写入方①，见
       ``agent.intelligence.outcome.settler``）。
    3. **AgentVersion 谱系**（§12.3 十要素 + 版本链）：
       ``AGENT_VERSION_SUPERSEDES``（本批次消费：写入方②，AgentVersion(n)
       → AgentVersion(n-1)，见 ``app.domain.version_models``）、
       ``AGENT_VERSION_HAS_COMPONENT``（本批次不消费——§12.3 十要素
       Prompt/Workflow/Model Policy/Toolset/Skillset/Memory Policy/RAG
       Policy/Guardrails/Eval Result/Deployment State 各自的持久化落点
       多数要到后续批次才存在；``dst_type`` 届时按具体组件区分，本
       ``edge_type`` 只描述「属于」这一种关系本身，不为十要素各开一个
       edge_type）。
    """

    # ---- §28 Full Lineage 相邻环节对（plan.md §12.2；暂不消费） ----
    USER_TO_RUN = "user_to_run"
    RUN_TO_TRAJECTORY = "run_to_trajectory"
    TRAJECTORY_TO_OUTCOME = "trajectory_to_outcome"
    OUTCOME_TO_EVALUATION = "outcome_to_evaluation"
    EVALUATION_TO_DATASET = "evaluation_to_dataset"
    DATASET_TO_TRAINING = "dataset_to_training"
    TRAINING_TO_MODEL = "training_to_model"
    MODEL_TO_CANDIDATE = "model_to_candidate"
    CANDIDATE_TO_EXPERIMENT = "candidate_to_experiment"
    EXPERIMENT_TO_DEPLOYMENT = "experiment_to_deployment"
    DEPLOYMENT_TO_RUN = "deployment_to_run"

    # ---- domain 侧决策概念（batch3A-plan.md §8 3A6-1 行原话） ----
    TRAJECTORY_TO_DECISION = "trajectory_to_decision"   # 不消费：3A5 协调
    OUTCOME_TO_DECISION = "outcome_to_decision"         # 消费：写入方①

    # ---- AgentVersion 谱系（§12.3） ----
    AGENT_VERSION_SUPERSEDES = "agent_version_supersedes"        # 消费：写入方②
    AGENT_VERSION_HAS_COMPONENT = "agent_version_has_component"  # 不消费

    # ---- Dataset Registry sample provenance (3E1-3) ----
    DATASET_TO_TRAJECTORY = "dataset_to_trajectory"

    # ---- Training full lineage (3E5-2) ---------------------------------
    # These are deliberately explicit rather than overloading the §28
    # direction (DATASET_TO_TRAINING / TRAINING_TO_MODEL): this chain is
    # versioned-object precise and is traversed in both directions by the
    # five-query view.
    MODEL_VERSION_TO_TRAINING_RUN = "model_version_to_training_run"
    TRAINING_RUN_TO_DATASET_VERSION = "training_run_to_dataset_version"
    DATASET_VERSION_TO_SAMPLE = "dataset_version_to_sample"
    SAMPLE_TO_TRAJECTORY = "sample_to_trajectory"

    ALL: tuple[str, ...] = (
        USER_TO_RUN, RUN_TO_TRAJECTORY, TRAJECTORY_TO_OUTCOME,
        OUTCOME_TO_EVALUATION, EVALUATION_TO_DATASET, DATASET_TO_TRAINING,
        TRAINING_TO_MODEL, MODEL_TO_CANDIDATE, CANDIDATE_TO_EXPERIMENT,
        EXPERIMENT_TO_DEPLOYMENT, DEPLOYMENT_TO_RUN,
        TRAJECTORY_TO_DECISION, OUTCOME_TO_DECISION,
        AGENT_VERSION_SUPERSEDES, AGENT_VERSION_HAS_COMPONENT,
        DATASET_TO_TRAJECTORY,
        MODEL_VERSION_TO_TRAINING_RUN, TRAINING_RUN_TO_DATASET_VERSION,
        DATASET_VERSION_TO_SAMPLE, SAMPLE_TO_TRAJECTORY,
    )


# §28 全链路节点序列（含首尾 Run，对应文档里的「↺」回路）——测试用来
# 逐环节核对 ``EdgeType`` 覆盖完整性，不是本表的列值。
FULL_LINEAGE_CHAIN: tuple[str, ...] = (
    "user", "run", "trajectory", "outcome", "evaluation", "dataset",
    "training", "model", "agent_candidate", "experiment", "deployment",
    "run",
)

# 与 FULL_LINEAGE_CHAIN 的相邻对一一对应（长度 = len(chain) - 1）。
FULL_LINEAGE_EDGE_TYPES: tuple[str, ...] = (
    EdgeType.USER_TO_RUN, EdgeType.RUN_TO_TRAJECTORY,
    EdgeType.TRAJECTORY_TO_OUTCOME, EdgeType.OUTCOME_TO_EVALUATION,
    EdgeType.EVALUATION_TO_DATASET, EdgeType.DATASET_TO_TRAINING,
    EdgeType.TRAINING_TO_MODEL, EdgeType.MODEL_TO_CANDIDATE,
    EdgeType.CANDIDATE_TO_EXPERIMENT, EdgeType.EXPERIMENT_TO_DEPLOYMENT,
    EdgeType.DEPLOYMENT_TO_RUN,
)


class LineageEdge(Base):
    """一条血缘边：``(src_type, src_id) --edge_type--> (dst_type, dst_id)``。

    唯一约束防重——「重复写入同一条边」不是错误（同一对象可能被多个
    调用点各自尝试挂一次边，比如重试/补偿路径），是幂等场景,见
    ``agent.intelligence.lineage.record_edge`` 的处理方式。
    """

    __tablename__ = "lineage_edges"
    __table_args__ = (
        UniqueConstraint("src_type", "src_id", "dst_type", "dst_id",
                         "edge_type", name="uq_lineage_edges_dedupe"),
        Index("ix_lineage_edges_tenant_src", "tenant_id", "src_type", "src_id"),
        Index("ix_lineage_edges_tenant_dst", "tenant_id", "dst_type", "dst_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    src_type: Mapped[str] = mapped_column(String(64))
    src_id: Mapped[str] = mapped_column(String(200))
    dst_type: Mapped[str] = mapped_column(String(64))
    dst_id: Mapped[str] = mapped_column(String(200))
    edge_type: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
