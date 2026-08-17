"""Failure Taxonomy —— 输入文档 §29「自动发现」全 13 类失败分类的引擎级枚举。

见 ``docs/phase3/MAP Phase 3 · Agent Intelligence & Learning Platform.md`` §29
Failure Intelligence。该节分两段：

- 「必须建立」列出六个概念——Failure Taxonomy / Failure Cluster / Root Cause /
  Failure Signature / Regression Signature / Hard Example。本枚举是其中
  「Failure Taxonomy」的引擎级落地；「Failure Signature」对应
  ``contracts.FailureSignal.signature()``；「Hard Example」是 3B4-3 的后续
  任务（挂 Regression Dataset），本文件不涉及。
- 「自动发现」逐条列出以下 13 类具体失败——``FailureClass`` 的前 13 个成员
  与该清单逐一对应，成员声明顺序与原文顺序一致，方便对照复核（见每行行尾
  注释）。

新增的 ``UNKNOWN`` 不在原文 13 类之内，是本任务（3B4-1）的显式硬约束：
任何来源产出的信号，只要归一化/分类逻辑判不出它属于前 13 类中的哪一类，
必须落在 ``UNKNOWN``，不允许被适配器悄悄丢弃或省略字段。本仓库
「判据静默做错事」是记录在案的复发缺陷模式（见 3B2-1 背离监控同一防御
思路——样本不足要报「样本不足」而不是「无背离」），失败分类同理：分类
不出来不是「这条信号没有失败」，是「分类器暂时不知道属于哪一类」，
两者必须在数据里可区分，不能用「不落库」抹平差异。
"""
from __future__ import annotations

from enum import Enum


class FailureClass(str, Enum):
    """13 类失败（§29「自动发现」原文顺序）+ 1 个显式兜底类。"""

    PROMPT_FAILURE = "prompt_failure"          # §29: Prompt Failure
    TOOL_FAILURE = "tool_failure"              # §29: Tool Failure
    MODEL_FAILURE = "model_failure"            # §29: Model Failure
    RAG_FAILURE = "rag_failure"                # §29: RAG Failure
    MEMORY_FAILURE = "memory_failure"          # §29: Memory Failure
    PLANNING_FAILURE = "planning_failure"      # §29: Planning Failure
    WORKFLOW_FAILURE = "workflow_failure"      # §29: Workflow Failure
    TIMEOUT = "timeout"                        # §29: Timeout
    COST_EXPLOSION = "cost_explosion"          # §29: Cost Explosion
    LOOP = "loop"                              # §29: Loop
    HALLUCINATION = "hallucination"            # §29: Hallucination
    POLICY_FAILURE = "policy_failure"          # §29: Policy Failure
    BUSINESS_FAILURE = "business_failure"      # §29: Business Failure

    UNKNOWN = "unknown"                        # 不在 §29 内：显式兜底，绝不静默丢弃


# §29「自动发现」原文 13 类的顺序快照，供测试硬编码逐一核对
# （见 tests/test_engine_failure_taxonomy.py），不因枚举实现细节改动
# （比如未来重排成员声明顺序）而失去和原文的可追溯锚点。
TAXONOMY_13: tuple[FailureClass, ...] = (
    FailureClass.PROMPT_FAILURE,
    FailureClass.TOOL_FAILURE,
    FailureClass.MODEL_FAILURE,
    FailureClass.RAG_FAILURE,
    FailureClass.MEMORY_FAILURE,
    FailureClass.PLANNING_FAILURE,
    FailureClass.WORKFLOW_FAILURE,
    FailureClass.TIMEOUT,
    FailureClass.COST_EXPLOSION,
    FailureClass.LOOP,
    FailureClass.HALLUCINATION,
    FailureClass.POLICY_FAILURE,
    FailureClass.BUSINESS_FAILURE,
)
