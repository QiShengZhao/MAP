"""Error 归一化 + 关键词兜底的失败分类启发式。

归一化目标：同一个错误的不同实例（不同 run_id/时间戳/具体 id/网络地址等
易变片段）必须收敛到同一个 ``normalized_error`` 字符串，否则
``contracts.FailureSignal.signature()`` 分不出「这是同一类失败」，3B4-2
的聚类窄通路会退化成「每条信号自成一类」，聚类失去意义。

``classify()`` 是本任务范围内的**尽力而为兜底分类**，不是 3B4-2 承诺的
「LLM 辅助归类」本身（那是下一个任务，经 model_router 调用）——这里只用
关键词做一次朴素归类，不按来源猜默认类别（理由见 ``classify()`` 自身
docstring）。唯一的硬约束：**分类不出来必须显式落
``FailureClass.UNKNOWN``，不能不落、不能吞掉信号**（TASK 3B4-1 任务简报
「工程纪律」明确点名「判据静默做错事」是本仓库的复发缺陷模式，测试对此
钉死断言）。
"""
from __future__ import annotations

import re

from agent.engine.failure.contracts import FailureSource
from agent.engine.failure.taxonomy import FailureClass

# ------------------------------------------------------------ 归一化

# 顺序敏感：先处理更具体的模式（UUID/ISO 时间戳/kv 形式的 id/金额），
# 再处理宽泛的兜底模式（长十六进制串/长数字串），避免宽泛模式提前吃掉
# 本该被更精确模式识别的片段。
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?\b")
_KV_ID_RE = re.compile(
    r"\b(?:run|session|tenant|request|trace|incident|call|correlation)"
    r"[_-]?id[=:]\S+", re.IGNORECASE)
_ADDR_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")
_MONEY_RE = re.compile(r"\$\d+(?:\.\d+)?")
_LONG_HEX_RE = re.compile(r"\b[0-9a-fA-F]{12,}\b")
_LONG_NUM_RE = re.compile(r"\b\d{5,}\b")
_WS_RE = re.compile(r"\s+")

_PLACEHOLDER_ID = "<id>"
_PLACEHOLDER_TS = "<ts>"
_PLACEHOLDER_ADDR = "<addr>"
_PLACEHOLDER_AMOUNT = "<amount>"
_PLACEHOLDER_NUM = "<num>"


def normalize_error(text: str) -> str:
    """把一条原始错误/拦截原因文本归一化为「同错误同形态」的可比字符串。

    剥离的易变片段：UUID、ISO8601 时间戳、``xxx_id=...`` 形式的标识符、
    IPv4 地址（含端口）、``$`` 开头的金额、长十六进制串、长数字串。金额
    也算易变片段而非保留信号：同一类"预算超限"错误在不同实例上金额本来
    就会变（预算余量随时间推移），归一化的目标是让"这是同一类预算超限"
    可比，具体超了多少留在 ``FailureSignal.detail``/``raw_error`` 里，
    不进 signature。
    """
    if not text:
        return ""
    out = text
    out = _UUID_RE.sub(_PLACEHOLDER_ID, out)
    out = _ISO_TS_RE.sub(_PLACEHOLDER_TS, out)
    out = _KV_ID_RE.sub(_PLACEHOLDER_ID, out)
    out = _ADDR_RE.sub(_PLACEHOLDER_ADDR, out)
    out = _MONEY_RE.sub(_PLACEHOLDER_AMOUNT, out)
    out = _LONG_HEX_RE.sub(_PLACEHOLDER_ID, out)
    out = _LONG_NUM_RE.sub(_PLACEHOLDER_NUM, out)
    out = _WS_RE.sub(" ", out).strip().lower()
    return out


# ------------------------------------------------------------ 分类

# (FailureClass, 关键词元组) 有序表——先命中先得。关键词已按
# ``normalize_error`` 输出的小写形态书写（分类函数只喂归一化后的文本）。
_KEYWORD_RULES: tuple[tuple[FailureClass, tuple[str, ...]], ...] = (
    (FailureClass.COST_EXPLOSION,
     ("budget exceeded", "cost exceeded", "cost explosion",
      "quota exceeded", "token quota")),
    (FailureClass.LOOP,
     ("max_turns", "turn loop exceeded", "repeated action")),
    (FailureClass.TIMEOUT,
     ("timed out", "timeout", "deadline exceeded")),
    (FailureClass.HALLUCINATION,
     ("hallucinat",)),
    (FailureClass.RAG_FAILURE,
     ("retrieval", "embedding", "vector store", "vector index")),
    (FailureClass.MEMORY_FAILURE,
     ("memory",)),
    (FailureClass.PLANNING_FAILURE,
     ("planning", "plan step", "planner")),
    (FailureClass.WORKFLOW_FAILURE,
     ("workflow", "graph not fully executed", "graph execution")),
    (FailureClass.PROMPT_FAILURE,
     ("prompt",)),
    (FailureClass.MODEL_FAILURE,
     ("inference", "rate limit", "provider error", "connection refused",
      "model unavailable")),
    (FailureClass.TOOL_FAILURE,
     ("tool",)),
    (FailureClass.POLICY_FAILURE,
     ("guardrail", "policy", "blocked by", "objection",
      "not allowed", "denied")),
)


def classify(source: FailureSource, normalized_error: str) -> FailureClass:
    """关键词表命中优先；命中不了，**不论来源是什么**，一律落
    ``FailureClass.UNKNOWN``，不给任何来源发「默认类别」的通行证。

    ``source`` 目前只是保留位——本任务刻意不按来源猜一个「大概率正确」的
    默认类（比如「tool.blocked 大概率是 Policy Failure」）：那种猜测正是
    3B4-2「LLM 辅助归类」要做、且要花成本验证准确率的事，本任务不该在没
    有任何校验的情况下抢先把猜测写死进契约层——猜错了会在 3B4-2 之前就
    污染分组数据，且没人会去检查这条没有事实依据的默认值对不对。是否
    利用 ``source`` 做更细的规则，留给 3B4-2 决定；这里先诚实地承认「关键
    词没命中 = 不知道」。

    这是**尽力而为**的启发式，3B4-2 会用 LLM 辅助归类替换/纠偏这里的
    判断；本任务只保证「没有沉默」这一条硬约束，不保证分类精度。
    """
    # 当前实现不按 source 分支，见上；保留参数位是为了不在 3B4-2 真的
    # 需要按来源细分规则时改函数签名（那时调用方已经都在传 source 了）。
    for cls, keywords in _KEYWORD_RULES:
        if any(kw in normalized_error for kw in keywords):
            return cls
    return FailureClass.UNKNOWN
