# MAP

MAP 是包含 Thor 与 Commerce 两个独立产品的 monorepo：Thor 提供数据中台与 AI Agent，Commerce 提供多商户跨境电商。按[已批准的完全拆分设计](thor/docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md)，两套 Python 源码、前端工作区、身份、运行内核与活跃迁移链各自所有；跨应用能力通过有独立凭据的 HTTP/注册连接器连接。历史混合迁移和测试留在 `integration/legacy/`，不参与活跃迁移链。

2026-09-28 六块收口的当前代码事实：Commerce 人类身份只接受自有 JWT，并实时核对 identity 成员/禁用/撤销状态，没有 Thor 人类验权回退；默认 Compose/K8s 启动独立 identity。Catalog 持有 SellerShop、申请/审核/暂停/恢复/更新和追加式审计；Identity 持有用户/租户/自营经营成员授权，管理账号仍不得经营店铺。Catalog/Order 管理事实与写操作在同一 owner 事务落审计；网关 `/v1/platform/audit` 按显式目标租户汇总持久事实，owner 故障返回 503，不假装空列表。店铺、用户、支付和 payout 管理归 Commerce 前端，Thor 只展示自身运行事实。

Commerce 内部服务凭据、Thor 内部凭据与跨应用凭据分别配置；跨应用凭据按 identity/route/scope 白名单验权，不接受通用内部令牌或调用方覆盖身份。ERP 提供注册 Signals 观察和 Outcome 接收，Thor 按 tenant/env/application/binding/policy 拉取，持久保存游标及去重事实；绑定有效期在应用中保留明确时区，在冻结的 UTC-naive PostgreSQL 列边界归一化。未绑定或不可用的 Outcome 域保持待结算。`THOR_SIGNAL_CONNECTORS_ENABLED` 默认关闭，只有显式注册及 owner provenance 才启用；历史事件不被自动改写成某应用事实。

Identity/SellerShop 的反射式 `inspect/copy/verify` 迁移保留 ID，源只读、显式选择账号与 Commerce 管理员、不复制旧会话/令牌，并核对连接后的物理数据库和对账摘要。旧数据库接续使用显式备份/冻结/核验收据；拒绝不明 revision、错误 owner、schema/RLS/角色权限漂移与过期对账。接续核验覆盖触发器 WHEN 条件、列级 ACL、可执行 SECURITY DEFINER、enum 所有权/授权和 public schema USAGE，socket/TCP 别名不能被当作独立恢复库。发布检查比较完整租户策略与额外策略，拒绝先覆盖异常再核验。Thor 当前 head 为 `thor_0003`（`0001` 冻结基线 → `0002` 归档旧 Commerce authority → `0003` 连接器状态），不能直接向旧库盲目 stamp。

发布证据与切流顺序见[六块交付记录](thor/docs/app-separation/2026-09-28-six-block-delivery.md)。本地隔离 PostgreSQL16/Redis/六服务 HTTP 与 Chrome 验收 **7 passed**：Commerce 登录→ERP 申请→Catalog 审核→持久审计、追加自营店及专用经营授权、管理页冻结/恢复/审计、商家资料/移动买家入口、跨商家订单筛选/提现分页、跨库权限拒绝和注册 Signals/Outcome 重启闭环。此证据不等于买家支付上线、历史生产数据迁移或生产切流。原生验收可用 `SIX_BLOCK_PG_BIN` 明确指定 PostgreSQL 二进制目录，也可显式使用已缓存 `SIX_BLOCK_POSTGRES_IMAGE=postgres:16`；不静默替换服务。没有真实 SMTP 时 identity 与网关 `/readyz` 返回 503，不能为获得绿灯而关闭门禁。Docker Hub 拉取基础镜像令牌返回 EOF，镜像实构尚未通过；真实目标环境/凭据文件位置也未提供，不能宣称上线或六块全部发布完成。

管理契约同步：全平台订单读取 Order 跨商家事实，status/q 在计数与分页前过滤；邮箱通过有界 Identity RPC 查询，超出范围或 CSV 上限时明确拒绝，不静默截断。提现返回真实 total/page/page_size/account_info，前端订单与提现均有分页。退款审批需非空且最长 1000 字符的理由，支付编辑保留 capabilities 与 priority=0，资源审计使用实际归属 tenant，内容决策原因读取持久 after_json。

两套前端 `npm run test:boundary` 分别验证自身页面与请求契约，CI 在静态构建及发布前执行：Thor Console 不发 Commerce 请求；Commerce 验证实时权限、店铺重试、资金输入、退款理由、资源审计和分页。SSR 组件测试仍加载真实页面源码，但不启动浏览器依赖预构建，避免 Vite 8 后台优化在临时缓存清理后继续写入导致非确定失败；有独立关闭/清理回归。组件级 fixture 不代替真实 HTTP/浏览器门禁。两套 owner 都提交自己的 `package-lock.json`，CI 使用 `npm ci --ignore-scripts`；锁文件校验实际 bundler 的 Linux 原生依赖与完整性。前端 CI 契约按工作目录、可执行命令及先后顺序验证，注释/echo/here-doc 不计为执行门禁。Thor 当前 Vite5/esbuild 开发依赖的 npm audit 仍报告2个漏洞（1 moderate、1 high），本轮未强制跨主版本升级，不宣称依赖审计全绿。

