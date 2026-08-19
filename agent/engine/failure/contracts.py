"""FailureSignal 契约：四来源统一形态 + signature() 聚类分组键雏形。

背景（``docs/phase3/batch3B-plan.md`` §6 组 3B4，TASK 3B4-1）：``fact_failures``
目标表本波未建（全仓 0 命中，归 3A/D 数据线，尚未落地）。本文件因此只定义
信号在内存里的统一形态——不涉及任何持久化字段（不预设列名、不预设主键
策略），落库映射交给 D 线在建表时按 ``sink.FailureSink`` 的接口自行决定。

``VersionQuadruple`` 四个字段的选取依据：``agent/engine/eval/change_gate.py``
里的 ``ChangeType``（``PROMPT`` / ``MODEL`` / ``PLAYBOOK`` / ``TOOL``）是本
仓库里唯一已经定案的「四类改动」概念——``batch3B-plan.md`` §6 出口验收 #3
明确要求「gate 覆盖 prompt/model/playbook/tool 100%」。四元组直接复用这四
个维度的命名，使同一个改动在 change_gate 里的身份和在 failure taxonomy 里
的身份可以直接对齐比较，不需要再造一套平行的版本概念。**已知缺口**：
截至本任务，仓库里没有任何一处把这四个版本值同时汇总在一个对象上（
``Run``/``RunEvent``/``RiskIncident`` 都不携带完整四元组，见
``adapters.py`` 模块头「建议接线点」一节）——四元组字段目前默认全部
留空（``""``），等未来 Agent Version Registry（输入文档 §27）或调用方补齐。

``FailureSignal.signature()`` 严格按 ``batch3B-plan.md`` §6 3B4-2 的字面
定义实现——「signature（error 归一化 + 版本四元组）分组」：只由
``normalized_error`` 与四元组四个字段组成，**不**掺入 ``failure_class`` /
``source`` / ``tenant_id`` / ``run_id`` / ``occurred_at``。这是有意的收窄：

- 混入 ``run_id``/``occurred_at`` 会让每一次运行都自成一个分组，
  「聚类」这件事的意义就归零了——3B4-2 恰恰是要把不同 run 里反复出现的
  同一个错误聚到一起。
- 混入 ``failure_class`` 会让分类器改判（比如 3B4-2 的 LLM 辅助归类把某类
  错误的判定从 UNKNOWN 纠正成 TOOL_FAILURE）时，同一个错误的历史分组
  "改名"、断链——signature 应该只描述"这是同一个错误在同一套版本组合下
  发生"这一件事，分类结论是可以独立演进、不影响分组身份的另一件事。

若后续 3B4-2 发现需要更粗/更细的分组维度，在那个任务里扩展 signature 的
组成，不在本契约里预先扩大范围（YAGNI——3B4-2 尚未定稿聚类算法，提前加
维度只会锁死不成熟的假设）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Mapping

from agent.engine.contracts import ContractError
from agent.engine.failure.taxonomy import FailureClass


class FailureSource(str, Enum):
    """失败信号的四个统一采集来源（TASK 3B4-1 简报枚举原文）。

    每个成员对应仓库里一处真实存在的信号形态，取材位置见 ``adapters.py``：

    - ``RUN_ERROR``      —— ``app/domain/models.py`` ``Run.error`` 字段。
    - ``TOOL_BLOCKED``   —— ``execution/runner.py``/``workflow.py`` 里
      ``emit(db, "tool.blocked", {...})`` 的事件负载。
    - ``CRITIC_BLOCKED`` —— 同上，``emit(db, "critic.blocked", {...})``。
    - ``RISK_INCIDENT``  —— ``app/domain/models.py`` ``RiskIncident`` 行
      （``app/risk/engine.py`` 落库处）。
    """

    RUN_ERROR = "run_error"
    TOOL_BLOCKED = "tool_blocked"
    CRITIC_BLOCKED = "critic_blocked"
    RISK_INCIDENT = "risk_incident"


@dataclass(frozen=True)
class VersionQuadruple:
    """一次失败发生时刻的「这是哪一版 prompt/model/playbook/tool」快照。

    四个字段全部是自由格式字符串（标识符本身，或 ``id@version`` 这类
    调用方自选的编码），本契约不解释具体格式——与 ``change_gate.py`` 的
    ``ChangeDescriptor.target`` 同样的「引擎层不知道领域含义」原则。缺省值
    ``""`` 表示「这次失败与该维度无关，或调用方暂时拿不到这个信息」，两种
    情况在当前版本里不做区分（都是合法的"未知"，不是错误）。
    """

    prompt_version: str = ""
    model_version: str = ""
    playbook_version: str = ""
    tool_version: str = ""

    def as_tuple(self) -> tuple[str, str, str, str]:
        return (self.prompt_version, self.model_version,
                self.playbook_version, self.tool_version)


@dataclass(frozen=True)
class FailureSignal:
    """一条统一形态的失败信号——四个来源的适配函数（见 ``adapters.py``）
    的唯一输出类型，也是 ``sink.FailureSink.record()`` 的唯一输入类型。

    字段分组：

    - ``source``/``failure_class``：信号出身与（尽力而为的）分类结论，
      分类逻辑见 ``normalize.classify()``。
    - ``tenant_id``/``run_id``：主体标识——``run_id`` 在信号并非绑定单次
      运行时（比如某些 ``RISK_INCIDENT``）允许为空串，不是必须非空的键。
    - ``occurred_at``：信号发生时间，朴素 UTC ``datetime``（不带 tzinfo），
      与 ``app/domain/models.py`` 里 ``now() = datetime.utcnow()`` 的既有
      约定保持一致，避免同一进程里 aware/naive datetime 混用互相比较报错。
    - ``raw_error``/``normalized_error``：原始文本与归一化后文本
      （见 ``normalize.normalize_error()``）。两个都保留——``raw_error``
      供人工排障看原始上下文，``normalized_error`` 供 ``signature()`` 与
      3B4-2 聚类使用。
    - ``versions``：版本四元组，见 ``VersionQuadruple``。
    - ``detail``：来源特有的附加信息（比如 critic 的 confidence、
      risk incident 的 severity/action），不进入固定契约字段，避免契约
      随来源数量线性膨胀；3B4-3 的 Hard Example / Failure→Candidate 链路
      需要更多字段时从这里取，不需要改契约。
    """

    source: FailureSource
    failure_class: FailureClass
    tenant_id: str
    run_id: str
    occurred_at: datetime
    raw_error: str
    normalized_error: str
    versions: VersionQuadruple = field(default_factory=VersionQuadruple)
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.source, FailureSource):
            raise ContractError(f"unknown FailureSignal.source: {self.source!r}")
        if not isinstance(self.failure_class, FailureClass):
            raise ContractError(
                f"unknown FailureSignal.failure_class: {self.failure_class!r}")
        if not self.tenant_id:
            raise ContractError("FailureSignal.tenant_id must be non-empty")
        if not isinstance(self.occurred_at, datetime):
            raise ContractError(
                "FailureSignal.occurred_at must be a datetime instance, "
                f"got {type(self.occurred_at)!r}")
        if not isinstance(self.versions, VersionQuadruple):
            raise ContractError(
                "FailureSignal.versions must be a VersionQuadruple instance, "
                f"got {type(self.versions)!r}")

    def signature(self) -> str:
        """3B4-2 聚类分组键雏形：仅由 ``normalized_error`` + 版本四元组
        组成，理由见本模块头部文档。字符串形式（非哈希）：保留可读性，
        方便调试/日志直接肉眼比对分组是否合理；3B4-2 若需要更紧凑的键
        （比如落表当索引），在下游对这个字符串再做一次哈希即可，不需要
        本方法预先决定编码方式。
        """
        v = self.versions
        return (
            f"{self.normalized_error}"
            f"#prompt={v.prompt_version}"
            f"#model={v.model_version}"
            f"#playbook={v.playbook_version}"
            f"#tool={v.tool_version}"
        )
