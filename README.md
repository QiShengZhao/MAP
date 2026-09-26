# MAP

MAP 是包含 Thor 与 Commerce 两个产品的 monorepo：Thor 提供数据中台与 AI Agent 能力，Commerce 提供多商户跨境电商能力。两者正在按[已批准的完全拆分设计](thor/docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md)迁移；当前仍共享 `thor_platform` 运行内核、身份和部分部署链路，不能视为已经独立运行或上线。业务数据库正在按所有者拆分，但现有 ORM/迁移历史仍有混合依赖。

## 应用与边界

| 应用 | 目录 | 职责 |
| --- | --- | --- |
| Thor | `thor/`、`thor_platform/` | Platform API、数据治理、AI Agent、通用运行时与迁移 |
| Commerce | `MAPstore/` | 商品目录、订单、支付、履约、客服、商家 ERP 与买家 Shopfront |

Commerce 的四个服务各自拥有数据库；跨服务访问只能通过已认证的 HTTP RPC 或 outbox。ERP 是桌面 Web 产品；买家 Shopfront 支持桌面和移动浏览器，ERP 中的移动预览仅代表买家商城。

## 目录

```text
thor/                 Thor 平台、Agent、迁移与部署定义
thor_platform/        Thor 与 Commerce 共用的平台运行时
MAPstore/             Commerce 服务、前端、领域模型、部署定义
docker-compose.yml    完整开发栈
docker-compose.thor.yml
docker-compose.shop.yml
```

具体运行说明分别见 [Thor README](thor/README.md) 与 [Commerce README](MAPstore/README.md)。

## 当前开发状态

Commerce 2026-09-22 修复：买家结算原样回传服务端 `quote_snapshot`，下单参数采用必填快照类型；平台商城管理恢复 `/v1/platform/*` 鉴权代理，业务操作仍通过 HTTP 交给 Catalog/Order/ERP 数据所有者。支付通道审计恢复写入 ERP，保留请求追踪并避免修改调用者元数据。缺失或变更报价、费用不完整时仍拒绝下单。部署配置补全身份入口和 Catalog 路由；前端测试不再依赖机器上的临时依赖目录。最新命令、结果和未验证边界统一记录于 [本轮验证记录](docs/verification/commerce-20260922/README.md)，不代表已生产上线。

最新进度：A2A 已完成 Task 1–12 的本地实现与发布门禁验收。Task 5–10 依次落地 run→run wait/result/timeout、原子 child 创建、隔离 child 执行、父原 tool batch 恢复、完整派发代数，以及持久取消/恢复扫描；Task 11 已用真实 outbox→Redis Stream→Worker→Runner 链验证 root→child→grandchild、marker 丢失重发、child 完成后漏唤醒、系统恢复和终态重投，父 Run 最终完成且没有重复 Message、事件、模型调用或记忆副作用。Task 12 在一次性本机 PostgreSQL 15 上完成 T17 全链升级、备份/恢复、固定版本往返和 0214 fail-closed 场景，并修复 0196 在当前元数据 bootstrap 下盲删不存在约束导致事务中毒的问题；这仍不是生产部署或上线声明。下方较早任务时点的未接线描述仅保留为阶段证据。

Thor 已完成 M0 调用身份账本、M2 的 Workflow→Workflow 持久派发与等待/结果恢复切片，以及 A2A 持久委派计划 Task 1–12。0214 为 `Run` 增加委派模式、输入/输出载荷与派发代数，`waiting_children` 进入 Run 状态机和并发配额统计；schema-4 checkpoint 保存原 assistant 消息、完整有序 tool batch、cursor、结果、evidence 与完成回执，并以 CAS 和提交后发布避免 stale writer 覆盖。`ask_agent_*` 已通过真实本地派发链完成多级委派与原批次恢复；`transfer_to_*` 仍保持同一 Run，Agent→Workflow、Workflow Agent 节点与 W2W 兼容回归通过。PostgreSQL T17 的 48 项检查已在临时本机实例通过，静态迁移图为单 head 0214/206 个 revision；A2W/W2A、根预算、稳定公共 Workflow 输出契约、经历记忆、动态团队、前端拓扑和 RSI 发布仍待完成，也没有生产部署声明。详细边界与验证证据见 [Thor README](thor/README.md) 和 [System RSI 路线](thor/docs/system-rsi/delivery-roadmap.md)。

