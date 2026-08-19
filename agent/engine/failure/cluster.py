"""失败聚类窄通路 + LLM 辅助归类（TASK 3B4-2，``docs/phase3/batch3B-plan.md``
§6：「聚类窄通路：signature（error 归一化 + 版本四元组）分组 + LLM 辅助归类
（经 model_router）」）。

本文件建在 3B4-1 的 ``contracts.FailureSignal``/``taxonomy.FailureClass``/
``normalize.classify()`` 之上，只做两件事：

1. ``cluster_signals()``——按 ``FailureSignal.signature()`` 把散点信号分组
   聚合成 ``FailureCluster``，确定性排序（计数降序）。
2. ``classify_unknown_clusters()``——对关键词判不出来的簇（``heuristic_class
   is FailureClass.UNKNOWN``）经注入的 ``ClassifierCaller`` 取一次 LLM
   辅助归类**建议**。

------------------------------------------------------------------ 端口/适配器
延续 ``engine/eval/judge.py`` 已确立的边界：``ClassifierCaller`` 是纯
Protocol，只接收/返回消息文本，本文件负责渲染 prompt 与解析 JSON 回复；
真正「调哪个 provider、算不算成本」的实现（包一层 ``model_router.chat``，
调用标 ``purpose="failure_classify"``）活在引擎外，本包不 import
``model_router``。见文件尾「建议接线点」。

------------------------------------------------------------------ heuristic_class 的口径
``FailureCluster.heuristic_class`` 不是重新调用 ``normalize.classify()``
现算的，是簇内成员 ``FailureSignal.failure_class`` 字段的**众数**
（``class_distribution`` 暴露完整分布）。选众数而不是重新分类，理由：

- 同一个 signature 的成员在通过 ``adapters.py`` 正常摄入时，
  ``failure_class`` 本就是 ``normalize.classify(source, normalized_error)``
  的产物，而 ``classify()`` 只看 ``normalized_error``（同 signature 必然
  同 ``normalized_error``），所以正常情况下众数永远是一致的单一值——
  众数在这条路径上等价于「就是那个值」，不丢失任何信息。
- 但契约层（``contracts.FailureSignal``）并不强制 ``failure_class`` 必须
  等于 ``classify()`` 的现算结果（测试里就有直接构造 ``FailureSignal``
  显式传任意 ``failure_class`` 的用法）。真实数据也可能因为分类规则表
  在不同时间点演进（``normalize.py`` 的 ``_KEYWORD_RULES`` 后续扩表）而
  让同 signature 的旧信号与新信号被标成不同类。众数做法对这种边缘情况
  不崩溃、如实暴露分布，比「重新算一遍覆盖历史结论」更诚实——不悄悄
  改写已经落库的历史分类。
- 众数打平：多个类计数并列时，取 ``FailureClass`` 枚举声明顺序里更靠前
  的成员（``UNKNOWN`` 声明在最后一位，因此并列时天然让位给任何更具体的
  类）——确定性、不依赖输入信号的到达顺序。

------------------------------------------------------------------ 三种 LLM 归类路径的语义
``classify_unknown_clusters()`` 只处理 ``heuristic_class is UNKNOWN`` 的簇
（非 UNKNOWN 簇原样透传，不调用 LLM，省成本）。三条路径：

1. **建议成功**：``suggested_class``/``suggestion_rationale`` 被填充，
   但簇的 ``heuristic_class`` 字段本身**永远不被覆写**（一直留在
   ``UNKNOWN``——「不直接覆写 taxonomy 的关键词判定」的字面落实：taxonomy
   结论是「关键词判不出来」这件事本身是历史事实，不因为后来有了 LLM
   建议就改写）。调用方（3B4-3 或人工复核）要不要采纳 ``suggested_class``
   是下游决策，本层只负责如实提供建议。
2. **conflict**：簇内即使整体众数是 UNKNOWN，也可能存在少数派成员已经
   带着某个非 UNKNOWN 的 ``failure_class``（见上一节「边缘情况」）——这是
   簇内已经存在的、真实的关键词判定证据，不是本层凭空捏造的比较基准。
   若 LLM 建议的类别与这些少数派证据不一致，显式标 ``conflict=True``，
   两个结论都保留在簇上（``suggested_class`` 与 ``class_distribution``
   都不删），不静默采信任何一边。簇内没有任何非 UNKNOWN 少数派证据时，
   建议无可比对对象，``conflict`` 恒为 ``False``（不是「和 UNKNOWN 比不
   一致」这种没有信息量的判断——UNKNOWN 本来就是「不知道」，任何具体建议
   都会"不同于"不知道，把这种情况也标 conflict 会让这个字段对每条成功
   建议都恒为 True，失去区分度）。
3. **classifier_unavailable**：``caller`` 调用抛异常（真实适配器应在
   网络/限流/超时场景抛 ``ClassifierUnavailableError``，或任何其它异常，
   本层一律兜底捕获）、或回复解析失败（``ClassifierResponseError``：不是
   合法 JSON，或 ``failure_class`` 字段不是 14 个合法值之一）——簇原样
   保留（不丢），``suggested_class`` 保持 ``None``（不猜类：不可用不等于
   随便给一个值），只标 ``classifier_unavailable=True`` 留痕。

``FailureCluster.__post_init__`` 把「不猜类」钉成构造期不变量：
``classifier_unavailable`` 与 ``suggested_class`` 非空互斥；``conflict``
要求先有 ``suggested_class``（没有建议就无所谓冲突）。

------------------------------------------------------------------ 版本四元组
``FailureCluster.versions`` 直接取自代表样本的 ``VersionQuadruple``——
同 signature 的成员按 ``contracts.FailureSignal.signature()`` 的定义必然
共享同一个四元组（signature 本身就是 ``normalized_error`` + 四元组拼出来
的），``__post_init__`` 对此做校验而非信任调用方。3B4-3 的 Failure→Candidate
建议链直接从簇上读这个字段，不需要重新下钻到成员信号。

------------------------------------------------------------------ 建议接线点（留给后续任务）
真实 ``ClassifierCaller`` 实现（引擎外）：包一层 ``model_router.chat``，
把 ``ClassifierModelTurn.content``/``cost_usd`` 从 provider 回复里取出；
调用标 ``purpose="failure_classify"``（成本核算复用 3B1-3 的
``purpose=judge`` 同款接线思路，非本任务范围）；网络/限流/超时异常包一层
``ClassifierUnavailableError`` 抛出，让 ``classify_unknown_clusters()`` 的
既有捕获逻辑正确落到 ``classifier_unavailable`` 语义，不需要改本文件。
接线发生在引擎外的编排层（哪层触发聚类批处理是 3B4-3/运营面的事），本任务
不做接线，只交付端口。
"""
from __future__ import annotations

