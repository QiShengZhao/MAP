"""Hard Example 自动入 Regression Dataset（TASK 3B4-3，
``docs/phase3/batch3B-plan.md`` §6：「Hard Example 自动入 Regression
Dataset（Dataset Registry 3E 前先落 PG 待迁清单）」）。

------------------------------------------------------------------ 建表与否：不建新表的论证
任务简报预分配了迁移号 0140（``docs/phase3/parallel-plan.md`` §4，
down=0119，用途登记为「hard_examples（PG 暂存待迁清单）」），但同一份
简报同时要求「先给不建表方案的缺陷论证」——本节即该论证，结论是**不
建新表**，理由：

1. **3B0-1 的 ``eval_registry_cases`` 已经是"待迁清单"本身。** 该表的
   设计初衷就是给 3E Dataset Registry 落地前的所有 case 来源（
   ``eval-harness.md`` §5 四来源）一个统一落点——``dataset_key`` 是
   「这批样本的分组标签」（见 ``eval_models.py`` 里 ``EvalRegistryCase``
   docstring），正是为了让"同一张表、不同数据集"这件事有一条现成的
   区分轴。3B0-2 的生产捕获（``capture.py``，``dataset_key=
   "rejection_capture"``）已经验证过这个模式：不同来源、不同准入语义
   的样本共享一张表，靠 ``dataset_key`` 分组，读取方（``service.
   list_cases(dataset_key=...)``）已经存在且不需要改动。Hard Example
   只是这条已验证模式的第二个使用者（``dataset_key="hard_examples"``），
   不是需要新基础设施的新问题。
2. **字段完全覆盖，没有 hard_examples 特有的列需求。** 一个 Hard
   Example 需要落的信息——代表样本、簇统计、版本四元组——全部是不透明
   数据，天然适合塞进已有的 ``input_snapshot`` JSON 列（与 3B0-2 把
   ``legacy_decision_id``/``legacy_rejected_reason`` 折进
   ``input_snapshot`` 而不是新增专属列，同一原则：「不是 Dataset/Case
   生命周期本身要求的字段，一律折进不透明快照，不为单一来源新增列」，
   见 ``capture.py`` 模块头）。没有出现任何一个字段是 ``EvalRegistryCase``
   现有列（``case_key``/``version``/``dataset_key``/``source``/``domain``/
   ``tags``/``input_snapshot``/``assertions``/``scoring_fn``/``n_repeats``/
   ``status``）表达不了、必须新增列才能表达的信息。
3. **新表的真实代价，且没有对应收益。** 建一张 ``hard_examples`` 独立表
   意味着：(a) suite 引用 case 的既有机制（``EvalRegistrySuite.
   case_refs`` → ``(case_key, version)`` → ``eval_registry_cases`` 单表
   查询，见 ``service.load_cases_for_suite``）要么要复制一份给新表，
   要么要在 suite 层引入"这个 case_ref 到底查哪张表"的分支——两条路都
   是在还没有任何 hard_examples 特有查询模式的前提下，凭空多出一条
   平行通路，是 3B0-1 「11 实体表」持久化模型本来要避免的那种碎片化；
   (b) 3E Dataset Registry 迁移时要多迁一张表、多写一条迁移脚本，
   ``eval_registry_cases`` 反而不用迁（`dataset_key` 分组这条设计本来
   就是奔着"以后migrate成本最低"去的）。用一个新表换来的唯一"好处"是
   物理隔离，但既没有隔离的业务需求（同一张 suite 完全可能同时引用
   种子集/生产捕获/Hard Example 三种来源的 case），也没有查询性能
   压力（``ix_eval_registry_cases_tenant_dataset`` 索引已经覆盖
   按 dataset_key 过滤这条访问路径）。

**因此本任务不落地 0140 迁移**，直接复用 ``eval_registry_cases``；
0140 保持「预分配未占用」状态（本任务未创建任何 ``alembic/versions/``
文件，不改动 ``docs/phase3/parallel-plan.md``——该文件在本任务的「不动
的」范围内，登记状态更新留给有权限改动 ``docs/phase3/`` 的后续流程）。

------------------------------------------------------------------ 准入判据
Hard Example 的价值在于「反复出现、确实值得长期盯防」的失败，不是每一次
偶发失败都该占一个回归位——回归集无限增长会稀释 held-out 的信噪比，也
会让 3B6 的 90 天 sim 回归拖慢。准入两条，都是显式判据（不满足则显式
跳过并给出原因，不是悄悄不落库——本仓库「判据静默做错事」是记录在案的
复发缺陷模式，见 ``taxonomy.py``/``divergence.py`` 模块头同一防御纪律）：

1. ``cluster.count >= min_count``（默认 ``DEFAULT_MIN_CLUSTER_COUNT = 3``，
   调用方可传参覆盖）——复现次数门槛，防止把单次偶发失败当成"值得长期
   回归盯防"的信号。
2. **非 classifier_unavailable 单簇**——``cluster.classifier_unavailable``
   为 ``True`` 时拒绝准入。这类簇是 3B4-2 LLM 辅助归类调用失败/解析失败
   的簇（``cluster.py`` 模块头路径 3），意味着我们连这个失败簇属于
   ``heuristic_class`` 之外的哪一类都不知道（``heuristic_class`` 本身是
   ``UNKNOWN``，LLM 又没能给出候选）——把一个连分类信息都没有的簇长期
   钉进回归集，对未来复核者没有可操作的上下文，且下次分类器可用时应该
   重新走一遍归类再决定要不要收录，而不是先入库锁定一个"未知"状态。
   注意：``heuristic_class is UNKNOWN`` 但 ``classifier_unavailable=False``
   （LLM 给出了 ``suggested_class`` 建议，只是没有覆写 heuristic 结论）
   **允许**准入——这种簇有可操作的分类线索，只是分类过程如实保留了
   "关键词判不出、LLM 建议了但未采信"这个中间状态,不是"完全不知道"。

------------------------------------------------------------------ case_key 派生：确定性、幂等
``hard_example_case_key`` 只由 ``FailureCluster.signature`` 派生（对
signature 做 sha256 摘要，前缀 ``"hard_example:"`` 避免与其它 case_key
生成规则撞号）。这保证「同一个失败簇再次被推荐入库」（比如日批任务
重复扫描同一时间窗口、或人工重跑一次聚类批处理）产出**同一个**
case_key——``promote_cluster_to_case`` 据此按 ``(tenant_id, case_key,
version=1)`` 查一次，命中则原地刷新 ``input_snapshot``/``tags``（簇的
``count``/``last_seen`` 等统计会随时间增长，刷新是有意的，不是幂等判断
出了错），不命中才新插一行——「同簇重推」不会在表里长出第二行代表同一
件事的记录。

``version`` 固定为 1，同 ``capture.py`` 的既有约定：Hard Example 没有
"同一个 case 升版"的业务概念（它代表的是"这个失败还在不在复现"，不是
一个随时间迭代措辞的测试用例定义）。

------------------------------------------------------------------ tenant_id 不从簇推导
``FailureCluster``/``FailureSignal`` 不携带租户隔离意义上的"这个簇属于
哪个 tenant"——``FailureSignal.signature()``（``contracts.py``）的定义
本就不含 ``tenant_id``，``cluster_signals()`` 纯按 signature 分组，理论
上一个簇可能聚合了多个 tenant 的失败信号（同一个错误文本+版本组合，
恰好在两个租户身上都发生）。``eval_registry_cases`` 的每一行必须属于
唯一 tenant（``UniqueConstraint(tenant_id, case_key, version)``、多租户
隔离是全仓惯例）,因此 ``promote_cluster_to_case`` 要求调用方显式传入
``tenant_id``（不从 ``cluster.representative.tenant_id`` 偷懒推导——那
只是代表样本恰好落在哪个租户，不代表整簇都是）。调用方（未来的批处理
编排层，本任务不做接线）的正确用法是：按 tenant 对 ``FailureSignal``
流预先分片后再调用 ``cluster_signals()``，保证喂进来的每个簇本就只
含单一 tenant 的信号，再把该 tenant_id 传给本函数。

------------------------------------------------------------------ 读取路径：不新增 API
落库形态与 3B0-2 生产捕获完全对齐（同一张表、同一组列），因此读取/组装
回 ``contracts.EvalCase``（供 suite 引用后被 ``run_suite`` 真的跑起来）
复用既有通路，不需要新端点：

- 按 dataset_key 查询：``agent.intelligence.eval_registry.service.
  list_cases(session, tenant_id=..., dataset_key="hard_examples")``。
- 组装回引擎可执行的 ``EvalCase``：``service.case_from_registry(row)``
  （空 ``assertions`` + 未注册 ``scoring_fn`` 时落到 ``service.
  DEFAULT_SCORING_NAME`` 中性打分，同 3B0-2 生产捕获的既有行为）。
- 挂进某个 suite：走 ``eval_registry_repo.create_suite_version`` 的既有
  ``case_refs`` 机制，把 ``(case_key, version=1)`` 加进去即可，不需要
  本模块提供额外接口。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.eval_models import EvalRegistryCase
from agent.engine.failure.cluster import FailureCluster
from agent.engine.failure.taxonomy import FailureClass

# eval-harness.md §5 的四个来源——种子集/生产捕获/仿真挖掘/RSI 提议。
# Hard Example 来自真实运行信号（Run.error/tool.blocked/critic.blocked/
# RiskIncident，见 engine/failure/contracts.py 的 FailureSource）自动
# 聚合成簇后达标晋升，全程无人工标注/无人工挑选——语义上落在同一个
# "自动捕获、非人工来源"的桶里，与 3B0-2 生产捕获（同样是自动、同样
# 无人工挑选，只是触发机制是「决策被驳回」而不是「失败信号复现达标」）
# 共享同一个 source 值；两者靠 dataset_key 区分（"rejection_capture" vs
# "hard_examples"），不是靠制造第二个 source 字符串区分——source 这一列
# 在 eval-harness.md 里本来就是粗粒度的"来源机制"分类,不是精细的"具体
# 产生路径"标签,后者正是 dataset_key 的职责（见 EvalRegistryCase
# docstring："dataset_key 是这批样本的分组标签"）。
SOURCE = "production"
DATASET_KEY = "hard_examples"

DEFAULT_MIN_CLUSTER_COUNT = 3

# 落库幂等：同簇重推只更新，不新增。见模块头「case_key 派生」。
HARD_EXAMPLE_VERSION = 1

STATUS_PROMOTED = "promoted"
STATUS_SKIPPED_BELOW_MIN_COUNT = "skipped_below_min_count"
STATUS_SKIPPED_CLASSIFIER_UNAVAILABLE = "skipped_classifier_unavailable"


class HardExampleError(Exception):
    """本模块的用户可见输入校验错误（比如空 ``tenant_id``）。"""


def hard_example_case_key(signature: str) -> str:
    """``FailureCluster.signature`` → 确定性 ``case_key``。

    对 signature 取 sha256 摘要而非原样使用——``signature()`` 是
    ``normalized_error`` 与人类可读的四元组拼接（可能任意长），
    ``EvalRegistryCase.case_key`` 是 ``String(128)``，直接拿长文本当主键
    列有截断风险；摘要保证定长（``"hard_example:" + 64 位十六进制`` =
    77 字符，远在 128 字节以内）且同一 signature 永远产出同一 case_key。
    """
    digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()
    return f"hard_example:{digest}"


@dataclass(frozen=True)
class HardExamplePromotionOutcome:
    """一次准入判定 + （若准入）落库的完整结果。``status`` 三态之一（见
    模块级 ``STATUS_*`` 常量）：显式区分"入库了"与"为什么没入库"，调用
    方不需要靠 ``case is None`` 反推原因——``reason`` 直接给出人类可读
    的解释，同本包 ``divergence.DivergenceVerdict`` 的既有风格。
    """

    status: str
    signature: str
    cluster_count: int
    reason: str
    case: EvalRegistryCase | None

    def to_dict(self) -> dict:
        return {
            "status": self.status, "signature": self.signature,
            "cluster_count": self.cluster_count, "reason": self.reason,
            "case_id": self.case.id if self.case is not None else None,
        }


def _build_input_snapshot(cluster: FailureCluster) -> dict:
    """代表样本 + 簇统计 + 版本四元组，三段式快照（任务简报字面要求）。"""
    rep = cluster.representative
    return {
        "representative": {
            "source": rep.source.value,
            "failure_class": rep.failure_class.value,
            "run_id": rep.run_id,
            "occurred_at": rep.occurred_at.isoformat(),
            "raw_error": rep.raw_error,
            "normalized_error": rep.normalized_error,
            "detail": dict(rep.detail),
        },
        "cluster_stats": {
            "signature": cluster.signature,
            "count": cluster.count,
            "first_seen": cluster.first_seen.isoformat(),
            "last_seen": cluster.last_seen.isoformat(),
            "heuristic_class": cluster.heuristic_class.value,
            "class_distribution": {
                cls.value: n for cls, n in cluster.class_distribution.items()},
            "source_distribution": {
                src.value: n for src, n in cluster.source_distribution.items()},
            "suggested_class": (
                cluster.suggested_class.value
                if cluster.suggested_class is not None else None),
            "suggestion_rationale": cluster.suggestion_rationale,
            "conflict": cluster.conflict,
        },
        "versions": {
            "prompt_version": cluster.versions.prompt_version,
            "model_version": cluster.versions.model_version,
            "playbook_version": cluster.versions.playbook_version,
            "tool_version": cluster.versions.tool_version,
        },
    }


def _tags_for(cluster: FailureCluster) -> list[str]:
    tags = ["hard_example", f"failure_class:{cluster.heuristic_class.value}"]
    if cluster.suggested_class is not None:
        tags.append(f"suggested_class:{cluster.suggested_class.value}")
    if cluster.conflict:
        tags.append("classification_conflict")
    return tags


async def promote_cluster_to_case(
        session: AsyncSession, cluster: FailureCluster, *,
        tenant_id: str, domain: str = "",
        min_count: int = DEFAULT_MIN_CLUSTER_COUNT,
) -> HardExamplePromotionOutcome:
    """失败簇 → 回归 case（若达到准入判据）。

    准入判据见模块头「准入判据」，不满足时**不做任何数据库 I/O**（判据
    检查在查库之前，跳过路径零副作用），返回值的 ``status`` 显式标出
    是哪条判据没过，``case`` 为 ``None``——不静默、不落一行"半成品"数据。

    准入通过时落 ``eval_registry_cases``（见模块头「建表与否」，不建新
    表）：``dataset_key="hard_examples"``，``source="production"``，
    ``case_key`` 由 ``hard_example_case_key(cluster.signature)`` 确定性
    派生，``version=1`` 固定。按 ``(tenant_id, case_key, version)`` 幂等：
    命中已存在的行则原地刷新 ``input_snapshot``/``tags``/``domain``（簇
    统计会随时间增长，"推荐入库"这个动作本身允许重复执行并刷新证据，
    不是只能成功一次），不命中才新插一行。
    """
    if not tenant_id:
        raise HardExampleError(
            "promote_cluster_to_case requires a non-empty tenant_id — "
            "FailureCluster does not carry tenant identity itself (see "
            "module docstring 'tenant_id 不从簇推导'), callers must supply "
            "it explicitly after pre-sharding signals by tenant")

    if cluster.count < min_count:
        return HardExamplePromotionOutcome(
            status=STATUS_SKIPPED_BELOW_MIN_COUNT,
            signature=cluster.signature, cluster_count=cluster.count,
            reason=(
                f"cluster.count={cluster.count} < min_count={min_count}: "
                "not enough repeated occurrences to justify a permanent "
                "regression slot"),
            case=None)

    if cluster.classifier_unavailable:
        return HardExamplePromotionOutcome(
            status=STATUS_SKIPPED_CLASSIFIER_UNAVAILABLE,
            signature=cluster.signature, cluster_count=cluster.count,
            reason=(
                "cluster.classifier_unavailable=True: the LLM-assisted "
                "classifier call failed or its response was unparseable "
                "(see engine/failure/cluster.py path 3), leaving this "
                "cluster with no actionable classification context; "
                "promotion is deferred until a future re-classification "
                "attempt succeeds"),
            case=None)

    case_key = hard_example_case_key(cluster.signature)
    snapshot = _build_input_snapshot(cluster)
    tags = _tags_for(cluster)

    existing = await session.scalar(select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == tenant_id,
        EvalRegistryCase.case_key == case_key,
        EvalRegistryCase.version == HARD_EXAMPLE_VERSION))
    if existing is not None:
        existing.input_snapshot = snapshot
        existing.tags = tags
        existing.domain = domain
        row = existing
    else:
        row = EvalRegistryCase(
            tenant_id=tenant_id, case_key=case_key,
            version=HARD_EXAMPLE_VERSION, dataset_key=DATASET_KEY,
            source=SOURCE, domain=domain, tags=tags,
            input_snapshot=snapshot, assertions=[], scoring_fn="",
            n_repeats=1, status="active")
        session.add(row)

    await session.flush()
    return HardExamplePromotionOutcome(
        status=STATUS_PROMOTED, signature=cluster.signature,
        cluster_count=cluster.count, reason="", case=row)


async def promote_clusters_to_cases(
        session: AsyncSession, clusters: list[FailureCluster], *,
        tenant_id: str, domain: str = "",
        min_count: int = DEFAULT_MIN_CLUSTER_COUNT,
) -> list[HardExamplePromotionOutcome]:
    """批量版本——按输入顺序逐簇调用 ``promote_cluster_to_case``，返回
    与输入等长的结果列表（含被跳过的簇，不悄悄丢弃跳过项）。不做任何
    跨簇的合并/去重逻辑——``cluster_signals()`` 产出的簇本身已按
    signature 互斥分组，这里只是省调用方写循环。
    """
    return [
        await promote_cluster_to_case(
            session, cluster, tenant_id=tenant_id, domain=domain,
            min_count=min_count)
        for cluster in clusters
    ]
