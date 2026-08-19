"""平台通用工具（``agent/runtime/tools.py`` 12 个）的统一注册表契约声明。

这是双写迁移的**声明侧**：旧注册表继续跑生产，本文件把每个工具的
reversibility / 审批 / 幂等键**逐个显式**补齐——`agent/engine/registry.py`
的设计注记明确拒绝自动适配，因为 reversibility 恰恰是最不能猜的字段。

三条声明原则（写错一条，审批闸门就出洞）：

1. **审批只加严不放松**：旧表 ``high_risk=True`` 的工具这里必须
   ``ApprovalRule.mandatory()``；旧表不需审批的可以照旧，也可以提级。
   ``tests/test_unified_tool_registry.py`` 把这条固化为断言。
2. **沙箱内的动作按「可重置」记 reversible**：run_command / write_file
   作用在租户级隔离沙箱的 ``/workspace``，环境可整体重建。⚠️ 已知例外：
   run_command 可以 curl 外部世界——这条网络外溢由沙箱网络策略约束，
   不由本契约表达；若未来放开沙箱出网，此处必须升为 irreversible。
3. **判 irreversible 的口径**（dev/agent.md §4.1）：动作发出后**外部世界**
   是否已改变且不受你控制。deploy 可以再部署旧版本回退 → compensable
   而非 irreversible，补偿工具就是它自己（部署 previous_version）。

``input_schema`` 与旧表 ``schema["parameters"]`` **逐字段一致**——LLM 可见
面在切换时必须无感，一致性由测试守。
"""
from __future__ import annotations

from agent.engine.contracts import (ApprovalRule, Compensation, DomainPack,
                                  ToolSpec)

DOMAIN = "platform"

# 旧注册表名 → 统一注册表名。旧名是 LLM 与存量配置（allowed_tools 等）
# 正在使用的调用名，切流前的兼容映射靠这张表，不靠猜。
LEGACY_NAME_MAP = {
    "run_command": "platform.sandbox.run_command",
    "write_file": "platform.sandbox.write_file",
    "read_file": "platform.sandbox.read_file",
    "save_artifact": "platform.artifact.save",
    "memory_search": "platform.memory.search",
    "memory_write": "platform.memory.write",
    "memory_update": "platform.memory.update",
    "memory_forget": "platform.memory.forget",
    "web_fetch": "platform.web.fetch",
    "browser_visit": "platform.browser.visit",
    "browser_screenshot": "platform.browser.screenshot",
    "deploy_to_production": "platform.deploy.production",
    "trigger_workflow": "platform.workflow.trigger",
    "workflow_preview": "platform.workflow.preview",
}

_SCOPE_ENUM = {"type": "string",
               "enum": ["user", "workspace", "session", "run"]}