import dataclasses
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping, Protocol

from agent.engine.contracts import ContractError
from agent.engine.failure.contracts import FailureSignal, FailureSource, VersionQuadruple
from agent.engine.failure.taxonomy import FailureClass

# FailureClass 声明顺序索引——众数打平与判空都靠这个表达「UNKNOWN 声明在
# 最后，并列时天然让位给更具体的类」，不依赖任何运行时到达顺序。
_CLASS_DECLARATION_ORDER: dict[FailureClass, int] = {
    cls: idx for idx, cls in enumerate(FailureClass)
}


# ============================================================== FailureCluster

@dataclass(frozen=True)
class FailureCluster:
    """同 signature 的失败信号聚合体。字段分组：

    - ``signature``/``normalized_error``/``versions``：分组键本体，见
      ``contracts.FailureSignal.signature()``。
    - ``heuristic_class``/``class_distribution``：关键词判定结论（众数）与
      完整分布，口径见模块头「heuristic_class 的口径」。
    - ``count``/``first_seen``/``last_seen``/``source_distribution``：
      任务简报点名的聚合维度——计数、首末时间、来源分布。
    - ``representative``：代表样本，取簇内 ``occurred_at`` 最早的一条
      （并列时再按 ``run_id``/``raw_error`` 打平，保证选取结果不依赖
      输入信号到达顺序）。
    - ``suggested_class``/``suggestion_rationale``/``conflict``/
      ``classifier_unavailable``：LLM 辅助归类三条路径的落点，见模块头。
      ``cluster_signals()`` 产出的簇这四个字段均为初始值（``None``/``""``/
      ``False``/``False``）；只有 ``classify_unknown_clusters()`` 会把
      它们填上。
    """

    signature: str
    normalized_error: str
    versions: VersionQuadruple
    heuristic_class: FailureClass
    class_distribution: Mapping[FailureClass, int]
    count: int
    first_seen: datetime
    last_seen: datetime
    source_distribution: Mapping[FailureSource, int]
    representative: FailureSignal
    suggested_class: FailureClass | None = None
    suggestion_rationale: str = ""
    conflict: bool = False
    classifier_unavailable: bool = False

    def __post_init__(self) -> None:
        if self.count < 1:
            raise ContractError(
                f"FailureCluster.count must be >= 1, got {self.count}")
        if self.first_seen > self.last_seen:
            raise ContractError(
                "FailureCluster.first_seen must not be after last_seen: "
                f"{self.first_seen!r} > {self.last_seen!r}")
        if sum(self.source_distribution.values()) != self.count:
            raise ContractError(
                "FailureCluster.source_distribution must sum to count "
                f"({self.count}), got {dict(self.source_distribution)!r}")
        if sum(self.class_distribution.values()) != self.count:
            raise ContractError(
                "FailureCluster.class_distribution must sum to count "
                f"({self.count}), got {dict(self.class_distribution)!r}")
        if self.representative.signature() != self.signature:
            raise ContractError(
                "FailureCluster.representative does not belong to this "
                f"cluster: representative.signature()="
                f"{self.representative.signature()!r} != "
                f"{self.signature!r}")
        if self.representative.versions != self.versions:
            raise ContractError(
                "FailureCluster.versions must match representative.versions "
                "(same signature implies same version quadruple)")
        if self.representative.normalized_error != self.normalized_error:
            raise ContractError(
                "FailureCluster.normalized_error must match "
                "representative.normalized_error")
        if (self.suggested_class is not None
                and not isinstance(self.suggested_class, FailureClass)):
            raise ContractError(
                "FailureCluster.suggested_class must be a FailureClass "
                f"instance or None, got {self.suggested_class!r}")
        if self.classifier_unavailable and self.suggested_class is not None:
            raise ContractError(
                "FailureCluster.classifier_unavailable=True must not carry "
                "a suggested_class — unavailable means no guess was made, "
                "not a partial/uncertain guess")
        if self.conflict and self.suggested_class is None:
            raise ContractError(
                "FailureCluster.conflict=True requires a suggested_class "
                "to conflict with — there is nothing to flag as "
                "inconsistent without a suggestion")