Task 2 本次收尾验证：checkpoint/Runner 聚焦套件 101 passed，Runner/S3 邻接回归 32 passed，均只有既有依赖弃用警告。`commit=False` 回滚不再推进调用方 checkpoint，direct save/load 会拒绝批次 turn 漂移，Runner 以已发布 checkpoint 版本拒绝逆序或冲突 publication；这是本地测试证据，不代表完整 A2A 运行时或生产部署。

Task 3 已将 HTTP `/v1/messages` 与 WebSocket `message.create` 收敛到同一个根执行创建服务：两条入口先通过 AGENT_CONTROL 逻辑库按调用者租户与 `settings.THOR_AGENT_ENV`（`sim`/`prod`，不同于服务运行模式 `settings.ENV`）精确解析控制面应用注册，仅允许 `active` 应用，并拒绝复用其他成员的 Session；根 ExecutionInvocation 也记录相同应用环境。Agent 定义按 tenant/application 选择，Runner 执行使用同一应用作用域，避免同名 Agent 串用。校验通过后，在一次平台数据库事务中原子创建 interactive Run、不可变根 ExecutionInvocation 与输入 Message，提交成功后才按精确 workspace/application 身份入队。未注册、跨租户、错环境、inactive 或 retired 应用统一 fail closed，且不会泄露目标是否存在。该实现已完成分库测试夹具与本地定向验证，但不代表生产分库、A2A durable delegation runtime 已完成验证或部署；历史缺少 Invocation 的 Run 也不会在本任务中修复。

聊天客户端可通过已认证的 `GET /v1/applications` 取得当前租户、`THOR_AGENT_ENV` 下的 active 应用 `{application_id,name}` 列表；该接口不接受浏览器提供的 tenant/env，控制面不可用时返回 503，不把故障伪装成空列表。聊天页现在选择已注册应用、提交 `application_id`，并在应用或工作区变化时清除旧 Session/Run；加载失败或无 active 应用时禁止发送。此处仅解决根对话应用身份契约，不代表完整端到端联通或全仓拆分完成。

`GET /v1/workspaces/{workspace_id}/sessions` 的每个会话 DTO 现包含 `application_id`，用于客户端按应用隔离历史会话。Thor 前端共享 API 类型要求 `sendMessage` 提交 `application_id`；聊天页按当前应用过滤会话列表，不会把旧应用 Session 用于新应用。

Thor client/console 的 Vite 构建目标已改为 `thor/platform/static/desktop` 与 `thor/platform/static/admin`，与平台实际静态服务目录一致，不再输出到旧 `backend/app/static` 路径。
Thor 的静态指纹脚本现只处理 `thor/platform/static`，不再导入旧 `app.platform_services` 或修改 Commerce 静态目录。
平台现对 `/desktop/{rest}` 提供与 `/admin/{rest}` 同等的 SPA 深链回退及 HEAD/实际静态文件服务；本地测试验证 `/desktop/login` 刷新不再 404。

Thor 平台 API、Agent API 与 Worker 在启动前校验 `THOR_AGENT_ENV` 只能是 `sim`/`prod`，且 `ENV=production` 时必须为 `prod`。生产环境样例、Thor Compose 的三类运行进程和 Thor K8s API/Worker 均显式传递该值；配置不一致会拒绝启动，不能静默使用默认 `sim` 查询生产应用。此项只修复环境一致性，不代表生产部署已验证。
Thor 生产 K8s 清单的 API、Worker、Scheduler、沙箱清理和监控进程入口已由旧 `app.*`/`agent.*` 路径改为实际 `thor.*` 模块；使用 K8s 清单中定义的 `thor` ServiceAccount。本机混合 `k8s-local.yaml` 仍包含旧单镜像及 Commerce 服务，尚未成为独立 Thor 部署清单。
Thor 平台镜像的 `PYTHONPATH` 改为仅 `/srv`；原 `/srv/thor:/srv` 会让 `import platform` 误加载 Thor 包而遮蔽 Python 标准库。该镜像仍使用跨应用 `COPY`，尚不满足独立镜像门禁。

Thor client 注册页保留邮箱验证码流程：使用现有 `/v1/auth/email-code` 发码，注册提交需传入验证码；没有放宽后端 OTP 契约。

聊天 SSE 订阅器现显式监听 `agent.delegation.created/waiting/resumed/result`；聊天页以 child Run + wait ID 关联并按序列号去重，`waiting_children` 保持非终态且可取消；子结果事件不会被当成父 Run 完成。此处只是状态展示，团队拓扑图仍未实现。