def build_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            name="platform.sandbox.run_command", version=1, domain=DOMAIN,
            description="Run a shell command inside the isolated sandbox. "
                        "CWD is /workspace.",
            input_schema={"type": "object", "properties": {
                "command": {"type": "string"},
                "timeout": {"type": "integer", "default": 120}},
                "required": ["command"]},
            output_schema={"type": "string"},
            # 旧表 high_risk=False；这里提到 medium：任意 shell 的破坏面
            # 大于单纯读写，但仍在沙箱边界内（见模块注记原则 2）。
            risk="medium", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.sandbox.write_file", version=1, domain=DOMAIN,
            description="Write a text file inside the sandbox /workspace.",
            input_schema={"type": "object", "properties": {
                "path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.sandbox.read_file", version=1, domain=DOMAIN,
            description="Read a text file from the sandbox /workspace.",
            input_schema={"type": "object", "properties": {
                "path": {"type": "string"}}, "required": ["path"]},
            output_schema={"type": "string"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.artifact.save", version=1, domain=DOMAIN,
            description="Persist a sandbox file as a downloadable artifact.",
            input_schema={"type": "object", "properties": {
                "path": {"type": "string"}, "name": {"type": "string"},
                "mime_type": {"type": "string",
                              "default": "application/octet-stream"}},
                "required": ["path", "name"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            # 产物记录在自家库里，可删——「数据库里改个数字，不是 irreversible」
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.memory.search", version=1, domain=DOMAIN,
            description="Search shared long-term memory visible to this "
                        "workspace/session.",
            input_schema={"type": "object", "properties": {
                "query": {"type": "string"},
                "scope": _SCOPE_ENUM,
                "limit": {"type": "integer", "default": 8}},
                "required": ["query"]},
            output_schema={"type": "array"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.memory.write", version=1, domain=DOMAIN,
            description="Write durable memory for future agent runs.",
            input_schema={"type": "object", "properties": {
                "scope": _SCOPE_ENUM,
                "kind": {"type": "string",
                         "enum": ["fact", "preference", "decision", "task",
                                  "summary", "note"]},
                "title": {"type": "string"},
                "content": {"type": "string"},
                "confidence": {"type": "number", "default": 0.6}},
                "required": ["scope", "kind", "title", "content"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.memory.update", version=1, domain=DOMAIN,
            description="Update a visible memory item by id.",
            input_schema={"type": "object", "properties": {
                "memory_id": {"type": "string"},
                "title": {"type": "string"},
                "content": {"type": "string"},
                "confidence": {"type": "number"},
                "pinned": {"type": "boolean"}},
                "required": ["memory_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.memory.forget", version=1, domain=DOMAIN,
            description="Soft-delete a visible memory item by id.",
            input_schema={"type": "object", "properties": {
                "memory_id": {"type": "string"}}, "required": ["memory_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",       # 软删，可恢复
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.web.fetch", version=1, domain=DOMAIN,
            description="Fetch a URL via sandbox and return text content.",
            input_schema={"type": "object", "properties": {
                "url": {"type": "string"}}, "required": ["url"]},
            output_schema={"type": "string"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",       # GET 只读
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.browser.visit", version=1, domain=DOMAIN,
            description="Open URL in headless browser, return rendered DOM "
                        "text.",
            input_schema={"type": "object", "properties": {
                "url": {"type": "string"}}, "required": ["url"]},
            output_schema={"type": "string"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.browser.screenshot", version=1, domain=DOMAIN,
            description="Screenshot a URL; saved to /workspace/artifacts "
                        "(auto-uploaded).",
            input_schema={"type": "object", "properties": {
                "url": {"type": "string"}, "name": {"type": "string"}},
                "required": ["url", "name"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.deploy.production", version=1, domain=DOMAIN,
            description="Deploy a service to production. HIGH RISK - "
                        "requires approval.",
            input_schema={"type": "object", "properties": {
                "service": {"type": "string"}, "version": {"type": "string"}},
                "required": ["service", "version"]},
            output_schema={"type": "object"},
            # 旧表 high_risk=True → 强制审批，不减弱。
            risk="high", approval=ApprovalRule.mandatory(),
            # 部署可以再部署旧版本回退，但流量已经打到过新版本——
            # 「有补偿动作但非完全还原」，正是 compensable 的定义。
            reversibility="compensable",
            compensation=Compensation(
                tool="platform.deploy.production",
                arg_mapping={"service": "$input.service",
                             "version": "$input.previous_version"}),
            idempotency_key="{run_id}:{service}:{version}"),
        ToolSpec(
            name="platform.workflow.trigger", version=1, domain=DOMAIN,
            description="Trigger a workflow run from inside an agent "
                        "(agent-as-orchestrator direction: an agent's tool "
                        "can itself be a graph). wait=False returns "
                        "immediately with the queued run id/status; "
                        "wait=True polls until the run reaches a terminal "
                        "state or a timeout, then returns the run's output "
                        "context. HIGH RISK - requires approval; preview "
                        "with workflow_preview first.",
            input_schema={"type": "object", "properties": {
                "workflow_id": {"type": "string"},
                "inputs": {"type": "object", "default": {}},
                "wait": {"type": "boolean", "default": False}},
                "required": ["workflow_id"]},
            output_schema={"type": "object"},
            # 旧表 high_risk=True → 强制审批，不减弱（同 deploy 一档）。
            risk="high", approval=ApprovalRule.mandatory(),
            # 判 irreversible 的口径（模块注记原则 3）：动作发出后外部世界
            # 是否已改变且不受你控制。触发一个 workflow run 会异步执行图里
            # 任意的 agent / tool / 嵌套 workflow 节点——这些节点各自的
            # reversibility 本工具完全不掌握，也没有一个通用的"撤销这次
            # workflow run"动作（不像 deploy 那样可以再部署回上一版本）。
            # 所以不能诚实地声明 compensable：没有唯一、通用的补偿工具能
            # 覆盖"图里发生了什么"。按「发起了一个不受本工具控制的过程」
            # 处理，判 irreversible，配合强制审批 + 只读 preview
            # （platform.workflow.preview）让人在批准前至少看到图结构与
            # 节点风险摘要。
            reversibility="irreversible",
            preview="platform.workflow.preview",
            idempotency_key="{run_id}:{tool_call_id}"),
        ToolSpec(
            name="platform.workflow.preview", version=1, domain=DOMAIN,
            description="Preview a workflow's graph structure and node "
                        "risk summary before triggering it. Read-only.",
            input_schema={"type": "object", "properties": {
                "workflow_id": {"type": "string"}},
                "required": ["workflow_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",       # 只读，无副作用
            idempotency_key="{run_id}:{tool_call_id}"),
    )


def build_pack() -> DomainPack:
    """平台工具是引擎自带的通用动作空间，没有信号与剧本。"""
    return DomainPack(name=DOMAIN, tools=build_tools(), signals=(),
                      playbooks=())