def cluster_signals(signals: Iterable[FailureSignal]) -> list[FailureCluster]:
    """按 ``signature()`` 分组聚合，确定性排序（计数降序，signature 升序
    打平——signature 在同一批次内唯一，打平键本身即已确定性，不需要更多
    维度）。

    只做分组聚合，不做任何 LLM 相关的事——LLM 辅助归类是独立的下一步
    （``classify_unknown_clusters()``），两者拆开是因为分组是纯同步、
    无 I/O 的确定性计算，归类要 await 注入的 caller，混在一个函数里会
    强迫『不需要 LLM 的调用方』也要写 async 代码。
    """
    groups: dict[str, list[FailureSignal]] = {}
    for sig in signals:
        groups.setdefault(sig.signature(), []).append(sig)
    clusters = [_build_cluster(members) for members in groups.values()]
    clusters.sort(key=lambda c: (-c.count, c.signature))
    return clusters


def _mode_failure_class(counts: Counter) -> FailureClass:
    max_count = max(counts.values())
    candidates = [cls for cls, n in counts.items() if n == max_count]
    return min(candidates, key=lambda c: _CLASS_DECLARATION_ORDER[c])


def _build_cluster(members: list[FailureSignal]) -> FailureCluster:
    first = members[0]
    class_counts: Counter = Counter(m.failure_class for m in members)
    source_counts: Counter = Counter(m.source for m in members)
    occurred_ats = [m.occurred_at for m in members]
    representative = min(members, key=lambda m: (m.occurred_at, m.run_id, m.raw_error))
    return FailureCluster(
        signature=first.signature(),
        normalized_error=first.normalized_error,
        versions=first.versions,
        heuristic_class=_mode_failure_class(class_counts),
        class_distribution=dict(class_counts),
        count=len(members),
        first_seen=min(occurred_ats),
        last_seen=max(occurred_ats),
        source_distribution=dict(source_counts),
        representative=representative,
    )


