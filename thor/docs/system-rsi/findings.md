# 文档依据与设计决策

## 用户明确方向

1. 仅讨论 Thor；Thor 是数据中台驱动的 Agent 本体。
2. 任意应用通过注册接入其能力边界。
3. Thor 按需创建 Agent 并组织群聊协作。
4. Agent 与 Workflow 支持多级组合调用。
5. 将多级拓扑、执行结果和反馈变成可更新的长期经验，而非仅保存对话上下文。
6. RSI 面向执行、组织与改进过程整个体系。
7. 交付开发文档，必须承接已有前端原型；用户明确不需要重新制作原型，并确认原型就是 `thor/webfront`。
8. 不按用户等级或熟练度划分产品；Thor 是统一交互主体，各视图围绕同一工作上下文，权限只约束实际资源与动作。

## 源码依据

- `control_plane` 已有 Application、Capability、Connector、Binding 契约和 Runner 适配。
- `runtime/agents.py` 已有 handoff 和 agent-as-tool；`execution/runner.py` 子 Agent 为父 Run 内循环。
- `execution/workflow.py` 已有 Agent 节点、子工作流和部分循环复用；不能等同于统一生命周期。
- `memory/service.py` 以文本条目为主；SemanticaContextStrategy 将先例转为上下文文本。
- `intelligence/trajectory_archive.py` 以单 Run 步骤归档为主。
- `engine/rsi/workflow_path.py` 明确禁止 apply；experiment adapter 仅到草稿。
- `webfront/apps/client` 当前入口是 chat、memory、skills、usage。
- `webfront/apps/agent-console` 当前入口是 applications、data-sources、connectors、bindings、policies、health、audit；部分服务可返回 unavailable。
- `webfront/apps/console` 是现有平台管理入口，不因本次设计而搬迁或扩展其他应用业务。
- console 内保留 WorkflowEditorPage、WorkflowRunsPage、RsiPage、EvalPage、WorkflowGovernancePage 源码，但当前 App 未挂载它们；navigation 明确 Agent 工作台与平台管理边界。
- client 对话为单 Run 订阅，历史恢复仅保留 user/assistant；SidePanel 审批仅为提示；拓扑、成员、方法版本与结果证据需要增量接线。
- agent-console 当前仅 Router 壳层与 cookie 请求；旧 console 组件依赖 AuthProvider/Query/admin API，迁用前必须处理权限和 Provider 差异。

## 设计默认（非用户逐项批准）

- 人类协作群和后台工作组共用 Room 模型，由 ACL 区分。
- Agent/Workflow 保留各自执行器，以 Invocation 连接。
- 前端视觉和页面组织以用户确认的 `thor/webfront` 为准；保留 client 已有响应式分支，不另造移动产品，不将构建产物或未挂载源文件宣称为已可用入口。
- Workflow/拓扑修改维持结构级治理；现有禁改边界不放宽。

## 校验边界

本次为设计文档编写，不运行完整后端、前端构建或生产验证。后续校验结果写入 progress.md。

## 前端标准化方向确认与追加依据

- 用户同意任务工作台、按需协作、成果验收的方向，以及优先标准化主对话页和记忆页；具体规格尚需审阅。
- shared userApi 已声明 getRun、cancelRun、listArtifacts、listApprovals，以及文本记忆 list/create/update/delete；SDK 声明不证明真实服务可用。
- decideApproval 当前放在 adminApi；这是 SDK 分组，不是产品用户类别。具体审批操作须核验服务端对当前主体的授权，不以按钮或分组名作权限判断。
- Composer 当前发送后立即清空草稿；标准化规格要求失败可恢复、结果不确定时避免无幂等依据的自动重发。
- 现有语义 tokens、client porcelain preset、console 覆盖与 agent-console 独立 CSS 并存；第一批仅收敛 client 及其使用的共用组件，不统一改造全部应用。
- @thor/client 当前有 typecheck/build，没有独立 test script；实施时需补测试入口，不能预填不存在的测试命令。

## 用户反馈后的设计修正

- 撤回此前按人群拆分简化体验和完整治理体验的假设；相关总纲、页面映射、路线与 V1 规格同步修正。
- 执行细节按需展开不等于按使用者划分版本；同一主体可查看其授权范围内的任意细节。
- 不由统一体验推导必须立即合并三个前端应用，也不取消现有鉴权；以稳定任务/资源引用贯通上下文。
- 新增跨视图关联、记忆跨任务来源、成员直接回应和不抢焦点等规格及验收，尚未实施。

## Skill / MCP / Harness 讨论依据（2026-09-20）

- 用户指定参考项目为 `https://github.com/deepseek-ai/deepseek-harness.git`，并同意将讨论融入现有文档；不代表已授权替换 Thor 运行时。
- Thor `skills/importer.py` 获取单个 Markdown；`api/routes_skill.py` 预览与导入各自重新抓取。当前 Skill 模型未保存完整包/资源依赖和来源摘要。
- `execution/runner.py::_build_history` 将租户全部启用 Skill 的正文加入系统提示；`domain/version_models.py` 的 SkillVersion 保存编辑前快照，不是执行时依赖锁。
- `llm_runtime/mcp_client.py` 已支持 HTTP 工具发现/调用、命名空间和部分服务账户凭据处理；该层发现以租户为范围，调用结果优先文本化。不能由此推断其他执行层完全没有权限检查。
- 现有 SkillsPage 展示目录/已安装项，McpPage 有配置与测试源码；源码存在不等于当前路由已挂载或接口已运行验证。
- 官方资料（只作研究数据）：[架构](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md)、[Skill 注册](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/skills.md)、[Skill 加载](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/skill/tool-skill/README.md)、[MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)、[安全说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/SAFETY.md)。前一轮已读取这些官方资料，内容随主分支更新。
- 可借鉴 Provider/Registry/Consumer、渐进加载、作用域和连接生命周期；Skill 正文未版本化、MCP 部分扩展未支持，以及开发预览/安全审计限制，不应当作 Thor 已具备生产能力的依据。
- 设计方向：原生增强 Thor 的接入层，外部 Harness 仅作为未来可选的受控执行后端；Skill 不是权限凭证，MCP 不是统一任务状态机，历史证据不得由 RSI 覆盖。

## M2 W2W durable wait 实现审计（2026-09-21）

- 当前 `_run_workflow_node` 每两秒刷新子 WorkflowRun，父 Worker 在整个同步子流程期间不释放并发槽位。
- 0212 outbox 对本地执行只有 `(tenant, kind, execution_id)` 唯一性，不能表达同一父 WorkflowRun 的多次恢复派发；Redis marker 也只含 run_id。
- WorkflowNodeRun/WorkflowRun 状态字段可承载 `waiting`/`waiting_children`，但引擎当前会把等待异常当失败，Worker 也只确认 completed/failed/paused/cancelled。
- 子 WorkflowRun、Invocation 和首次 outbox 已同事务创建；因此 wait 应进入这笔子事务，而不是在父流程轮询侧另补易丢记录。
- 最小改造路径是数据库 wait 事实 + 控制流挂起 + generation-aware 复用现有 outbox/queue；另建编排服务会复制现有 WorkflowRun 状态权威。