拆分门禁的只读 Python AST 导入审计：`.venv/bin/python scripts/check_application_imports.py --root .` 输出 JSON 基线；加 `--strict` 后任一 Thor/Commerce 跨应用或根级 `thor_platform` 导入会返回非零。它覆盖普通导入、`__import__`、`importlib.import_module` 及 `from importlib import import_module` 的字面目标（含别名）；动态构造的模块名仍需另审。目前严格模式预期失败，不能作为已拆分完成的证据；ORM 和镜像内容仍需独立门禁。
2026-09-23 的首次 AST 基线为 **788 条导入位置**（Commerce→Thor 141、Commerce→`thor_platform` 255、Thor→Commerce 52、Thor→`thor_platform` 340）；这不是涉及文件数，也不是 CI 已放行。脚本只审计 Python 直接/字面动态导入。

Docker 与部署边界可用 `.venv/bin/python scripts/check_application_artifacts.py --root .` 审计；`--strict` 将在 `COPY . .`、跨应用源码复制（包括 JSON 数组格式 `COPY`）或 Thor/Shop 专属 Compose/K8s 引用对方源码/上游时失败。它仍不能替代构建后镜像内容和真实运行时独立性检验。
2026-09-23 的该门禁基线为 **82 条引用**（跨应用 COPY 71、广域 COPY 1、部署跨引用 10），严格模式退出码 1；不能据此声称两套镜像可独立构建。

前端路由烟测按应用分开：在 `thor/webfront` 与 `MAPstore/webfront` 各自运行 `npm run route-smoke`，Thor 只检查 Console 导航，Commerce 只检查桌面 ERP 导航；Thor 脚本不再导入 Commerce 前端源码。Commerce 的分组路由 `apiMethods` 已按实际页面调用填写至少一个方法，烟测还验证所列名称存在于 `erpApi`；这只是导航元数据门禁，不代表浏览器或服务端 API 验收。
Commerce 旧 ERP 导航契约脚本也不再读取 Thor Console 源码，其工作区计数与现有 12 条 ERP 主路由一致；跨应用前端源码耦合仍需更广的扫描审计。

Commerce ERP 服务现在有自有的 `/erp/` SPA 页面路由（含深链、GET/HEAD 和同目录静态资产）；未知资产与越界路径返回 404。`shop_erp` 镜像阶段显式复制 `MAPstore/static/erp`，并在构建时要求非空 `index.html`；但尚未执行真实镜像构建。Thor 公网路由仍保留，Commerce 网关切换仍需独立验收。
Commerce 新增自有 `MAPstore/gateway` HTTP 网关与独立 Dockerfile，只代理公开 Shop/ERP/Support/Commerce 身份路径到对应 Commerce 服务，不复制 Thor 源码；未配置 `COMMERCE_IDENTITY_URL` 时认证路径返回 503，`/internal/*` 与未纳入的 `/v1/platform/*` 不暴露。`/readyz` 必须在五个已配置 Commerce 上游的 `/readyz` 全部返回 200 后才通过。`docker-compose.shop.yml` 中仅以 `separation-preview` profile、宿主 `127.0.0.1:8001` 提供预览，默认公网 `api` 仍是旧 Thor 平台进程，不能切流或称为身份独立。网关定向请求测试通过；Docker 守护进程未运行，镜像构建、真实上游和浏览器验收尚未完成。
Commerce Support schema 专属发布器已由 `thor/scripts` 迁至 `MAPstore/services/shop_support/schema_release.py`，Shop Compose 以 `python -m MAPstore.services.shop_support.schema_release apply-and-verify` 调用；`shop_support` 镜像不再从 Thor 复制该脚本。原有仅接受专属 `SUPPORT_DATABASE_ADMIN_URL`、核对 PostgreSQL/安全角色、加锁并验证 schema 的逻辑保持不变。这只完成发布入口所有权，Support ORM 仍引用根级 `thor_platform.db_base`，历史 bootstrap/镜像仍有跨应用依赖；未做真实数据库发布或镜像构建。