# ======================================================= LLM 辅助归类（端口）

@dataclass(frozen=True)
class ClassifierModelTurn:
    """一次分类器模型调用的结果——形态与 ``eval/judge.py`` 的
    ``JudgeModelTurn`` 一致（同一个『引擎只要一段文本 + 成本』的最小契约）。
    """

    content: str = ""
    cost_usd: float = 0.0


class ClassifierCaller(Protocol):
    """LLM 辅助归类的模型调用注入点，与 ``eval/judge.py`` 的
    ``JudgeModelCaller`` 同一模式：真实实现（包一层 ``model_router.chat``，
    调用标 ``purpose="failure_classify"``）活在引擎外，本包不 import
    ``model_router``。见模块头「建议接线点」。
    """

    async def __call__(self, messages: tuple[dict, ...]) -> ClassifierModelTurn: ...


class ClassifierResponseError(Exception):
    """分类器回复不符合期望格式（JSON 解析失败，或 ``failure_class`` 字段
    不是 14 个合法枚举值之一）——运行期解析失败，不是构造期违规。
    """


class ClassifierUnavailableError(Exception):
    """真实 ``ClassifierCaller`` 实现应在网络/限流/超时等场景下抛出此异常，
    标记「这次分类器调用不可用」（区别于 ``ClassifierResponseError``
    「调用成功但格式解析失败」）。``classify_unknown_clusters()`` 对两者
    一视同仁，都归入 ``classifier_unavailable`` 语义。
    """