CI 继续保留独立 owner 源码覆盖率 40% 门禁，`.coveragerc` 只排除测试代码本身，不排除运行内核、脚本或迁移来抬指标。历史纯 owner 回归分别归入 `thor/tests/runtime_regression/`、`thor/tests/intelligence_regression/` 与 `MAPstore/tests/business_regression/`，使用各应用自己的 metadata 和独立物理测试库，不再加载旧混合 conftest。Thor 完整 owner 回归 **1786 passed**（1 个原 SQLite 行锁 skip 已由默认执行的真实 PG16 wrapper 补证据），源码覆盖率 **57.24%**；Commerce 完整 owner 回归 **1170 passed、无 skip/deselection**，源码覆盖率 **40.52%**，两套命令均 exit0。数据导入/导出和 API Key/webhook 的安全回归已按 owner 恢复；源码覆盖率通过不等于镜像或目标环境发布通过，最终证据见交付记录。

2026-09-28 用户授权 Git 交付的提交前复核：构件/CI/purity/schema/import/环境契约 **96 passed**，严格import/artifact均0，两套前端boundary再次 **4/20 passed**，`git diff --check`通过。本轮engine只迁址1条配置导入和2条文档引用，使用现有 `[engine-change]` 标记申报，不改purity门禁；提交/推送不等于实际生产切流。

## 应用与边界

| 应用 | 目录 | 职责 |
| --- | --- | --- |
| Thor | `thor/`（含 `thor/core/`） | Platform API、数据治理、AI Agent、Thor 专属运行时与迁移 |
| Commerce | `MAPstore/` | 商品目录、订单、支付、履约、客服、商家 ERP 与买家 Shopfront |

Commerce 的四个服务各自拥有数据库；跨服务访问只能通过已认证的 HTTP RPC 或 outbox。ERP 是桌面 Web 产品；买家 Shopfront 支持桌面和移动浏览器，ERP 中的移动预览仅代表买家商城。

## 目录

```text
thor/                 Thor 平台、Agent、迁移与部署定义
MAPstore/             Commerce 服务、前端、领域模型、部署定义
integration/          跨应用连接器、验收与历史混合迁移/测试归档
docker-compose.yml    完整开发栈
docker-compose.thor.yml
docker-compose.shop.yml
```

具体运行说明分别见 [Thor README](thor/README.md) 与 [Commerce README](MAPstore/README.md)。

## 当前开发状态

六块的当前完成项、待验证门禁与命令统一见[实施计划](thor/docs/app-separation/plans/2026-09-28-six-block-completion-plan.md)及[交付记录](thor/docs/app-separation/2026-09-28-six-block-delivery.md)。

### 历史阶段记录（不代表当前状态）

以下按迁移过程中不同时间点保留。旧路径、旧 auth 回退、旧测试数量、旧 head 与“尚未迁移”描述仅是当时证据；当前状态以本页顶部与交付记录为准。

2026-09-27 大拆进度：Thor 的 `thor_platform/` 已归入 `thor/core/`，Commerce 使用 `MAPstore/core/`；Thor 活跃 Alembic 只有 `thor_0001` 空库基线，原 207 个混合 revision 保存在 `integration/legacy/thor_alembic_versions/`，不能直接升级已有旧 revision 数据库。Commerce 四个业务 owner 与身份分别持有独立迁移基线；Commerce pack 历史声明在 `integration/commerce/packs/`，Thor 工具装配不再隐式导入它。Commerce 发布/播种/验收脚本已归 `MAPstore/scripts/`，旧 `backend/tests/` 整体归档为 `integration/legacy/backend_tests/`。`python3 scripts/check_application_imports.py --root . --strict` 与 `python3 scripts/check_application_artifacts.py --root . --strict` 均报告 0 违规；迁移后聚焦回归 91 passed、2 xfailed。旧历史测试的宽跑仍有 20 处失败，主要来自已移除的单体路径和新跨服务 503 契约；不能把它当成完整回归通过。没有 Docker daemon/真实 PostgreSQL/生产切流验证。

Thor 启动表现也随目录大拆改变：Commerce 公网 `/store`、`/erp`、`/v1/shop` 等代理只保留在 Commerce 网关，Thor 平台的旧 Commerce 管理 facade 路由已卸载并归档。Commerce 网关只恢复上文注明的部分管理路径；硬编码 Commerce 定时任务和信号 feed 不再由 Thor 自动注册，Owner 定时任务改在 Commerce 服务内启动。完整管理/Signals/结算连接器仍未补齐，不可据此声明前后端已打通。

Thor 原观测包还残留 ERP T15 outbox/dispatcher，现已移到 `integration/commerce/`；Commerce 自有模型和信号实现仍在 `MAPstore/`。Thor 空库基线显式注册当前 108 张 Thor 表并冻结 schema 摘要，不再受导入顺序加载 ERP 模型影响。调整后 `MAPstore/tests`、`thor/tests` 与应用边界测试合并 **289 passed**；历史单体测试未全绿，且没有真实 PostgreSQL 演练。

Thor `db_bindings` 已删除 164 条 Commerce 表归属，`LOGICAL_DBS` 只允许 `platform` 与 `agent_control`；`url_of/session_maker` 对 Catalog/Order/Support/ERP 直接拒绝，不会再因为测试/兼容开关打开 Commerce 数据库。原 `service_client.py` 中近千行 Commerce owner 客户端与同库回退移到 `integration/commerce/legacy_service_client.py`，Thor 只保留 Platform/Agent 传输；旧 Shop 支付回调现用窄 HTTP adapter 接 Order，缺 Owner URL 返回 503，不回退本地数据库。任意应用连接器的正式注册仍未完成。