Commerce Order/ERP 专属 schema 发布器和 Catalog/Order/ERP 产品类型增量发布器现位于 `MAPstore/scripts/`，其显式表级 RLS 守卫位于 `MAPstore/core/owned_schema.py`。全栈/Shop Compose 与 Shop K8s 的 Order/ERP 发布 Job 使用 `python -m MAPstore.scripts.commerce_schema_release apply-and-verify`；Order 发布镜像从 Commerce 路径复制发布器和 RLS 守卫，不再复制原 `thor/scripts/commerce_schema_release.py` 或 Thor RLS 守卫。既有专属管理 URL、拒绝共享库回退、限定表和安全角色的检查保持不变；发布器仍依赖根级 `thor_platform` 的 Base/绑定，故尚非独立运行内核，也未执行真实 PostgreSQL 发布或镜像构建。Thor 历史拆库工具仍保留自己的 RLS 实现。

Commerce ERP→Order 售后高风险内部调用的 HMAC 签名与验证归 `MAPstore/runtime/internal_service_auth.py`，专属凭据解析归 `MAPstore/core/after_sales_security.py`。签名只接受独立的 `COMMERCE_AFTER_SALES_HMAC_KEY`（至少 32 字节且不得等于旧 `INTERNAL_TOKEN`），Order 的跨副本 nonce 去重只接受 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL`，不回退共享 `REDIS_URL`，也拒绝指向同一 Redis 主机/端口/逻辑 DB 的配置；缺失配置或存储故障 fail closed。ERP 直接退款 RPC 另要求签名中绑定操作人、卖家租户、订单路径和退款金额，旧内部令牌单独不能发起退款。两套 Compose 与 Shop K8s 已给 ERP/Order 接入对应变量。旧路由仍要求共享 `X-Internal-Token`，人类身份/JWT/其他内部 RPC 仍依赖 Thor，因此不代表服务身份或整个 Commerce 已独立。未验证真实独立 Redis 集群与镜像，也不能仅凭 URL 不同证明生产 Redis ACL 已隔离。

退款税务台账手工 CLI 已从 Thor 移至 `MAPstore.scripts.refund_tax_ledger`，Order 镜像包含其源码，但默认服务不会执行。仅从独立的 `COMMERCE_REFUND_LEDGER_DATABASE_URL` 以只读事务查询 Order 物理库；缺失、与 Order 运行账号相同、或落到平台物理库时拒绝运行。按国家汇总时混合币种会拒绝输出，`--json` 可保留逐单凭据；历史退款无税额记录时不会推算补录。尚未在真实 PostgreSQL 上验证只读角色/ACL 或生成生产台账，整个应用拆分仍未完成。

Catalog 的 AI 爬虫识别和请求中间件已由 `MAPstore/services/shop_catalog/ai_crawler.py` 自有实现；SEO 与服务入口均不再导入 Thor 的同名模块，Commerce 镜像清单也不再复制它。可选 GA4 服务端事件只从 Commerce 进程环境读取 `GA_MEASUREMENT_ID`/`GA_API_SECRET`，缺失时不发事件。Thor 保留自己的中间件；这只是 Catalog 源码归属切片，其他共享运行内核和身份依赖仍未拆除。

Commerce 独立身份的令牌底座位于 `MAPstore/identity/tokens.py`：只接受独立 `COMMERCE_JWT_KEYS`/`COMMERCE_JWT_ACTIVE_KID`，令牌必须有固定 Commerce issuer 与精确 audience，拒绝旧 Thor JWT；空值或与当前可见 Thor 密钥重用会拒绝签发/验签。它尚未接入 Shop 登录、`MAPstore/runtime/auth.py`、独立身份库、撤销存储或默认网关，不能据此认为身份已经拆开或现有 Commerce 请求已改用新令牌。

Commerce Catalog/Order/Support/ERP 四个逻辑库名常量现归 `MAPstore/core/db_bindings.py`；Commerce 服务中仅导入这些常量的 57 处引用已从混合 `thor_platform.db_bindings` 切走，服务镜像清单包含新模块。它们仍只是传给现有共享数据库路由的相同字符串，混合 `TABLE_DB`/`tables_of`、共享 `Base.metadata`、实际库凭据及独立迁移基线尚未拆除。
Commerce Catalog 的社交分享 UA 检测已从 `thor/platform/infra` 移至 `MAPstore/services/shop_catalog/social_crawler.py`，Commerce 镜像不再复制 Thor 中该纯函数文件。`MAPstore/static/robots.txt` 由 Catalog 的 GET/HEAD `/robots.txt` 提供，并由 Commerce 预览网关转发、Catalog 镜像显式复制；Thor 原有 robots 文件保留给尚未切换的旧入口。旧 SEO 测试的失效 `backend/app/static` 路径已改指向 Commerce 资产；这不代表公网入口切换或 Shop/Thor 静态域名已独立验收。
Shop 部署契约测试现读取 `MAPstore/deploy/k8s-shop*.yaml`，按当前 `shop-*` 镜像名检查四服务分离；前端密钥扫描继续覆盖 Commerce 前端源码和静态产物，仅排除 Vite 不打包的 `shopfront/acceptance` Python 验收工具。Order 实际处理的四类 Stripe webhook 事件已在 [Commerce README](MAPstore/README.md) 列明，配置是否生效仍需真实环境核对。
本地 `npm run build:erp` 已更新该静态目录，构建后 Commerce ERP 服务/独立边界测试为 7 passed；Vite 报告未来 native config loader 对 `__dirname` 的兼容警告，未阻断本次构建。

本轮本地合并定向回归为 71 passed（3597 条既有/依赖弃用警告）；Thor 前端 typecheck、聊天契约与路由烟测通过。上述不覆盖真实数据库/Redis、浏览器链路、镜像独立构建或生产切流；AST/镜像严格边界门禁仍失败。

Task 4 已把 Agent Run 的持久派发生产与恢复基础接入 `ExecutionDispatchOutbox`：`enqueue_run` 在调用者事务中验证 tenant、Run、Invocation、application 与 tenant-scoped Run→Session workspace，并严格区分 generation-0 首次派发、generation-0 显式手工恢复和正代数 `waiting_children` 系统恢复；outbox 不复制 workspace 或 manual-resume 列。relay 领取 Run intent 时重新解析并核对 Session workspace/application，把完整身份和推导出的恢复模式传入队列；Redis marker 由 kind、execution ID、generation 与恢复模式共同区分。丢投补偿只重置仍处于精确可投递状态且 marker 已丢失的 Run intent，拒绝终态、paused、awaiting-approval、旧代及 superseded intent。旧 `recover_unqueued_runs` 只兼容没有任何 outbox 的历史 queued Run，并在 workspace/application 缺失或不匹配时 fail closed；paused Run 手工恢复会在同一事务中把 Run 转回 queued，并把唯一 generation-0 durable intent 原子转换或创建为 `manual_resume=true`，提交后再 best-effort relay，因此 Redis 故障不会退回 initial 模式。Worker 在执行 Run 消息前还会以当前 Run/Session/Invocation/outbox 事实校验 generation 与恢复模式；遗留在 Redis/Pending Entry List 中、已被 manual intent 取代的 initial 消息或落后于 Run 当前代数的消息只会按 stale 确认，不会再次调用 Runner；同代 running 消息仍可用于 Worker 崩溃后的 PEL 接管。这些是本地实现与测试结果，不表示 child Run/wait、完整 A2A 生命周期或生产部署已经完成。

Task 4 可靠性补充：新建 HTTP/WebSocket root Run 现在将 Run、Invocation、Message 和 generation-0 outbox 在同一事务提交，提交后的 relay 失败保留可重试 intent 并正常返回创建结果。Run 投递重试耗尽时，匹配租户、调用身份、应用、当前代数与等待状态的执行以 `dispatch_dead` 失败结束，并在同一事务写入脱敏的唯一 `run.failed` 事件；scheduler 也处理历史 dead intent，且先在 SQL 排除 outbox-backed Run 再限制 legacy 扫描批次。WebSocket 与 SSE 在 Pub/Sub 空窗时会按租户补查数据库终态事件，避免订阅建立竞态或 Redis 故障令客户端永久等待。Worker 续租失败或异常会取消当前执行并保留未确认消息；Run 的每次提交和 ACK 前都以当前锁 token 续租校验，失去所有权后回滚未提交状态。Runner 事件先作为 RunEvent 随业务事务提交，只有带锁提交成功后才 best-effort 发布 Redis/Kafka，避免回滚事务产生“幽灵完成”通知。队列完成操作仅删除属于当前 entry 的 marker，保留新补投消息的 marker。上述保障仍是可恢复的至少一次投递，不承诺外部工具副作用恰好执行一次。

Task 5 已在既有 `ExecutionWait` 协议上增加独立的 run→run 等待代数。创建 wait 会按 tenant+ID 从数据库重新解析父子 Run 与双方 Invocation，拒绝不存在的对象、非 Agent 目标、跨 Session/User/Application、非 delegation 模式、错误 root/parent/callsite 和非正恢复代数；幂等重试保持首次 deadline。子 Run 的 completed/failed/cancelled 结果被规范为稳定 schema-1 公共载荷，额外 trace/stack 字段不会进入父结果，首次结算不可覆盖；精确处于 `waiting_children` 且代数相同的父 Run 只获得一个 durable resume outbox。超时记录为 wait `ready` + `timed_out`，返回提交后取消信号但不伪造 child Run 终态或输出。该服务不提交调用者事务，PostgreSQL 路径统一先锁父 Run、再按 ID 锁 wait；Task 6–8 已将其接入 delegation 创建、child 终态和父批次恢复。

Task 6 新增 `AgentDelegationService`，把一次 `ask_agent_*` 的 child Run、不可变 child Invocation、run→run wait、generation-0 dispatch outbox、父 schema-4 pending batch、父正恢复代数和 `waiting_children` 状态放入同一提交。服务锁定 tenant-scoped parent Run，校验 Session/workspace/user/application、父 Invocation 完整谱系、当前 caller 和精确 target 授权；target 必须启用、`as_tool` 且确实在本轮 Agent Registry 暴露集合，未知名称不会 fallback 到默认 Agent。Invocation 深度迭代校验唯一根、缺失父项、跨租户链和环，并在写 child 前执行上限。相同 callsite/target/规范化 question 的重试复用既有 child/wait/outbox，参数漂移 fail closed；任一创建边界失败整体回滚。handoff 后的当前 caller 可继续在同一根 Run 内委派，不会被错误要求等于根 Invocation 的初始 Agent。Task 8 已将该服务接入父 Runner；队列到 Worker 的完整恢复事实仍由 Task 9 收口。

Task 7 按 `Run.execution_mode` 在 Runner 输入和终态边界分流。delegation child 严格校验 schema-1 input 与服务端固定 `max_turns=8`，只用目标 Agent instructions 和结构化 question 构造 history，不读取 Session Message、summary、memory 或 Skill；目标 Agent 每次从当前 tenant/application Registry 精确解析，禁用或删除后不会 fallback。模型、当前 Policy、工具、审批、沙箱、配额和独立 UsageMeter 仍复用正常执行路径。成功、失败、取消在锁定 child 后只写一次 schema-1 `output_payload`，与 wait 结算及父 resume intent 同事务提交；失败诊断固定脱敏，不写用户可见 Message、会话摘要或记忆候选。迟到终态不会覆盖 timed-out/cancelled wait 或复活终态父 Run。

Task 8 在父 Runner 中先持久化完整有序 tool batch，再逐项执行。普通工具与 `transfer_to_*` 仍沿用同一 Run 路径；遇到 `ask_agent_*` 时调用 `AgentDelegationService.start`，在 Worker 的 lease-fenced commit 内原子提交 child/wait/checkpoint、安全 created/waiting 事件及兼容 `agent.tool.start`，然后返回非终态 `WAITING`。系统恢复接受首次 `waiting_children` + ready wait，也接受同 generation 消费提交后崩溃造成的 `running` 重投，但都要求 schema-4 checkpoint 与已完成原 `tool_call_id` 的耐久证明。child 的 completed/failed/cancelled/timed_out 公共结果都映射回原调用，在同一事务消费 wait、推进 cursor/checkpoint，并写安全 result/resumed 与兼容 `agent.tool.end`；剩余批次完成、重建完整 turn evidence、执行本轮 termination、消费回执并耐久推进到下一 turn 后才再次请求模型。恢复不会回退 RunEvent 序号，已完成工具不会因进程重启重复执行；`WAITING` 保留状态/checkpoint、无 `finished_at`，同时释放沙箱并刷新 usage。Task 8 聚焦与相邻组合回归为 169 passed、4 warnings。

Task 9 将队列 payload 中的 `resume`、`manual_resume` 和 `dispatch_generation` 原样传给 Agent Runner；此前 Worker 只传 `resume`，会让合法 manual/system resume 在 Runner 侧丢失代数事实。RunQueue 的三态校验、outbox claim-time tenant/workspace/application/mode/generation 核对、同代 running PEL 接管、旧代/错误模式 stale ACK、暂停 Run 的 tenant-scoped Session/Invocation 解析及 generation-0 manual intent 均复用 Task 4 已落地的单一实现。Worker 在持有 Run 锁时验证 durable delivery，失锁不 ACK，释放锁后再 relay；WorkflowRun 参数传递保持不变。Queue、pause/resume 与 dispatch outbox 组合回归为 174 passed、4 warnings。

Task 10 将 `POST /v1/runs/{run_id}/cancel` 接入持久 delegation 取消：对 `waiting_children` 父 Run 先按 parent→wait 稳定锁序核验 tenant/session/user/application/Invocation/child mode，在同一事务把父 Run 和全部 active waits 标记为 cancelled 并提交，随后才发送父子 Redis 取消信号；queued/running/awaiting-approval/paused 仍保持原有协作式 Redis 取消语义。晚到 child 终态看不到 active wait，因此不会创建父 resume intent。现有 scheduler tick 继续调用单一 `ExecutionWaitRecovery`，扫描内部分派到独立 W2W/A2A 恢复函数；A2A 只从持久 child Run/output/wait 事实结算终态、超时和漏失的精确代数 resume outbox，timeout 先提交 schema-1 tool result，再 best-effort 通知 child 取消，不伪造 child 终态或输出。ready receipt 在恢复修补和父 Runner 消费前都重验完整身份及 child 规范化 output，即使 resume outbox 已存在也不能绕过；timeout 还必须证明 `deadline_at <= settled_at`。矛盾记录会 fail closed，并一次关闭失败父 Run 的全部 active waits，避免有界扫描被毒化记录占满。最终五文件组合回归为 159 passed、1 skipped、5 warnings；跳过的是需要 PostgreSQL 行锁的三方并发测试，SQLite 结果不替代生产 PostgreSQL 验证。

## 快速启动

```bash
# Thor + Commerce + 基础设施
cp .env.example .env
docker compose up -d

