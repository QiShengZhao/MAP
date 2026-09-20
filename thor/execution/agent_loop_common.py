"""两套 agent 工具循环（workflow.WorkflowEngine._run_agent 与
runner.Runner._agent_loop）之间可安全共享的纯函数。

背景（批次F wave-5 任务M）：workflow.py 的 _run_agent 自建了一套 LLM
工具循环，与 runner.py 的统一 Runner 循环重复，是第三套循环。理想方向
是 agent 节点直接复用 Runner 的循环类，但精读后判定不安全——
Runner._agent_loop 深度耦合 `Run` 领域模型（session_id 取 Message 历史、
MemoryService 检索、按 run_id 做 checkpoint/BudgetGuard）且在循环内自行
`await db.commit()`，假设独占 db session；workflow 的 db session 由
`_db_lock` 保护、被同一时刻并行执行的其他节点协程共享，把 Runner 整体接
进来会打破这个纪律。详见 workflow.py 里 `_run_agent_unified` 的说明。

本模块只装两条路径中都不碰 db/网络/self 状态、可以逐字节复用的纯计算部
分，避免同一段逻辑存在两份容易漂移的拷贝。当前只被
`WorkflowEngine._run_agent_unified`（旗标 WORKFLOW_AGENT_NODE_UNIFIED_
RUNNER 开启时）调用；workflow.py 原有的 `_run_agent` / 顶层
`_extract_json_object` 保持原实现不动，确保旗标关闭时的路径没有任何 diff。
"""
from __future__ import annotations

import json
import re

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```")


# LOOP_ENGINE_PARALLEL_TOOLS 白名单（批次F wave-7 任务Q 从 runner.py 挪来
# ——原定义／核对来源见下，未删改一字，只是搬家）：只有这些工具的
# handler 才允许在 asyncio.gather 里并发跑 tools.execute()。核对来源是
# agent/runtime/tools.py 里每个 @ToolRegistry.register 的 handler 实测：
# run_command/write_file/read_file/web_fetch/browser_visit/
# browser_screenshot 全部只经 SandboxManager 摸沙箱，从不碰 ctx.db、也不
# 调 ctx.emit。同文件里 save_artifact/memory_search/memory_write/
# memory_update/memory_forget 等都直接用 ctx.db 读写——SQLAlchemy
# AsyncSession 不支持并发使用，绝不能把它们放进这张表。新增工具默认不在
# 白名单里（安全侧兜底），要并行必须显式加进来并重新核对其 handler。
#
# 挪到这里的原因：runner.py::Runner._agent_loop 与 workflow.py::
# WorkflowEngine._run_agent_unified（旗标 WORKFLOW_AGENT_NODE_UNIFIED_
# RUNNER 开启时）都要做同一件事——判定"这轮 tool_calls 能否安全并发执
# 行"，判据必须是同一张表，否则两条路径谁改了白名单谁忘改另一边，会悄
# 悄产生"同一个工具在一条路径能并行、另一条路径不能"的行为分裂。
# runner.py 从这里 import 而不是本地定义（唯一改动），workflow.py 直接
# import 使用，不建第二份拷贝。
PARALLEL_SAFE_TOOLS = frozenset({
    "run_command", "write_file", "read_file",
    "web_fetch", "browser_visit", "browser_screenshot",
})


def extract_json_object(text: str):
    """把 LLM 文本解析为 JSON 对象：整体解析 → ```json 代码块 → 首尾花括号
    子串。逻辑与 workflow.py 模块级 `_extract_json_object` 逐字节等价
    （那个函数原样保留未删，供旗标关闭时的原路径继续使用；这里是同一份
    逻辑的独立拷贝，供 `_run_agent_unified` 调用，避免让共享模块反向依赖
    workflow.py）。"""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    m = _JSON_FENCE_RE.search(text)
    if m:
        try:
            parsed = json.loads(m.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e > s:
        try:
            parsed = json.loads(text[s:e + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def inject_skill_instructions(system: str, skills) -> str:
    """把 Skill ORM 对象列表拼进 system prompt 尾部。

    workflow._run_agent 与 runner.Runner._build_history 都用同一段
    `\\n\\n## Skill: {name}\\n{instructions}` 拼接格式——这里统一成一份
    实现，供 `_run_agent_unified` 调用。`skills` 只要求元素有 `.name` /
    `.instructions` 属性（domain.models.Skill 满足），不导入 ORM 类型以
    保持本模块零 db 依赖。
    """
    for skill in skills:
        system += f"\n\n## Skill: {skill.name}\n{skill.instructions}"
    return system