Thor `platform/infra` 中无现役调用方的 ERP customer/inventory/marketing/storefront 客户端及 Catalog 搜索/公开读旧模块已移至 `integration/commerce/`；仍被 Thor 调用的 Commerce 管理、ERP 事件/通知等 HTTP 适配器暂留，属于尚未泛化的跨应用连接层，不是直连业务库的授权。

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

拆分门禁的只读 Python AST 导入审计：`.venv/bin/python scripts/check_application_imports.py --root .` 输出 JSON 基线；加 `--strict` 后任一 Thor/Commerce 跨应用或根级 `thor_platform` 导入会返回非零。它覆盖普通导入、`__import__`、`importlib.import_module` 及 `from importlib import import_module` 的字面目标（含别名）；动态构造的模块名仍需另审。2026-09-27 的严格扫描为 0，但这只能证明静态源码边界；镜像、数据库与运行联通仍需独立验证。
2026-09-23 的首次 AST 基线为 **788 条导入位置**（Commerce→Thor 141、Commerce→`thor_platform` 255、Thor→Commerce 52、Thor→`thor_platform` 340）；这不是涉及文件数，也不是 CI 已放行。脚本只审计 Python 直接/字面动态导入。

Docker 与部署边界可用 `.venv/bin/python scripts/check_application_artifacts.py --root .` 审计；`--strict` 将在 `COPY . .`、跨应用源码复制（包括 JSON 数组格式 `COPY`）或 Thor/Shop 专属 Compose/K8s 引用对方源码/上游时失败。它仍不能替代构建后镜像内容和真实运行时独立性检验。
2026-09-23 的该门禁基线为 **82 条引用**（跨应用 COPY 71、广域 COPY 1、部署跨引用 10），严格模式退出码 1；不能据此声称两套镜像可独立构建。

前端路由烟测按应用分开：在 `thor/webfront` 与 `MAPstore/webfront` 各自运行 `npm run route-smoke`，Thor 只检查 Console 导航，Commerce 只检查桌面 ERP 导航；Thor 脚本不再导入 Commerce 前端源码。Commerce 的分组路由 `apiMethods` 已按实际页面调用填写至少一个方法，烟测还验证所列名称存在于 `erpApi`；这只是导航元数据门禁，不代表浏览器或服务端 API 验收。
Commerce 旧 ERP 导航契约脚本也不再读取 Thor Console 源码，其工作区计数与现有 12 条 ERP 主路由一致；跨应用前端源码耦合仍需更广的扫描审计。

Commerce ERP 服务现在有自有的 `/erp/` SPA 页面路由（含深链、GET/HEAD 和同目录静态资产）；未知资产与越界路径返回 404。`shop_erp` 镜像阶段显式复制 `MAPstore/static/erp`，并在构建时要求非空 `index.html`；但尚未执行真实镜像构建。Thor 公网路由仍保留，Commerce 网关切换仍需独立验收。
Commerce 自有 `MAPstore/gateway` HTTP 网关与独立 Dockerfile，代理公开 Shop/ERP/Support/身份路径及已列出的部分平台管理路径，不复制 Thor 源码；`/internal/*`、未纳入的 `/v1/platform/*` 和 `/v1/platform/shops` 不暴露。`/readyz` 要求管理服务凭据、已对账平台租户 ID 及五个上游 `/readyz` 全部有效。`docker-compose.shop.yml` 的默认 `api` 现由 Commerce 网关在 `127.0.0.1:8000` 提供，K8s `shop` namespace 的 `api` 也指向 Commerce 网关；`COMMERCE_IDENTITY_URL` 与四个服务的 `THOR_PLATFORM_SERVICE_URL` 必须显式配置，未迁移身份数据时可指向独立部署的 Thor authority，不能指向该网关自身。独立 identity 预览仍在 `separation-preview` profile 的 8001 端口；生产身份数据迁移、真实镜像/网络和浏览器验收尚未完成，当前配置变更不代表已切流生产。
Commerce Support schema 专属发布器已由 `thor/scripts` 迁至 `MAPstore/services/shop_support/schema_release.py`，Shop Compose 以 `python -m MAPstore.services.shop_support.schema_release apply-and-verify` 调用；`shop_support` 镜像不再从 Thor 复制该脚本。原有仅接受专属 `SUPPORT_DATABASE_ADMIN_URL`、核对 PostgreSQL/安全角色、加锁并验证 schema 的逻辑保持不变。这只完成发布入口所有权，Support ORM 仍引用根级 `thor_platform.db_base`，历史 bootstrap/镜像仍有跨应用依赖；未做真实数据库发布或镜像构建。

Catalog/Support 的 Shop 启动 bootstrap 已从 `thor/scripts/split_databases.py` 移到 Commerce-owned `MAPstore/scripts/catalog_support_schema_release.py`，Compose 改用无 Thor 源码的 `MAPstore/scripts/Dockerfile.catalog-support`；它只接受两域的独立 PostgreSQL admin URL，拒绝通用/Agent/Order/ERP URL 与共享 fallback，限定 Commerce ownership 建表、补列、索引、RLS、运行时授权并核验精确表集。Catalog 搜索、公开目录读取作用域和类目映射策略现由 `MAPstore/services/shop_catalog/schema_security.py` 持有，Catalog API 不再导入 Thor 的 `public_catalog`，Catalog 微服务镜像也不再复制该文件。静态契约/导入回归通过；当前环境没有 Docker daemon 或真实 PostgreSQL 验证，因此不代表镜像或数据库发布已实测，Thor 仍保留自己的历史拆库工具。

