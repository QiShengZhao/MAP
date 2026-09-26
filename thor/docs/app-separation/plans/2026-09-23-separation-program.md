# Thor / Commerce 完全拆分实施程序

> 用户已批准 `../2026-09-23-thor-commerce-hard-split-design.md`，并要求在当前 `main` 执行全部迁移。本文件是跨子项目的依赖与验收索引；每个子项目在改代码前另有测试先行的细化计划。

## 依赖顺序

1. **Thor 根对话契约与构建**：修复 `ENV`/`THOR_AGENT_ENV` 错配、已注册应用选择、`application_id` 发送、等待/委派状态、前端静态输出路径；现有 `/v1/messages` 和 SSE 必须保持 fail closed。
2. **边界门禁与所有权清单**：AST import、Docker COPY、镜像内容、部署上游和 ORM metadata 均有可复现报告；严格模式直到零跨界才允许发布。
3. **双内核与独立 ORM**：`thor_platform` 按归属拆为 `thor/platform_core` 与 `MAPstore/core`；各自配置、DB/Redis、Base、观测组件不互相导入；所有服务按所有权改 import。
4. **Commerce 独立身份与网关**：新 Commerce 身份库、签发/撤销、用户/租户/角色迁移和新网关；四个 Commerce 服务及 Shopfront/ERP 只使用 Commerce 身份，不再通过 Thor 平台 API 验证用户。
5. **独立迁移与 Agent 接入**：拆除 Thor Alembic 对 Commerce ORM 的加载；新环境与历史环境各有可验证基线/升级路径；Thor Commerce pack 只用注册应用的版本化 Connector/API，不导入 `MAPstore`。
6. **部署、测试、切换与清理**：两套镜像不复制彼此源码；两套 Compose/K8s 独立启动；`backend/tests` 按归属迁入；后端/前端/浏览器/迁移/安全门禁通过后才切流。旧身份数据库与混合迁移历史不得在没有备份和受控保留期的情况下删除。

## 必须始终成立的发布门禁

- 不把目录搬动、类型检查或本地 pytest 等同于全栈已通。每个阶段记录命令、环境、退出码和未测部分。
- 每次代码、测试、构建、配置或部署变更均同步更新仓库根 `README.md`；提交前确认两者同处暂存区。
- 不用 shared package、跨应用 import、镜像 COPY、同一 JWT key/撤销库/数据库凭据作为最终兼容手段。
- 未取得真实目标环境的备份/恢复、身份数据核对与业务写入切换证据，不执行生产账号/数据库删除或宣称生产迁移完成。
- 任一失败门禁保持失败；不能降级为桩服务、隐式回退或仅记录 warning。

## 当前状态

子项目 1 的细化计划：`2026-09-23-thor-root-chat-plan.md`，已实现并本地验证大部分契约，但浏览器真实服务链路未验收。边界门禁 2a 计划：`2026-09-23-import-boundary-audit-plan.md`，Python 导入严格门禁仍失败；2b 计划：`2026-09-23-artifact-boundary-audit-plan.md`，Docker COPY/专属部署清单严格门禁仍失败。构建后镜像内容、ORM/迁移和前端跨应用源码扫描仍需各自计划与实现。本索引不能替代这些计划或其验收结果。
