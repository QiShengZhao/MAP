"""Failure→Candidate 建议链（TASK 3B4-3，``docs/phase3/batch3B-plan.md``
§6：「Failure→Candidate 建议链（失败簇作 optimizer 输入格式）」）。

------------------------------------------------------------------ 这个文件是什么
把 ``cluster.FailureCluster``（3B4-2 产出）转换成一个标准化的、可以喂给
未来 3C ``OptimizationJob`` 的输入形态——``FailureCandidateSuggestion``。本
文件只做**格式转换**，不做任何优化决策本身：不判断"应该改哪个 prompt"、
不生成候选文本、不调用 model_router。它回答的唯一问题是——「这个失败簇，
如果要变成一个待优化的改动候选，它在 change_gate 四类改动（``PROMPT`` /
``MODEL`` / ``PLAYBOOK`` / ``TOOL``）里指向哪一维/哪几维」，答案直接来自
``FailureCluster.versions``（``contracts.VersionQuadruple``）四个字段谁非空。

------------------------------------------------------------------ 契约稳定性声明
🔶 **消费侧 3C 定稿前，此契约可微调。** H7（``OptimizationJob``/``Candidate``
状态机契约）在本任务落地时尚未冻结（见 ``batch3B-plan.md`` §5 表格）——
本文件只定义"生产侧"（失败簇 → 建议）的输出格式，不代表 3C 消费侧已经
确认这就是它想要的输入形态。字段命名/分组若与 3C 落地时的真实需求冲突，
以 3C 任务的裁决为准，届时回来改本文件，不需要经过额外审批（本模块
不是 L-X 受保护资源）。

------------------------------------------------------------------ 为什么是"建议链"而不是"建议"单数
一个失败簇的版本四元组可能不止一维非空（比如同时改了 prompt 又换了
model，两者共同导致某类失败复现）。``suggest_from_cluster`` 因此不是"猜
一个最可能的维度"，而是把**所有**非空维度原样映射进
``FailureCandidateSuggestion.change_dimensions``（一个元组，可能含 1~4
个 ``ChangeDimensionSuggestion``）——不猜哪个更重要，把判断权交给下游
（3C optimizer 或人工复核）。

------------------------------------------------------------------ 全空 → None 的语义
版本四元组四个字段全部为空串时（``contracts.py`` 文档头点名的「已知
缺口」：截至本任务，仓库里没有任何调用点能同时提供四个版本值，多数
真实信号目前四元组默认全空），``suggest_from_cluster`` 返回 ``None``——
不是"没有失败"，是"这个失败簇没有携带任何版本归属信息，无法指向
change_gate 的任何一维，装作能指向是猜"。调用方想知道 ``None`` 的原因
不需要靠猜或重新推导，``why_no_suggestion`` 显式给出（见该函数文档串；
当前只有一条路径会触发 ``None``，但把原因查询做成独立函数是为了未来
``suggest_from_cluster`` 若长出第二条返回 ``None`` 的路径时，原因查询点
不必分散到每个调用方各自重新判断）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping

from agent.engine.contracts import ContractError
from agent.engine.eval.change_gate import ChangeType
from agent.engine.failure.cluster import FailureCluster
from agent.engine.failure.contracts import FailureSource, VersionQuadruple
from agent.engine.failure.taxonomy import FailureClass

# VersionQuadruple 字段名 → change_gate.ChangeType 的映射，声明顺序即
# ``change_dimensions`` 的输出顺序（确定性：不依赖字典遍历顺序等运行时
# 细节）。四元组字段名与 ChangeType 成员本就是 1:1 对应关系
# （见 contracts.py 模块头「VersionQuadruple 四个字段的选取依据」），
# 这里只是把那份既有对应关系落成一张显式表。
_QUADRUPLE_FIELD_TO_CHANGE_TYPE: tuple[tuple[str, ChangeType], ...] = (
    ("prompt_version", ChangeType.PROMPT),
    ("model_version", ChangeType.MODEL),
    ("playbook_version", ChangeType.PLAYBOOK),
    ("tool_version", ChangeType.TOOL),
)


@dataclass(frozen=True)
class ChangeDimensionSuggestion:
    """版本四元组的一个非空维度 → 一个 change_gate 改动维度的映射结果。

    ``target`` 直接是该维度在 ``VersionQuadruple`` 上的原始字符串值（比如
    ``model_version="router-v2"``）——本层不解释这个字符串的具体含义
    （与 ``change_gate.ChangeDescriptor.target`` 同一「引擎不知道领域
    含义」原则），只是把"这次失败发生时这一维是这个版本"的事实原样
    传递给下游。
    """

    change_type: ChangeType
    target: str

    def __post_init__(self) -> None:
        if not isinstance(self.change_type, ChangeType):
            raise ContractError(
                f"ChangeDimensionSuggestion.change_type must be a "
                f"ChangeType instance, got {self.change_type!r}")
        if not self.target:
            raise ContractError(
                "ChangeDimensionSuggestion.target must be non-empty — an "
                "empty version value means this dimension should not have "
                "been included at all (suggest_from_cluster only includes "
                "dimensions where the version string is non-empty)")


@dataclass(frozen=True)
class FailureCandidateSuggestion:
    """一个失败簇作为 optimizer 输入的标准化形态。字段分组：

    - ``signature``/``normalized_error``/``versions``：分组键本体，直接
      取自 ``FailureCluster`` 同名字段，供下游与簇本身、与其它下游产物
      （比如 3B4-3 另一半的 Hard Example Registry 行）按 signature 对账。
    - ``change_dimensions``：建议改动维度，见模块头「为什么是建议链」。
      非空元组（``suggest_from_cluster`` 全空时返回 ``None`` 而不是构造
      一个空元组的实例——空元组的建议没有意义，不该存在这种半成品对象）。
    - ``cluster_count``/``first_seen``/``last_seen``：簇统计，供下游判断
      这个候选的"证据强度"（复现次数、时间跨度）。
    - ``heuristic_class``/``class_distribution``/``suggested_class``/
      ``suggestion_rationale``/``conflict``：分类结论（含 LLM 建议与
      conflict 标记），原样透传自 ``FailureCluster``，不重新判断。
    - ``representative_raw_error``/``representative_source``：代表错误
      的原始文本与来源，供人工复核时看真实上下文（``normalized_error``
      已经归一化，丢失了具体细节）。
    """

    signature: str
    normalized_error: str
    versions: VersionQuadruple
    change_dimensions: tuple[ChangeDimensionSuggestion, ...]
    cluster_count: int
    first_seen: datetime
    last_seen: datetime
    heuristic_class: FailureClass
    class_distribution: Mapping[FailureClass, int]
    suggested_class: FailureClass | None
    suggestion_rationale: str
    conflict: bool
    representative_raw_error: str
    representative_source: FailureSource

    def __post_init__(self) -> None:
        if not self.change_dimensions:
            raise ContractError(
                "FailureCandidateSuggestion.change_dimensions must be "
                "non-empty — construct via suggest_from_cluster(), which "
                "returns None (not an empty-dimensions instance) when the "
                "version quadruple is entirely empty")
        for dim in self.change_dimensions:
            if not isinstance(dim, ChangeDimensionSuggestion):
                raise ContractError(
                    "FailureCandidateSuggestion.change_dimensions entries "
                    f"must be ChangeDimensionSuggestion, got {dim!r}")
        seen_types = [d.change_type for d in self.change_dimensions]
        if len(seen_types) != len(set(seen_types)):
            raise ContractError(
                "FailureCandidateSuggestion.change_dimensions must not "
                f"repeat a change_type: {seen_types!r}")
        if self.cluster_count < 1:
            raise ContractError(
                "FailureCandidateSuggestion.cluster_count must be >= 1, "
                f"got {self.cluster_count}")
        if self.first_seen > self.last_seen:
            raise ContractError(
                "FailureCandidateSuggestion.first_seen must not be after "
                f"last_seen: {self.first_seen!r} > {self.last_seen!r}")
        if not isinstance(self.heuristic_class, FailureClass):
            raise ContractError(
                "FailureCandidateSuggestion.heuristic_class must be a "
                f"FailureClass instance, got {self.heuristic_class!r}")
        if (self.suggested_class is not None
                and not isinstance(self.suggested_class, FailureClass)):
            raise ContractError(
                "FailureCandidateSuggestion.suggested_class must be a "
                f"FailureClass instance or None, got {self.suggested_class!r}")
        if self.conflict and self.suggested_class is None:
            raise ContractError(
                "FailureCandidateSuggestion.conflict=True requires a "
                "suggested_class to conflict with, same invariant as "
                "FailureCluster.conflict")


def suggest_from_cluster(cluster: FailureCluster
                         ) -> FailureCandidateSuggestion | None:
    """``FailureCluster`` → ``FailureCandidateSuggestion``。

    版本四元组里每一个非空字段映射到对应的 ``ChangeType``（声明顺序：
    prompt → model → playbook → tool，见 ``_QUADRUPLE_FIELD_TO_CHANGE_TYPE``），
    全部收进 ``change_dimensions``。四个字段全空时返回 ``None``（原因见
    ``why_no_suggestion``），**不**猜一个默认维度、**不**抛异常——「没有
    版本信息」是当前多数信号的正常状态（见 ``contracts.py`` 已知缺口），
    不是需要中断处理的错误。
    """
    dims = tuple(
        ChangeDimensionSuggestion(change_type=change_type, target=value)
        for field_name, change_type in _QUADRUPLE_FIELD_TO_CHANGE_TYPE
        if (value := getattr(cluster.versions, field_name))
    )
    if not dims:
        return None
    return FailureCandidateSuggestion(
        signature=cluster.signature,
        normalized_error=cluster.normalized_error,
        versions=cluster.versions,
        change_dimensions=dims,
        cluster_count=cluster.count,
        first_seen=cluster.first_seen,
        last_seen=cluster.last_seen,
        heuristic_class=cluster.heuristic_class,
        class_distribution=dict(cluster.class_distribution),
        suggested_class=cluster.suggested_class,
        suggestion_rationale=cluster.suggestion_rationale,
        conflict=cluster.conflict,
        representative_raw_error=cluster.representative.raw_error,
        representative_source=cluster.representative.source,
    )


def why_no_suggestion(cluster: FailureCluster) -> str:
    """当 ``suggest_from_cluster(cluster)`` 返回 ``None`` 时，调用方用这个
    函数查询原因，而不是自己重新推导或干脆不问（模块头「不猜」纪律的
    延伸：不猜维度，也不该让"为什么没有建议"变成一个不可查询的静默事实）。

    对一个**会**产出建议的簇调用本函数是调用方用错场景（正常流程应该是
    ``suggest_from_cluster`` 返回非 ``None`` 时直接用那个结果，不该再来
    问原因）——返回空字符串而不是抛异常，因为"没有原因需要解释"本身也是
    一个合法答案，不值得让调用方多包一层 try/except 才能安全调用。
    """
    if any(cluster.versions.as_tuple()):
        return ""
    return (
        "cluster.versions（prompt/model/playbook/tool 四元组）全部为空："
        "该失败簇没有携带任何版本归属信息，无法映射到 change_gate 的任何 "
        "ChangeType 维度。这不是分类失败，是上游 FailureSignal 采集时四"
        "元组字段本就缺失——全仓尚无 Agent Version Registry 汇总四元组"
        "（见 engine/failure/contracts.py 模块头「已知缺口」），多数真实"
        "信号目前四元组默认全空，装作能指向某个维度会是凭空猜测。"
    )