Thor Alembic 的活跃 `env.py` 只导入 Thor 模型；2026-09-27 已将旧混合 revision 全部归档到 `integration/legacy/thor_alembic_versions/`，活跃 head 为仅供空库使用的 `thor_0001`。下面旧段落里的 `0214` 是拆分前的本地发布证据，不是当前活跃 head。已有旧 revision 数据库的 adoption/安全接续尚未实现，不能直接运行新基线升级。

`report_subscriptions` 的实际 owner 是 Thor 数据平台，而非 Shop Support：表绑定、API 会话、后台任务和 Thor Alembic metadata 均已归入 Thor PLATFORM。`thor/scripts/migrate_report_subscriptions.py` 提供显式 `copy`、`verify`、`revoke-source` 阶段；复制只补缺失行，冲突即失败且不会删除来源数据，撤权前会加锁核对两边数据并确认 `support_runtime` 不再有 SELECT。部署执行顺序和环境变量见 Thor/Commerce README。此工具仅完成代码与 SQLite 行为测试，尚未在真实 PostgreSQL 执行；Support 中的旧表会作为过渡遗留表保留且不被 Commerce bootstrap 改动。

Commerce 支付与 ERP 凭据的 Fernet/MultiFernet 实现现归 `MAPstore/core/secret_box.py`，相关服务与 Order 镜像不再导入或复制 `thor/security/secret_box.py`；配置改用 `COMMERCE_SECRET_ENCRYPTION_KEYS`，缺失时写入失败。算法及 `v1:` 密文格式兼容现存值；从旧部署迁移时必须将当前 keyring 原序配置到 Commerce 专属 secret，并保留旧钥直到完成重加密和验证。Shop Compose/K8s、模板和只读默认的轮换 CLI 已同步；验证通过本地密文轮换测试，未接触生产 key 或凭据数据库。

Commerce Order/ERP 专属 schema 发布器和 Catalog/Order/ERP 产品类型增量发布器现位于 `MAPstore/scripts/`，其显式表级 RLS 守卫位于 `MAPstore/core/owned_schema.py`。全栈/Shop Compose 与 Shop K8s 的 Order/ERP 发布 Job 使用 `python -m MAPstore.scripts.commerce_schema_release apply-and-verify`；Order 发布镜像从 Commerce 路径复制发布器和 RLS 守卫，不再复制原 `thor/scripts/commerce_schema_release.py` 或 Thor RLS 守卫。既有专属管理 URL、拒绝共享库回退、限定表和安全角色的检查保持不变；发布器仍依赖根级 `thor_platform` 的 Base/绑定，故尚非独立运行内核，也未执行真实 PostgreSQL 发布或镜像构建。Thor 历史拆库工具仍保留自己的 RLS 实现。

