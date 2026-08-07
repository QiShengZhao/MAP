"""agent —— 智能体独立业务模块（Agent Runtime Core）。

本包承载智能体的全部业务能力，独立自治、不融入总后端：

- runtime.agents : 智能体注册与加载（AgentRegistry）
- runtime.state  : 运行状态 / 检查点（RunState / Checkpoint）
- runtime.tools  : 工具注册表与执行上下文（ToolRegistry / ToolContext）
- memory         : 会话摘要与长期记忆（MemoryService）
- skills         : Skill 目录与安全导入（catalog / importer）

对外能力入口（backend 等调用方只从这里引用公开符号）：
    from agent import AgentRegistry, ToolRegistry, MemoryService, ...
"""

from agent.runtime.agents import AgentRegistry
from agent.runtime.state import (
    Checkpoint,
    StateService,
    load_checkpoint,
    save_checkpoint,
)
from agent.runtime.tools import ToolContext, ToolRegistry
from agent.memory.service import MemoryService
from agent.skills.catalog import CATALOG, get_catalog_skill
from agent.skills.importer import (
    ImportedSkill,
    SkillImportError,
    fetch_skill,
    parse_skill_markdown,
)

__all__ = [
    "AgentRegistry",
    "Checkpoint",
    "StateService",
    "load_checkpoint",
    "save_checkpoint",
    "ToolContext",
    "ToolRegistry",
    "MemoryService",
    "CATALOG",
    "get_catalog_skill",
    "ImportedSkill",
    "SkillImportError",
    "fetch_skill",
    "parse_skill_markdown",
]