@dataclass(frozen=True)
class ClassifierSuggestion:
    """LLM 对一个 UNKNOWN 簇的分类建议——纯建议，不是最终结论。"""

    suggested_class: FailureClass
    rationale: str = ""
    raw_response: str = ""
    cost_usd: float = 0.0


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> dict:
    """同 ``eval/judge.py::_extract_json`` 的解析策略（优先整段当 JSON，
    退而求其次抓第一个花括号片段），此处独立实现一份而非跨模块引用私有
    函数——``engine/failure`` 与 ``engine/eval`` 是两条并行任务线各自的
    产出，不互相耦合对方的实现细节。两种都失败即抛
    ``ClassifierResponseError``，不猜测、不返回空字典掩盖问题。
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_BLOCK_RE.search(text)
    if not match:
        raise ClassifierResponseError(
            f"classifier response is not JSON and contains no JSON block: "
            f"{text!r}")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as e:
        raise ClassifierResponseError(
            f"classifier response JSON block failed to parse: {e}: {text!r}"
        ) from e


_VALID_CLASS_VALUES: frozenset[str] = frozenset(c.value for c in FailureClass)


def _render_classification_prompt(cluster: FailureCluster) -> str:
    valid = ", ".join(sorted(_VALID_CLASS_VALUES))
    return (
        "以下是一组反复出现、关键词规则无法归类的失败信号（已按错误文本"
        "归一化聚合）：\n\n"
        f"归一化错误文本：{cluster.normalized_error}\n"
        f"出现次数：{cluster.count}\n"
        f"代表样本原始文本：{cluster.representative.raw_error}\n\n"
        f"请从以下类别中选出最贴切的一个：{valid}\n\n"
        '只以 JSON 输出，不要任何 JSON 之外的文字，格式：'
        '{"failure_class": "<上述类别之一>", "rationale": "<text>"}'
    )


async def _call_classifier(cluster: FailureCluster, caller: ClassifierCaller
                           ) -> ClassifierSuggestion:
    prompt = _render_classification_prompt(cluster)
    turn = await caller(({"role": "user", "content": prompt},))
    raw = _extract_json(turn.content)
    value = raw.get("failure_class")
    if value not in _VALID_CLASS_VALUES:
        raise ClassifierResponseError(
            f"classifier response failure_class must be one of "
            f"{sorted(_VALID_CLASS_VALUES)}, got {value!r}: {raw!r}")
    return ClassifierSuggestion(
        suggested_class=FailureClass(value),
        rationale=str(raw.get("rationale", "")),
        raw_response=turn.content,
        cost_usd=turn.cost_usd,
    )


def _has_conflicting_minority_evidence(cluster: FailureCluster,
                                       suggested: FailureClass) -> bool:
    """簇内是否存在与 ``suggested`` 不一致的非 UNKNOWN 少数派关键词证据。

    没有任何非 UNKNOWN 少数派时返回 ``False``（无可比对对象，不是
    「和 UNKNOWN 比不一致」这种没有信息量的判断，见模块头说明）。
    """
    non_unknown = {cls for cls in cluster.class_distribution
                   if cls is not FailureClass.UNKNOWN}
    if not non_unknown:
        return False
    return suggested not in non_unknown


async def classify_unknown_clusters(
    clusters: Iterable[FailureCluster], caller: ClassifierCaller,
) -> list[FailureCluster]:
    """对 ``heuristic_class is UNKNOWN`` 的簇逐一取一次 LLM 辅助归类建议。

    非 UNKNOWN 簇原样透传（不调用 ``caller``，不产生调用成本）。返回的是
    **新**簇列表（``dataclasses.replace``，不原地改动传入的簇——``engine``
    层值对象一律不可变，与 ``contracts.py`` 里其它 frozen dataclass 同一
    纪律）。三条路径的语义见模块头「三种 LLM 归类路径的语义」。
    """
    out: list[FailureCluster] = []
    for cluster in clusters:
        if cluster.heuristic_class is not FailureClass.UNKNOWN:
            out.append(cluster)
            continue
        try:
            suggestion = await _call_classifier(cluster, caller)
        except Exception:
            # 捕获边界刻意画在这里，只包住「调用 caller + 解析回复」这一段
            # 不受信任的外部调用；簇构造/分组逻辑本身不在这个 try 块内，
            # 出了问题应该照常抛出，不被这里的兜底误吞。宽泛捕获是有意的：
            # caller 是引擎外注入的第三方边界（真实实现应抛
            # ClassifierUnavailableError 表示网络/限流/超时，解析失败抛
            # ClassifierResponseError），但『LLM 不可用』这件事本身在
            # 任务简报里没有被限定只能是这两种异常——任何来自这条外部调用
            # 边界的失败都必须落 classifier_unavailable，不能让某个没预料到
            # 的异常类型直接中断整批聚类处理，见模块头路径 3。
            out.append(dataclasses.replace(cluster, classifier_unavailable=True))
            continue
        conflict = _has_conflicting_minority_evidence(
            cluster, suggestion.suggested_class)
        out.append(dataclasses.replace(
            cluster,
            suggested_class=suggestion.suggested_class,
            suggestion_rationale=suggestion.rationale,
            conflict=conflict,
        ))
    return out