Commerce ERP→Order 售后高风险内部调用的 HMAC 签名与验证归 `MAPstore/runtime/internal_service_auth.py`，专属凭据解析归 `MAPstore/core/after_sales_security.py`。签名只接受独立的 `COMMERCE_AFTER_SALES_HMAC_KEY`（至少 32 字节且不得等于旧 `INTERNAL_TOKEN`），Order 的跨副本 nonce 去重只接受 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL`，不回退共享 `REDIS_URL`，也拒绝指向同一 Redis 主机/端口/逻辑 DB 的配置；缺失配置或存储故障 fail closed。ERP 直接退款 RPC 另要求签名中绑定操作人、卖家租户、订单路径和退款金额，旧内部令牌单独不能发起退款。两套 Compose 与 Shop K8s 已给 ERP/Order 接入对应变量。旧路由仍要求共享 `X-Internal-Token`，人类身份/JWT/其他内部 RPC 仍依赖 Thor，因此不代表服务身份或整个 Commerce 已独立。未验证真实独立 Redis 集群与镜像，也不能仅凭 URL 不同证明生产 Redis ACL 已隔离。

退款税务台账手工 CLI 已从 Thor 移至 `MAPstore.scripts.refund_tax_ledger`，Order 镜像包含其源码，但默认服务不会执行。仅从独立的 `COMMERCE_REFUND_LEDGER_DATABASE_URL` 以只读事务查询 Order 物理库；缺失、与 Order 运行账号相同、或落到平台物理库时拒绝运行。按国家汇总时混合币种会拒绝输出，`--json` 可保留逐单凭据；历史退款无税额记录时不会推算补录。尚未在真实 PostgreSQL 上验证只读角色/ACL 或生成生产台账，整个应用拆分仍未完成。

Catalog 的 AI 爬虫识别和请求中间件已由 `MAPstore/services/shop_catalog/ai_crawler.py` 自有实现；SEO 与服务入口均不再导入 Thor 的同名模块，Commerce 镜像清单也不再复制它。可选 GA4 服务端事件只从 Commerce 自有设置 `COMMERCE_GA_MEASUREMENT_ID`/`COMMERCE_GA_API_SECRET` 读取，缺失时不发事件；Commerce 与 Thor 的 GA 凭据不再共享变量。

Commerce 独立身份服务位于 `MAPstore/identity`，使用 Commerce-only Dockerfile/依赖、独立 Alembic 基线和独立配置的 PostgreSQL、Redis、JWT keyring、OTP pepper 与 SMTP。服务端实时验权路径已实现：显式设置 `COMMERCE_AUTH_MODE=commerce` 时先校验 Commerce JWT，再调用 identity `/v1/auth/validate` 核对当前成员、账号状态与撤销，故障关闭；默认 `thor` 模式暂保留旧 authority，防止身份数据迁移前锁死既有用户。默认业务服务尚未注入 Commerce authority URL/keyring，也未切换模式。MCP Agent assertion 仍是独立跨应用迁移项。Compose `separation-preview` profile 与 K8s 有身份迁移/部署定义；本机 Docker daemon 未运行，未构建镜像或启动容器。既有身份数据预复制/对账、默认入口及生产数据库/Redis migration 演练仍未完成，不能称作已切流或生产就绪。

Commerce Catalog/Order/Support/ERP ORM 模型已开始从 Thor declarative registry 分离到 `MAPstore.core.db_base.Base`；Commerce schema release 与增量类型发布器现使用 `MAPstore.core.db_bindings` 的自有表归属 registry，微服务镜像不再复制 `thor_platform/db_base.py`。这是模型/表归属切片，不是迁移链拆分完成：历史 Thor Alembic 仍导入 Commerce 模型并操作 Shop 表，T15 runtime 现已迁至 Commerce（见下），现有数据库 revision 接续与独立空库迁移均待验证。

Commerce T15 异常信号与 durable outbox runtime 现归 `MAPstore.core.t15_signals`，Catalog、Order、ERP storefront 调用 Commerce 自有逻辑库路由及 Commerce ORM；Commerce 微服务镜像不再打包 Thor T15 helper/outbox/dispatcher/worker 源文件。安全字段白名单、请求级 emitter scope、ERP owner 事务、幂等 outbox 写入和审计适配保留。T15 定向测试现用真实 SQLite outbox 表验证 Commerce ERP-owner 路由、幂等去重和租户校验；这不等于真实 PostgreSQL/RLS、容器镜像或 worker 部署已验证，也不代表历史 Thor T15 测试/迁移已完全拆除。

`backend/tests/conftest.py` 的历史联合测试数据库现在分别由 Thor 与 Commerce metadata 建表；这仅是未拆分完的跨应用测试 harness 兼容层，生产 ORM registry 仍彼此独立。测试迁移到 `thor/tests` 与 `MAPstore/tests` 的归属工作尚未完成。
历史 `backend/tests/test_t17_security_headers.py` 的限流用例已改为直接导入 Thor-owned `thor.security.hardening`，不再引用已不存在的 `app.security` 别名；该文件 5 项测试通过，但 `backend/tests/` 整体归属仍待拆分。

Commerce Catalog/Order/Support/ERP 的 OTLP tracing bootstrap、HTTP 错误契约和请求关联上下文现分别归 `MAPstore.core.tracing`、`MAPstore.core.http_contract`、`MAPstore.core.trace`；四个 Commerce 微服务均安装自有 middleware，从 request/correlation header 建立上下文并在响应写回 `X-Request-Id`，同时对错误信息脱敏，不再导入 Thor 的 `http_contract`/trace。OTLP endpoint/header 仅使用 `COMMERCE_OTEL_EXPORTER_*` 配置，并已接入两套 Compose 与 Commerce K8s 服务 Secret；未设置 endpoint 时保持不导出。Commerce 镜像包含这些自有模块。边界测试验证行为与源码归属，但未执行真实镜像或 OTLP backend 验收；其他共享观测运行时仍未拆完。

Commerce 的共享 Shop helper 与 Catalog translations maintenance CLI 现使用 `MAPstore.core.database` 的 session/RLS API 和 Commerce-owned `db_bindings`，不再直接导入 `thor_platform.db`；CLI `--help` 与数据库边界回归通过。该迁移不代表 Commerce 的其余服务客户端、平台 DB 接口或混合历史迁移已拆完。

Commerce Order/ERP 对象存储 adapter 现归 `MAPstore.core.object_storage`，仅接受 `COMMERCE_S3_*` 配置；生产配置要求 Commerce 专属 access/secret key 与显式 bucket，Docker 镜像不再复制 Thor `object_storage.py`。两套 Compose 和 Commerce K8s 服务 Secret 均有独立注入项。为不破坏现存图片/导出文件的可见性，bucket 必须显式指定且示例值保留原 `agent-artifacts`；对象数据尚未复制到 Commerce 独立 bucket，也未验证真实 S3 凭据或镜像。

Commerce 的安全运行时由 `MAPstore.core.security` 所有：响应安全头、成功预览页的 CSP frame-ancestor 白名单、请求体大小限制，以及 Order 的 Redis 滑窗限流。限流仅调用 Commerce Redis 并使用 `commerce:rl:` key；Redis 不可用仍返回 503。限流、CSP、body-size 参数均采用 Commerce 设置名，Compose/K8s 已接入，镜像移除了 Thor `hardening.py`。回归覆盖正常/预览 CSP、413、429、Commerce Redis key 和 fail-closed 503；本地测试未替代生产 ingress/Redis 实测。

ERP OpenAPI 与收入报表限流也已切到 `MAPstore.core.security`：保留分布式固定窗口与 process-local 滑窗两种既有契约，分布式 Redis key 统一进入 `commerce:rl:` 命名空间；Thor limiter 不再是这两个 Commerce 调用方的运行时依赖。此迁移未验证生产 Redis ACL/限流规模。

Commerce 的价格变更与内容审计 RPC 客户端现由 `MAPstore.runtime.erp_events_client` 持有，使用专属 `COMMERCE_ERP_SERVICE_URL` 和 Commerce 配置中的内部 RPC token；Commerce Dockerfile 不再复制 Thor `erp_events_client.py`。RPC 路径与 DTO 契约不变，Thor 自己调用 ERP 的路径仍保留 Thor 客户端。定向客户端测试覆盖 Commerce URL、鉴权头、请求 DTO 和 URL 缺失时 fail closed；尚未构建镜像或验证真实服务间调用。

顺手修正 ERP 边界回归中指向已迁移前 `agent/intelligence/trajectory_archive.py` 的过期源码路径，改为当前 Thor 所有者路径；该测试现在能在拆分后的目录结构下执行。

Commerce runtime 现自行读取用户禁用与平台管理员禁用标记，保留 Redis key `auth:deny:user:*` / `auth:deny:padm:*` 的跨版本协议；Commerce 微服务镜像不再复制 Thor `access_denial.py`。标记的写入权和默认身份权威仍留在 Thor，未做身份切换或数据迁移。

ERP→Order `ErpOrderClient`、Catalog→ERP 营销 consent/event 和 storefront RPC 使用 Commerce-owned `MAPstore.runtime.service_client.CommerceServiceClient`；公共服务客户端及身份 RPC 仍有待迁依赖，当前边界总量见下方最新扫描。

Shop 镜像依赖白名单回归同步移除了已由 Catalog 自有客户端替代的 Thor `erp_marketing_client.py`，其余尚未迁移的显式复制项继续由该门禁覆盖。

ERP Storefront RPC 客户端现归 Commerce，Catalog/Order 的站点、页面、发布计划、预览、销售准备、交付文件与库存批次查询仍走原 `/internal/erp/storefront/*` DTO。Shop Dockerfile 不再复制 Thor `erp_storefront_client.py`；旧边界测试已改用 Commerce 配置与客户端，预览 CSP 测试也改为 patch Commerce 自有配置。未改变 storefront 数据所有权或服务路由。

Storefront DTO 回归也从历史 `backend/tests/` 迁入 `MAPstore/tests/`，由 Commerce 自己验证 HTTP/RPC 契约；Thor 与 Commerce 仍有更多联合测试需要按所有权拆分。

Storefront 发布/排期在校验 collection 分类绑定时改用 Commerce Catalog session 查询当前租户的激活分类，不再从 Catalog 服务经 Thor 通用客户端反向 RPC 调用自身；跨租户或失效分类仍返回 422。Catalog 产品/变体快照与 Commerce DTO 属性访问 helper 现归 `MAPstore`；Thor 平台内核从仓库根目录移入 `thor/core`。Commerce 的 Order、ERP 客户/库存/营销 DTO 客户端、Waffo 支付客户端和 ERP 事件触发器已归各自 Commerce 模块；旧 Thor JWT、模型路由/预算及分析 Metric Registry 由 Thor 内部端点执行，Commerce 仅经 DTO HTTP 客户端访问。跨应用验收脚本移入仓库级 `integration/commerce`；旧混合 K8s 清单归档于 `integration/legacy/k8s-local.yaml`。Commerce 微服务镜像不再复制任何 Thor Python 源码，Thor 平台镜像仅复制 `thor/`，`/erp/*` 静态请求由 Thor 转发 Commerce ERP 服务而非读取 Commerce 文件。当前严格 Python 跨应用导入扫描为 **19 条**、构件/部署引用扫描为 **0 条**；Commerce、Thor 与边界回归 **295 passed, 24 warnings**，部署定义回归 **38 passed, 2 warnings**。旧 Alembic 历史与 Thor ERP handler/事件 outbox 仍反向引用 Commerce；Commerce 独立身份数据及真实部署切流未完成。镜像构建、真实数据库迁移及网络联调未验证，Python 严格门禁仍未通过。

Catalog storefront 的自营租户和商家店铺信息现经 Commerce-owned `MAPstore.runtime.thor_platform_client` 调用 Thor owner API（内部 token + DTO），不再通过 Thor `PlatformClient` 做同进程 ORM fallback；地址由 `THOR_PLATFORM_SERVICE_URL` 指定，缺失时 fail closed。Catalog Compose/K8s 配置已接入该地址。Catalog 其余 Thor 客户端（例如 Order promo rules）仍待迁移，身份及平台 authority 未切换。

Commerce 平台用户/店铺/身份/用量读取与写入现经 Commerce-owned `thor_platform_client` 访问 Thor owner API；Catalog、Order、Support、ERP 四个服务配置了 `THOR_PLATFORM_SERVICE_URL`。未做真实网络联调或切换独立服务凭据。

Commerce 的商品/库存/变体等 RPC DTO 客户端已归属 `MAPstore/runtime/catalog_client.py`，ERP、Order、Support 不再从 Thor 导入 Catalog 客户端；Commerce 的 Order/ERP domain-event Kafka 契约、Avro 编码、Schema Registry、producer 安全配置及 domain-events topic 创建也归属 `MAPstore/runtime/domain_events.py`，微服务镜像不再复制 Thor eventbus 源文件。两组 endpoint/transport 配置使用 Commerce 命名空间。当前 `MAPstore/tests` **264 passed, 23 warnings**，领域事件 Kafka/ERP 迁移回归 **33 passed**；严格扫描仍有 **439** 条跨应用 Python 导入和 **53** 条构件/部署引用，两项门禁未通过。未 build 镜像，也未做真实 Kafka/Schema Registry 或容器间服务联调。

Catalog storefront 活动列表读取 Order 促销规则也迁至 Commerce-owned `MAPstore.runtime.order_promo_client`，只经 Commerce Order `/internal/orders/promo-rules` DTO 获取数据。Catalog 的 `COMMERCE_ORDER_SERVICE_URL` 已加入 Compose/K8s；缺失时 fail closed。Commerce 不再在该 storefront 模块导入 Thor 通用 service client。

Shop Compose 插值环境模板现同时列出仍由 Thor API 使用的过渡 `S3_ACCESS_KEY/SECRET_KEY` 与 Commerce 自有 `COMMERCE_S3_*`，避免把两套 object-storage authority 混为一谈；配置契约测试使用纯占位值，不连接外部存储。

Commerce Catalog/Order/Support/ERP 四个逻辑库名常量现归 `MAPstore/core/db_bindings.py`；Commerce 服务中仅导入这些常量的 57 处引用已从混合 `thor_platform.db_bindings` 切走。新增 `MAPstore/core/database.py` 只接受四个 Commerce 域的专属 URL，缺失时 fail closed，绝不回落 Thor `DATABASE_URL`。Catalog、Order、Support、ERP 的请求会话、后台任务会话与各自数据库就绪探针均已切换到该路由；内部服务 RLS 上下文只在内部 token 校验成功后设置，平台类目映射仍使用专属 PostgreSQL writer role，四个服务关闭时释放自有连接池。ERP AI 的 Thor 平台用量记录改走平台 RPC，不再打开平台 DB 会话。Commerce 微服务镜像显式携带新模块。共享 `Base.metadata`、Redis/身份、Tracing、间接使用的 Thor 配置/运行时、混合表注册表及独立迁移基线尚未拆除；Commerce 直接 Settings/Nacos 已迁至自有模块。Catalog Signals 已由 Commerce 内部只读 API 与 Thor Agent 侧 worker 解耦，部署实测尚未完成。当前仅完成四个域的数据库会话归属切片，没有真实 PostgreSQL 或 Docker 镜像验证。
Commerce Catalog 的社交分享 UA 检测已从 `thor/platform/infra` 移至 `MAPstore/services/shop_catalog/social_crawler.py`，Commerce 镜像不再复制 Thor 中该纯函数文件。`MAPstore/static/robots.txt` 由 Catalog 的 GET/HEAD `/robots.txt` 提供，并由 Commerce 预览网关转发、Catalog 镜像显式复制；Thor 原有 robots 文件保留给尚未切换的旧入口。旧 SEO 测试的失效 `backend/app/static` 路径已改指向 Commerce 资产；这不代表公网入口切换或 Shop/Thor 静态域名已独立验收。
Shop 部署契约测试现读取 `MAPstore/deploy/k8s-shop*.yaml`，按当前 `shop-*` 镜像名检查四服务分离；前端密钥扫描继续覆盖 Commerce 前端源码和静态产物，仅排除 Vite 不打包的 `shopfront/acceptance` Python 验收工具。Order 实际处理的四类 Stripe webhook 事件已在 [Commerce README](MAPstore/README.md) 列明，配置是否生效仍需真实环境核对。
本地 `npm run build:erp` 已更新该静态目录，构建后 Commerce ERP 服务/独立边界测试为 7 passed；Vite 报告未来 native config loader 对 `__dirname` 的兼容警告，未阻断本次构建。

Commerce Catalog/Order/Support/ERP 的 DB 会话归属切片：修复后的 ERP API、worker、webhook、AI 用量和数据库运行时组合回归为 216 passed（11,316 warnings）；四域服务/core `compileall` 与 `git diff --check` 通过。Catalog broad 回归首轮为 68 passed、3 skipped、10 deselected、2 个旧迁移路径失败；定向复测 3 passed、1 skipped，但完整 Catalog broad 命令尚未重跑。严格 Python 导入/构件部署门禁仍失败（669/76），本机 Docker API socket 不存在，未构建镜像，也未验证真实 PostgreSQL/RLS、独立迁移基线或公网切流；这不是全拆分完成。

2026-09-26 Commerce 配置所有权切片：新增 [MAPstore/core/config.py](MAPstore/core/config.py) 的 75 字段 `CommerceSettings`，将 Commerce Python 运行时从 `thor_platform.config.settings` 切换到 Commerce 自有设置，并保留生产 CORS/Host/JWT/内部令牌/Cookie、ERP webhook 与 Order 支付回跳/密钥检查。Nacos 配置与服务注册实现归 `MAPstore/core/nacos_client.py`、`MAPstore/core/nacos_registry.py`；Commerce 只读取 `COMMERCE_NACOS_*`、默认 `commerce-config`，不把 generic `NACOS_*` 当回退。远端覆盖仅允许已声明且非 bootstrap 字段，配置缺失/不可用时在显式启用 Nacos 的情况下 fail closed，并在覆盖后重新验证。按官方 Open API 校正命名请求的 `namespaceId`，按登录响应 `tokenTtl` 提前刷新 token，遇 401/403 时重认证重试一次；两套 Compose 分别接受四个服务名 override，防止覆盖后误合并服务。Shop K8s Secret 注入和 Commerce 镜像已带入 Commerce 模块；通用 Nacos 配置仍由 Thor 使用。Commerce 全套测试现为 124 passed；compileall、Compose `config --quiet`（只用非真实占位配置）、K8s YAML 解析与 `git diff --check` 通过。严格 Python 导入门禁从 669 降至 603，构件/部署门禁仍为 76，均未通过严格模式；本机没有进行 Docker 镜像构建，也没有验证真实 Nacos/生产配置。剩余 Thor ORM/Base、身份与撤销 Redis、Tracing 和被 Commerce 间接调用的 Thor 运行时仍跨界，因此不是全拆分完成。

Commerce Redis 客户端现归 `MAPstore/core/redis_client.py`，生产路由与 outbox/cache 只从 `COMMERCE_REDIS_URL` 创建客户端，不再直接导入 `thor_platform.redis_client`；微服务镜像复制 Commerce 客户端而不复制该 Thor 客户端。两套 Compose 与 Shop K8s 显式传 Commerce 变量。为兼容尚未迁移的 Thor 身份撤销权威，当前部署样例可明确把该变量指向既有 Redis DB；这只是配置/客户端源码归属，不表示 Redis 集群、ACL、身份撤销数据或会话权威已独立。Commerce after-sales replay 的同库拒绝检查现对比 `COMMERCE_REDIS_URL`。本轮回归结果记于 app-separation progress；尚未验证真实 Redis ACL、容器镜像或身份切换。

Commerce TTL cache 已由 `MAPstore/core/cache.py` 自持：缓存键使用 `commerce:cache:` 前缀，Redis 访问经 Commerce Redis 客户端，微服务镜像不再复制 `thor_platform/simple_cache.py`。Thor 平台 facade 不再直接删除 Commerce Redis key；Shop identity 的既有 300 秒缓存 TTL 决定状态变更的最大陈旧窗口。该源码/命名空间归属不代表 Redis 基础设施已拆分；独立部署 ACL 与真实 Redis 验证仍待完成。

Catalog 的 Signals 事件源读取现由 Commerce owner API 提供只读、内部鉴权、按 `(published_at, id)` 稳定分页的 DTO；Thor Agent 的 `EVENT_SIGNAL_FEED_ENABLED` worker 通过 `CATALOG_SERVICE_URL` 拉取并在 Thor 内聚合。Commerce 不再启动或导入 Thor worker，Thor 不再导入 Commerce outbox ORM。接口有本地分页/游标与鉴权依赖测试；尚未验证部署环境的真实服务令牌、独立 Catalog URL、Redis/Kafka 及生产 RSI 端到端。Thor 聚合当前仍为进程内滚动状态，分布式 worker 的共享聚合/持久 checkpoint 尚未实现。

测试归属拆分开始落地：Thor Signals 聚合测试已从遗留 `backend/tests/` 迁入 `thor/tests/`，Commerce Catalog endpoint 测试位于 `MAPstore/tests/`，Thor pytest 配置开始发现自有测试。根目录 pytest 配置现启用 asyncio auto 模式；从根目录执行 `PYTHONPATH=. .venv/bin/pytest -q MAPstore/tests` 可运行 Commerce suite。该套件当前 **228 passed**（23 warnings）。`backend/tests/` 中其余大量历史用例仍待逐域迁移，当前合并运行配置不代表两个应用已经拥有独立完整的测试套件。

Commerce 现有四个业务 owner 的首版迁移快照位于 `MAPstore/migrations/{catalog,support,order,erp}/versions/`，共覆盖 Catalog/Support/Order/ERP **157 张表**，静态包含 ORM indexes/constraints、租户 RLS 和 Catalog 搜索/公共读策略；生成器为 `python -m MAPstore.scripts.commerce_migration_baselines`，`--check` 用于检测 ORM 与已冻结快照是否漂移。`python -m MAPstore.scripts.commerce_migrate <domain> upgrade` 使用单域专属 admin URL，仅允许空库或已处于该 owner 已知 Alembic 历史的库；预检将表、视图、物化视图和序列视为已有 schema 对象，要求已版本化数据库含该 owner 全部基线表，并以 Alembic metadata diff 检查 owner 范围内列、类型、默认值、FK 和索引漂移。Catalog 搜索列/GIN/pg_trgm 使用专属 checker；迁移预检也检查租户 RLS 启用/强制状态及必需策略是否存在，并验证 Order/ERP 收据防篡改约束与触发器。当前尚未比较 RLS/catalog 策略表达式或所有角色授权。非空无版本库、缺表、schema diff、security check、通用数据库 URL、Thor/身份库 URL 或兄弟 Commerce owner 凭据均失败关闭，不自动 stamp。当前 Compose/K8s 仍由旧 schema-release runner 发布 DDL，新 Alembic 命令尚未切入部署；既有数据库历史 revision 的显式 adoption/接续流程、四域真实 PostgreSQL 空库和现库演练仍未完成，不能将这组文件视为生产基线已接续。

Commerce 身份存储开始脱离混合 Thor Alembic 链：`MAPstore/identity/models.py` 定义独立 ORM metadata（用户、租户、成员、OAuth 绑定、刷新会话与撤销记录），`MAPstore/identity/alembic/` 提供自己的空库初始 revision，连接只接受 `COMMERCE_IDENTITY_DATABASE_URL`。SQLite 空库升级测试证明身份基线不读取通用 Thor `DATABASE_URL`。Commerce `/v1/auth/*` 与服务端实时验权代码已有实现；消费者通过显式 `COMMERCE_AUTH_MODE=commerce` 切换，当前默认仍保留 Thor authority。账号复制/差异对账、生产 Postgres 演练、默认服务身份 URL/keyring 接线和网关切流未完成；新 schema 不会自动成为身份权威，也未复制任何用户数据。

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

现役测试优先位于 `thor/tests/` 和 `MAPstore/tests/`；历史混合回归保存在 `integration/legacy/backend_tests/`。Thor/Commerce 发布脚本分别位于 `thor/scripts/` 与 `MAPstore/scripts/`。运行测试前请按相应应用 README 配置数据库、内部服务 URL 和支付/物流等外部凭据。

## 约束

- 不将 Commerce 业务逻辑重新放回 Thor，也不让 Commerce 直接写 Thor 或其他 Commerce 服务的业务库。
- 任何代码、配置、测试、迁移或部署变更必须同步更新本 README；可同时同步相应应用 README。
- 生产配置中的密钥只通过环境变量或受管密钥提供，不能提交到仓库。