# 仅 Thor
cp thor/.env.example .env
docker compose -f docker-compose.thor.yml up -d

# Commerce 进程（仍依赖已初始化的平台身份库和分析仓库）
cp MAPstore/.env.example .env
# 先填写 .env 的身份库、Doris、对象存储和认证配置；不可直接使用空模板启动。
npm --prefix MAPstore/webfront ci
npm --prefix MAPstore/webfront run build
docker compose -f docker-compose.shop.yml config --quiet
docker compose -f docker-compose.shop.yml up -d --build
```

Commerce Compose 提供 `127.0.0.1:8000` 的身份/HTTP 网关入口，不启动 Agent worker；Catalog/Support、Order/ERP 服务等待各自 schema 门禁成功后启动。平台身份库必须由其独立发布流程预先初始化，Commerce 不执行全局 Platform/Agent 迁移。该组合使用已配置的 Doris，不再引用不存在的本地 `doris-fe`。

Kubernetes 的 `shop/api:80` 通过身份代理转发到 `thor/api:80`；`/v1/shop/saved-searches`、`/v1/shop/catalog-admin`、`/v1/erp/content-governance` 明确路由到 Catalog。部署前仍须配置共享 JWT/Redis/内部令牌、可信主机、网络策略和 Ingress 的 `/internal` 拒绝规则。

Commerce 前端开发：

```bash
cd MAPstore/webfront
npm ci
npm run dev:erp
npm run dev:shopfront
```

## 验证入口

```bash
cd MAPstore/webfront
npm run typecheck
npm run build
npm run verify:development -- --output /absolute/path/frontend-evidence.json
```

前端需 Node.js 22.12+，测试依赖和锁文件随仓库提供。`verify:development -- --build-dir /absolute/path/build-output` 可将本轮构建隔离到指定目录，并对该目录执行生产 mock 禁用检查；正式镜像使用 `MAPstore/static`，发布前需正常执行 `npm run build`。发布门禁 `thor/scripts/shop_release_gate.sh` 纳入管理路由、报价快照、退款、部署契约和 Commerce 类型检查；生产凭据与真实交付证据要求仍然保留。

后端测试位于 `backend/tests/`；迁移和发布校验脚本位于 `thor/scripts/`。运行测试前请按相应应用 README 配置数据库、内部服务 URL 和支付/物流等外部凭据。

## 约束

- 不将 Commerce 业务逻辑重新放回 Thor，也不让 Commerce 直接写 Thor 或其他 Commerce 服务的业务库。
- 任何代码、配置、测试、迁移或部署变更必须同步更新本 README；可同时同步相应应用 README。
- 生产配置中的密钥只通过环境变量或受管密钥提供，不能提交到仓库。
