# MAP · 多租户 AI Agent 基座 + 垂直 X 应用

> **当前生产发布事实（2026-09-12）**：Shopfront 与桌面 Web ERP 已部署至 `shop.metaflowing.com` / `erp.metaflowing.com`。Catalog、Order、Support、ERP 运行不可变标签 `shop-v10-0210-36318468` 且均为 Healthy；根 API 保留已验证的 `self-operated-store-rls-20260910`，未把本次商城发布扩大到 Agent。生产数据库已完成发布前备份、SHA 校验和异库恢复演练，Catalog `0207/0210`、Order `0207`、ERP `0208/0209` 与 Support owner schema 均已应用并验证。公网 health/readiness、Shopfront、ERP 均返回 200；Stripe 与 YunExpress 以 sandbox 模式重新拉取 provider 事实并验证 owner receipts。严格 Playwright 当前仍因 Cloudflare Insights 边缘脚本被 CSP 拒绝而保留 1 个安全决策门，未把该告警静默忽略；未发生真实扣款/退款，外部 T15 告警 adapter 也尚未配置，因此不能宣称真实资金生产开放。

> **2026-09-12 商城与自营店视觉系统**：Shopfront 首页使用 built-in imagegen 生成的 `marketplace-atelier-v5.png` 作为正式主视觉；另有工艺家居、香氛护理、旅行随行、餐桌市集、创作工坊、花园、桌面科技、户外和服饰配件九组生图资产，支撑 21 套自营店品牌档案。每套档案拥有独立名称、文案、色彩、主视觉裁切与版式变量，并只对预先批准的 `self-01` 至 `self-21` / platform slug 生效，未知或第三方商家店铺保持原有发布装修。当前生产库未返回可绑定的 21 家自营店记录，因此本轮没有伪造商家、商品、价格、评价或线上店铺数据；配置会在对应真实 slug 出现时生效。

> **2026-09-12 Shopfront 依赖修复**：ERP 的内部 storefront RPC 数据库依赖现在接收并传递 FastAPI `Request` 至 ERP 逻辑库绑定，避免 Catalog 请求主题、页面和图片元数据时因缺少 request 参数返回 `503`。该修复不修改店铺、商品、订单或支付数据。

> **2026-09-12 Shopfront 货架布局修复**：首页常规商品货架不再嵌套两个 `.marketplace-products` 网格，避免真实商品卡被第二层四列网格压缩；低密度货架继续使用独立的探索布局。

> **本地验收基线（2026-09-12）**：T00-T17 的本地 C/S 开发验收已全部收口，`P=0`。统一前端为 v10 `67/67`（`62 unit + 2 typecheck + 3 build`，`failed=0`、`not_run=0`，WebSocket/EPERM/reoptimization/build 警告均为 `0`）；后端 v5 为 SQLite/API `280 passed` 加隔离 PostgreSQL `18 passed`，共 `298/298`。T03 为移动安全区 `100/100`、最终视觉 polish `45/45`；ERP P1/P2 为 `33/33`；T12 为 `31/31` 且 7 项 required coverage 全验证；T15 与 T17 均完成本地 C/S 收口，T17 唯一 migration head 为 `0210`、共 `201` revisions、`31/31`、`3/3` dump restore、临时 schema `0`。文中较早的 v5 前端、后端 `269/17`、head `0206/0207` 和 T03/T12/T15 执行中说法均为历史记录，不是当前事实。

> **2026-09-12 生产镜像发布准备**：商城微服务镜像的显式 allow-list 现在包含 HTTP 契约、链路追踪，以及 `app.observability` 导出的 T15 emitter、持久 outbox 模型、dispatcher 与 worker 的完整运行时依赖。此前 Dockerfile 遗漏这些依赖会导致新 Catalog/Order/Support/ERP 镜像启动时发生 `ModuleNotFoundError`；发布前镜像导入门已将其拦截并修复。外部告警 adapter 仍必须显式配置，缺失时保持 fail-closed，不把日志或 pending outbox 冒充已投递监控。

> 同一生产镜像门还移除了 Support stage 对不存在的 `backend/app/infra/support_schema.py` 的失效 COPY。Support 的 schema 权威实现一直位于 `MAPstore/services/shop_support/schema.py`，并已随整个 `shop_support` 包复制；专属 `support_schema_release.py` 继续从该位置导入。该修复只纠正镜像装配，不改变 Support 数据或接口语义。

> Catalog、Order 与 ERP 生产镜像同时显式携带它们共同依赖的 `content_attribution`、`shop_common`、`sale_policy` 和 `product_edit_version` 模块；这些是现有商城服务的共享运行时契约，不包含或启用 Agent 子系统。四个服务镜像均需通过真实 Python 导入烟测后才允许进入生产编排。

> 微服务基础镜像的 `app.infra` allow-list 同步覆盖四个商城服务实际导入的认证、数据库绑定、内部服务客户端、缓存、对象存储、Nacos、爬取适配及其仓库依赖闭包；这里只补齐现有导入链，不注册 Agent 路由或扩大 ERP 产品边界。

> Order/ERP owner-scoped schema runner 现显式注册 `T15SignalOutbox` metadata，因此 `erp_t15_signal_outbox` 可由 ERP owner 发布事务创建、加固并验证；该导入不加载平台或 Agent authority metadata，缺失模型时继续 fail-closed。

> Support 生产镜像将专属 schema 验证器固定复制到 `/srv/backend/scripts/support_schema_release.py`，与发布命令路径一致；发布前必须完成 Support owner schema 验证，不能因镜像工作目录差异跳过。


## T17 0126 schema-local 历史约束兼容（2026-09-12）

迁移 `0126` 对 `optimization_candidates` 的两个 PostgreSQL CHECK 约束、审计触发器和触发器函数现在采用 schema-local 的幂等兼容策略。若同名对象已存在，迁移会使用 PostgreSQL 解析后的约束表达式及触发器元数据校验语义等价后复用；定义不一致、对象类型错误、未验证 CHECK 或来源不明时 fail-closed。迁移创建的对象通过 `lx_storage_guard_0126_objects` ownership marker 管理，downgrade 在预存同名对象、marker 缺失、定义被修改或函数被共享时拒绝删除，不误删历史约束。

真实 PostgreSQL 正负覆盖位于 `backend/tests/test_lx_storage_postgres_integration.py`，使用 `TEST_POSTGRES_URL` 创建随机 schema，覆盖 fresh 双次 upgrade/downgrade、语义等价同名 CHECK 复用并保护 downgrade、同名不同定义拒绝。仅运行该专项即可：`TEST_POSTGRES_URL=postgresql+psycopg://... PYTHONPATH=backend:. pytest -q -o addopts='' backend/tests/test_lx_storage_postgres_integration.py`。本次不改变 migration head、不新增 revision、不执行完整 T17 gate、不部署或支付。

## T10 storefront schedule/release 并发幂等门（2026-09-11）

ERP storefront publishing 的排期请求现在使用版本化 canonical operation key：租户、页面、最终目标 release revision、expected published revision、计划时间及完整 restore 关系均参与哈希；主 schedule 与 restore 子任务使用不同且稳定的 key。`erp_storefront_publication_schedules` 通过唯一约束作为最终并发门，服务端插入使用事务 savepoint，唯一冲突会安全回读已提交的同一 schedule，而不是返回 500。基于 draft 的首次请求与重试时直接指定生成后的 release revision 会收敛到同一结果；不同租户或不同发布时间/restore 语义不会误合并。

新增 Alembic `0205` 与 SQLite/PostgreSQL 并发用例，`0205` 以当前单一 head `0204` 为父 revision，并将历史排期按原行 ID 回填为不推断语义的 legacy key。保持不可变 release/history、过期恢复与人工发布的 `409 conflict` 语义不变。验收命令与失败历史见 [`docs/shop-development-t10-scheduling-idempotency-20260911.md`](docs/shop-development-t10-scheduling-idempotency-20260911.md)；仅使用本地隔离数据库，未部署、未真实支付、未执行 Git。

## T02 ERP 桌面真实登录阻断修复（2026-09-11）

T02 专项 runner 已将 ERP 1440 登录从固定隔离账号改为本次隔离服务内通过真实 `/v1/auth/register` 建立账号，再通过真实登录页提交 `/v1/auth/login`；登录后等待并核验真实 `/v1/auth/erp-session`，要求离开 `/login`、access token 存在、提交邮箱一致、当前 `tenantId` 属于服务端返回的 tenants 且 `accountType` 为受支持 ERP 类型。runner 只读取会话用于验收，不写入 `localStorage`，不降低权限，不使用 `route.fulfill` 或 mock。

T02 wrapper 现在为 gateway、Shopfront Vite 和 ERP Vite 申请动态空闲端口，将端口显式传入真实隔离 harness，并启用 strict port 与 unbuffered READY；ERP 仅验收桌面 1440，装修器中的 buyer 移动预览不构成 ERP 手机版。聚焦契约为 `node MAPstore/webfront/apps/erp/src/lib/t02-erp-auth-bootstrap.contract.mjs`。本轮真实证据 `/tmp/map-t02-erp-desktop-auth-20260911/evidence.json` 中 ERP 登录 8 项全部通过，装修器/活动/售后三页均实际执行；页面级仍有 3 个按钮 44px 断言失败和活动页 h1 语义失败，未将其伪报为全页通过。未部署、未真实扣款、未执行 Git。

T02 ERP 页面复核修复：仅在装修器、营销活动、售后三页根节点下将实际按钮的最小盒模型统一为 `44x44`，保留 ERP 桌面紧凑布局与 `.erp-shell` 可见键盘焦点；活动页补充唯一可见语义 `h1`“营销运营”，不使用隐藏标题。聚焦契约为 `node MAPstore/webfront/apps/erp/src/lib/t02-erp-page-accessibility.contract.mjs`；T02 runner 的 ERP-only 真实复核会记录每个按钮的名称/bounding box、heading、overflow 及 console/page error。Shopfront、auth、其他页面、部署和 Git 均不在本次范围。

T02 ERP 的真实登录阻断契约 `t02-erp-auth-bootstrap.contract.mjs` 与页面可访问性契约 `t02-erp-page-accessibility.contract.mjs` 已接入 `MAPstore/webfront/scripts/verify-shop-development.mjs`，按直接执行契约配置，不附加 Node `--test`。随后接入差集审计确认的 5 个纯本地契约：T02 目录控件可访问性、T03 购物车抽屉视觉层级、T09 规格组合、T09 Offer 选择，以及 T08/T10 店铺 API。统一前端门禁现为 `56` 个 unit / `60` 个总组（`2` 个 typecheck、`2` 个 build）；首轮完整 runner 已执行 `8/60` 后在 `catalog-attribute-filter-contract` 的落后硬编码文案断言处失败，`51` 个后续组保留在 `not_run`，该失败历史不删除。随后将契约改为检查真实 `t("market.attribute")` 调用及 locale 键，并为 20 个缺失语言字典补齐本地化 `market.attribute` 与 `market.value`（含阿语），保留契约严格扫描 22 个支持语言。locale 修复后的完整 runner 在 `order-detail-contract` 处达到 `41/60`，仅将落后契约的 `tax_collected_cents` gate 对齐为当前 `detail.charges.tax` 权威字段后再次执行，最终在 `dduDisclosure` 旧标记处以 `41/60` 失败；`18` 个后续组原样保留在 `not_run`，不再继续放宽断言。此前两次 `8/60` 历史报告继续保留，完整回归仍不替代真实服务浏览器验收或生产验证。

## T02 商家目录分页真实触控验收（2026-09-11）

`MAPstore/webfront/apps/shopfront/acceptance/t02-merchant-directory-pagination.playwright.mjs` 会自动申请动态 loopback 端口，启动真实隔离 Platform/Catalog harness，并通过 `MERCHANT_DIRECTORY_SEED_COUNT` 写入显式标注的 active 商家租户记录，使目录真实分页出现；随后用系统 Chrome 在 1440px 和 390px 验证真实 API 分页、分页按钮 bounding box `>=44x44`、键盘翻页、当前页 live 语义、翻页后商家数据变化、URL 和横向溢出。脚本退出时只清理自己启动的进程，并写出带精确检查数的 `/tmp/map-t02-merchant-directory-pagination-*/evidence.json` 与截图。该验收不调用 mock、`route.fulfill`、生产数据、ERP、支付或部署；390px 仅代表买家 Shopfront。

## T03 Shopfront 搜索结果语义 P1（2026-09-11）

Shopfront 搜索页已修复“精确 SKU 查询结果计数为 0，但 fallback 又展示同一商品”的矛盾：主搜索结果只使用带 URL 条件的真实 Catalog 响应；零结果保留查询条件并单独标记为 `data-search-state=empty`，相关推荐使用不携带 `q`、品牌或动态筛选的独立目录请求，放入 `data-search-state=suggestions` 区域，不计入搜索结果、不显示搜索命中依据，也不触发搜索结果点击埋点。搜索故障使用独立 `data-status=error` 并支持真实重试。契约、Shopfront typecheck 和真实隔离 API + Chrome Playwright 1440/390 验收共 `38/38` 通过；当前隔离 Catalog 对 `T06V-RED-EXACT` 的真实响应是 `200 + total=0`，因此验收确认它不会被相关推荐冒充命中，另用真实商品名查询验证命中。命令、证据和六张截图见 [T03 搜索结果语义报告](docs/shop-development-t03-search-results-20260911.md)；未部署、未扣款、未修改后端 Catalog、ERP、全局 consent 或 T02 runner。

## T11 同款商品归并治理（2026-09-11）

平台主档与 Offer 的同款关联现支持可审计的 GTIN、品牌 + MPN、平台人工绑定三类依据；标题相似不会自动合并，精确商品/SKU/变体保持独立。平台 ERP 仅提供桌面治理入口，归并与解除均要求平台权限、原因、操作者、前后快照和 `expected_version`，并发版本冲突 fail-closed；治理历史使用独立 append-only 表，不重复既有 Offer 审批历史。Shopfront comparable offers 按真实商品/变体和同一证据签名过滤，不跨商家或混入其他 SKU。真实 PostgreSQL 专属测试 `1 passed`，治理后端测试 `2 passed`，自包含真实 Chrome runner `11/11`（ERP 1440/390 桌面边界与 Shopfront API），证据 `/private/tmp/map-t11-identity-links-1789126447608/evidence.json`；未部署、未扣款、未提交 git。

## T15 异常信号持久化与 dispatcher 收口（2026-09-12）

四类商城异常出口（Catalog 搜索、Order 物流/税费报价、ERP 店铺发布、支付未知状态）通过可信 tenant claim 使用 ERP 专用会话写入 ERP-owned `erp_t15_signal_outbox`，不会提交或回滚调用方业务事务。`0209` 将完整 `event_digest` 纳入 `(tenant_id, signal_kind, event_digest)` 唯一边界，`event_key` 仅为最长 255 字符的展示值；租户输入与数据库 `String(36)` 一致，长 key 不会发生前缀碰撞。写入状态明确区分 `write_failed`、`commit_unknown` 和 `persisted`，commit 未知时只在服务端查询确认 receipt 后才宣称持久化。

无数据库上下文时仍输出 `non_persistent_degraded`；数据库写入失败或 commit 未知均 fail-closed，不宣称 exactly-once。T15 dispatcher 默认单条领取，最多允许 16 条小批量，并强制 `adapter_timeout_seconds * batch_size < lease_seconds`；每行 adapter 调用必须在 lease 内完成，超时即进入重试，且强制传递完整 `event_digest` 幂等键。dispatcher 拒绝未知数据库方言和已有调用方事务，不替调用方 rollback；`processing + NULL locked_at` 会恢复为 pending/dead，重试使用基于 digest 的确定性 bounded jitter。无 adapter 的长驻 worker 直接以 unhealthy 非零退出。SQLite 定向 `19 passed`，真实随机 PostgreSQL 定向 `22 passed`，其中包含调用方 schema 与 ERP owner schema 分离的真实 claim/幂等验收；测试见 `backend/tests/test_t15_signal_outbox.py` 和 `backend/tests/test_t15_signal_dispatcher.py`，证据按实际执行命令记录在 `docs/shop-t15-observability-review-20260912.md`。

## T17 安全与可观测性门禁（2026-09-12）

当前迁移 head 为 `0210`（父版本 `0209`，共 `201` 个 revisions）。T17 随机 PostgreSQL schema 会预先建立空的 schema-local `alembic_version`，且隔离连接的 `search_path` 只包含本次临时 schema，避免历史 migration 的未限定对象检查回退读取 `public` 并错误跳过 fresh 建表迁移；`pg_catalog` 系统对象仍按 PostgreSQL 规则隐式可见。此修复不改变业务 migration，也不放宽 fail-closed、回滚或 dump/restore 门禁。

T17 当前迁移/回滚发布准备门禁以 `0210` 为 head、`0209` 为父版本，并记录真实 revision 总数 `201`。`backend/scripts/t17_migration_release_gate.py` 从 Alembic 图动态确认唯一 head，同时把尾部历史专项固定拆为四组真实版本对：`0206 -> 0207 -> 0206`（quote/ownership）、`0207 -> 0208 -> 0207`（outbox ownership）、`0208 -> 0209 -> 0208`（digest ownership）、`0209 -> 0210 -> 0209`（offer identity ownership）。每组回到自身父版本后再独立升到 head 做断言；head downgrade 遇 `0210 ownership is ambiguous; refusing downgrade` 作为预期 fail-closed 记录，不错误标记为 `0209`。该 gate 只接受本机 `127.0.0.1:55439/postgres`，并继续保留定义、所有权、历史状态、分支合并及至少 3 轮真实 custom `pg_dump/pg_restore` 检查；任一异常均 fail-closed。未部署生产、未删除真实环境数据，`production_backup_completed=false`，本地 dump 不代表生产备份已完成。

T17 当前 gate 的机器可读事实以 `/private/tmp/map-t17-migration-release-0207-final2-20260912/release-manifest.json` 为准；缺失 `T17_MIGRATION_DATABASE_URL` 的负向命令必须非零退出并生成 `gate_passed=false` 的 fail-closed manifest。该门禁不部署生产、不扣款、不退款。

商城平台入口、Catalog、Order、ERP 现已统一生成/传递 `X-Request-Id`，公开网关和服务异常返回结构化 `error.code/message/request_id`，并保留兼容的 `detail` 字段。既有 ERP 审计记录自动写入当前请求 ID 元数据，健康检查 `/healthz` 保持进程存活语义，就绪检查 `/readyz` 继续真实检查本服务数据库与 Redis 依赖，依赖失败返回 503，不伪造 ready。T17 专属后端测试 `6 passed`，ERP `typecheck` 通过，真实隔离 Playwright `36 checks` 通过；证据由 `backend/tests/t17_observability_real_harness.py` 生成到 `/private/tmp/map-t17-observability/`，覆盖 Shopfront 1440/390 与 ERP 桌面 1440；本项未部署、未扣款、未提交 git。

T17 安全响应头门禁：后端与本地 Vite 浏览器入口统一提供 `nosniff`、CSP、`X-Frame-Options` 和 Referrer-Policy；HSTS 只在生产环境启用，本地 HTTP 不伪称安全传输。错误消息、校验问题和网关错误会脱敏，不返回堆栈、数据库 DSN、JWT、secret 或内部路径；成功的 storefront preview frame 保留明确同源/allowlist 的 CSP 嵌入契约，错误 preview 仍 fail-closed。真实浏览器证据逐项检查 Shopfront 1440/390、ERP 桌面 1440 和 API 错误响应头。
T17 限流依赖也 fail-closed：Redis 连接或限流脚本异常统一返回结构化 `503 service_unavailable`，透传当前 `X-Request-Id`，不把连接串、凭据或异常堆栈返回给客户端；健康 Redis 的正常放行与 `429` 窗口行为保持不变。平台、Catalog、Order、ERP、Support 的 CORS 预检均允许 `X-Request-Id` 与 `X-Correlation-Id`，来源仍严格使用配置白名单，不允许通配来源。
T14 后端运营闭环补充：商家 ERP 的退款批准/拒绝和退货批准/拒绝均在现有 Order 事实成功后写入 ERP `ErpAuditEvent`，保留申请原因、决定原因、操作者、时间、订单与实体 ID；Order 退款批准 RPC 和退款 DTO 同时暴露权威审核人/时间/审计摘要。内部退款/退货决策拒绝空操作者，平台全局审计额外记录实际卖家租户。数据仍来自 `RefundRequest`、`ReturnRequest`、`ProductReview`、订单履约与 Catalog 低库存事实；没有新增争议实体或商家服务评价模型。SQLite 相关 T14 定向回归与现有 PostgreSQL 专项作为本地证据，未部署、未真实扣款。

T17 的历史迁移门禁证据已随 head `0206` 完成本机隔离 PostgreSQL 终验：revision 扫描确认 `197` 个迁移无重复、单一 head `0206`；gate 实际验证 fresh -> `0206`、历史 `0191` -> head、`0203/0203b/0204s -> 0204 -> 0205 -> 0206` 分支汇合、`0205 -> 0206` 双次幂等升级、`0206 -> 0205` 适用 downgrade、`0203b -> 0202`、`0201 -> 0199`、head downgrade fail-closed、关键表/列/版本、custom `pg_dump` -> 新 schema `pg_restore` 及恢复后复验；全部临时 `t17_*` schema 已清理。共享当前工作树随后包含 T12 migration `0207`（`0206 -> 0207`），其发布前 ownership-marker/schema/backup provenance preflight 与歧义时 fail-closed downgrade 处理见 `docs/shop-t12-postfix-risk-review-20260912.md`。最终 manifest 为 `/private/tmp/map-t17-migration-release-0206-final3-20260911/release-manifest.json`，其中 `gate_passed=true`、`production_backup_completed=false`、`deployed=false`、`real_environment_data_deleted=false`。缺失 `T17_MIGRATION_DATABASE_URL` 的负向 manifest 为 `/private/tmp/map-t17-migration-release-0206-no-url-20260911/release-manifest.json`，按预期非零 fail-closed。此前 gate 的 `0204` 硬编码、临时 schema 生命周期和旧 downgrade 文案匹配已修正于 T17 验证脚本；未修改业务 migration。全链 SQLite Alembic 不作为生产门禁，既有 `0203` SQLite `ALTER COLUMN ... DROP DEFAULT` 限制仅记录为测试后端限制。未部署、未删除真实数据、未真实支付或退款。

README 同步记录（2026-09-11 历史 T17 事实，当前共享 head 已推进）：T17 发布迁移链证据覆盖 `0198 -> 0199 -> 0200 -> 0201 -> 0202 -> 0203/0203b/0204s -> 0204 -> 0205 -> 0206`。在本机 loopback PostgreSQL `127.0.0.1:55439/postgres` 的隔离 schema 中，`197` 个 migration revision 无重复且唯一 head 为 `0206`；最终 gate 覆盖 fresh/历史 `0191` 升级、分支合并、`0205 -> 0206` 双次升级、`0206 -> 0205` 与其他适用 downgrade、关键表/列/版本、custom `pg_dump` -> 新 schema `pg_restore` 和临时 schema 清理。当前共享工作树另有 T12 migration `0207` 作为 `0206` 后唯一 head，相关 ownership 与 downgrade 边界见 `docs/shop-t12-postfix-risk-review-20260912.md`。最终证据是 `/private/tmp/map-t17-migration-release-0206-final3-20260911/release-manifest.json`，`gate_passed=true`；缺 URL 证据 `/private/tmp/map-t17-migration-release-0206-no-url-20260911/release-manifest.json` 为非零 fail-closed。上述均为本地隔离 PostgreSQL 证据，不是生产备份、部署、生产数据删除、真实支付或真实 provider 验证；全链 SQLite Alembic 不作为生产门禁，`0203` SQLite 不兼容仅记录为测试后端限制。

T17 性能与构建门禁：真实 `npm run build` 产物由 `backend/tests/t17_performance_gate.mjs` 分析重复 chunk、超大 JS/CSS/图片和 source map，并在本地 preview + 真实 API 服务上记录 Shopfront 首页/搜索/商品/店铺的 1440/390 资源传输、LCP/CLS/长任务、关键图片优先级，以及 ERP 桌面指标。最终本地报告 `48` 项 gate、`9` 张截图通过：Shopfront 最大 JS `171666 B`、CSS `82053 B`，ERP 最大 JS `172105 B`、CSS `37519 B`；无 source map/重复 chunk，首页 hero 在桌面/390 均为 high priority。阈值仅为本地 release gate，不代表生产 SLA；报告写入 `/private/tmp/map-t17-performance/evidence.json`。

错误契约保留安全的业务 `reason/path` 等结构化字段，但 validation 只返回 `type/loc/msg`，不回显 `input/ctx`；DSN、JWT、token、secret、敏感字段和 Unix/Windows 内部绝对路径均被过滤。

> **2026-09-10 商城规划并行实施中（本地）**：按 [开发任务与 Codex 提示词](docs/shop-development-plan-with-codex-prompts.md) 推进装修发布、编辑器、真实数据边界及目录治理。首页新增实际生成并纳入项目的纸艺跨境装饰素材，沿用真实商品货架和现有本地化导航；图片不代表在售商品或履约承诺，来源与提示词见 [视觉资产记录](docs/shop-visual-assets.md)。本条仅记录开发状态，不表示本轮改动已验证或部署；原有上线能力以下方发布记录为准。

> **2026-09-09 自营测试商品**：用户明确仅用于测试后，保温杯、负重背心、阻力带已上架，共 12 个可切换 SKU（3 个容量、3 个负重、5 个单条阻力带及 1 个整套）。SKU 分别配置测试售价与库存，含低库存和缺货场景，标题标注“测试”。主图与 SKU 图使用 `/v1/shop/images/{id}` 同源接口；图片为系列 AI 示意图，规格、价格、库存为测试数据。详见 [记录](docs/phase4/releases/20260909-three-product-correction.md)。

> **2026-09-09 Admin / ERP 大屏一期（已上线）**：Admin 新增 `/admin/screen` 全商城经营指挥中心，最终镜像 `map-api:screens-phase1-20260909`；26 项后端回归、42 项公网门禁、真实浏览器与全平台店铺集合核对通过，[交付与回滚记录](docs/phase4/releases/screens-phase1-20260909.md)。覆盖交易趋势、店铺状态与库存、购物事件、退款/入驻/提现待办及支付通道配置；ERP `/erp/screen` 保持当前店铺经营视角。两端均为桌面端，支持全屏、60 秒自动刷新、暂停、重试和业务入口。验证脚本：`webfront/scripts/verify-marketplace-screen.mjs` 与 `MAPstore/webfront/scripts/verify-operations-screen.mjs`，覆盖桌面/全屏、筛选、故障恢复与权限；发布脚本及公网资源哈希门禁见 `docs/phase4/releases/screens-phase1-20260909/`。平台总览与店铺列表在平台管理员授权后显式设置跨租户只读查询上下文，避免管理员所属租户影响全商城可见范围。平台数据仅使用现有平台管理员接口，金额明确为未换汇合计，事件不冒充转化率，店铺列表不误用买家租户归属做卖家销售排名。

> **2026-09-09 ERP 经营大屏（已随一期上线）**：新增 `/erp/screen`，入口位于工作台及「管理与分析」。ERP 与 Admin 均为桌面端产品，不提供手机版；大屏沿用 ERP 1024px 最小宽度。深色桌面指挥中心展示 30 日经营指标、7/14/30 日趋势、履约状态、库存、风险待办、畅销商品与渠道连接；支持全屏、每分钟自动刷新、暂停、手动重试、每日明细及权限内业务下钻。复用现有五个 ERP 只读接口，缓存按店铺隔离；未知/失败不显示为零。趋势 `orders` 实为销售件数；金额接口未返回币种，页面不声明币种或汇兑结果；利润为扣采购成本的预估值。 验证：`cd MAPstore/webfront && npm run typecheck --workspace @map/erp`、`npm exec --workspace @map/erp -- vite build --outDir /tmp/map-erp-screen-build`；本地运行 `node MAPstore/webfront/scripts/verify-operations-screen.mjs`（需 Playwright，可通过 `MAP_PLAYWRIGHT_MODULE` / `SCREEN_UI_CHROME` 指定运行时），覆盖趋势、全屏、桌面窗口溢出、故障与零值区分、恢复及账号权限；测试使用拦截夹具，不代表生产数据验收。

> **2026-09-09 多自营商城发布**：发布前修复会话刷新错误回到第一家商城，新增保持目标商城的回归测试。生产发布采用现网 API 镜像固定基底和符号级补丁；只应用 Platform 的 `0192` 字段/回填，不推进其他服务版本。当前发布与验收进度见 [交付记录](docs/phase4/releases/erp-multistore-20260909.md)。

> **2026-09-08 追加发布**：当前 16 件商品已支持 22 语种名称/说明，中文搜索与购物车语言切换通过公网验收。新版账户页已上线，支持桌面/手机布局、密码显示和注册提示。Catalog 当前镜像为 `map-shop-catalog:account-language-06345b7b`；[发布与回滚记录](docs/phase4/releases/20260908-product-language-account.md)。

> **2026-09-08 发布状态**：新版 Marketplace 已切换至生产域名，Stripe/云途保持沙盒。
> 同一测试订单已完成真实支付、签名回调重投、云途运单/PDF/预报和全额退款，部署后 owner
> 数据库与供应商回查通过。商品目的国定价已修复：Catalog 直接读取自己的市场价格表，
> 不再依赖未配置的自身 RPC；配送分区和税规继续调用 Order。详见下方当日发布记录。
> 评价回归同时发现历史写入使用买家租户、聚合却按卖家租户过滤：评价改为使用 Order
> 验证的购买行卖家；买家查看自己的跨店评价严格按 JWT 用户过滤。发布前核对现网评价为 0 条，无需迁移历史评价。

<div align="center">

**独立 X 应用：跨境多商家电商 · Agent 为同仓可选产品**

[![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)]()
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688.svg)]()
[![CI](https://github.com/QiShengZhao/MAP/actions/workflows/ci.yml/badge.svg)](https://github.com/QiShengZhao/MAP/actions/workflows/ci.yml)
[![Compose](https://img.shields.io/badge/Compose-VPS%20分服务-2496ED.svg)]()
[![License](https://img.shields.io/badge/License-MIT-green.svg)]()
[![Tests](https://img.shields.io/badge/tests-255%20files-0A9EDC.svg)]()

> 电商三端协同（平台 / 商家 / 买家）可独立构建、部署和运行；独立 Agent 仅通过认证的内部 MCP 可选接入

> **当前交付快照（2026-09-05）**：电商 X 应用由 Platform 认证/网关及 `shop-catalog`、
> `shop-order`、`shop-erp`、`shop-support` 组成，各自使用独立 PostgreSQL。电商发布、就绪探针和
> 交易链路不依赖 Agent、Workflow 或 Agent Console；`agent/` 是同仓但独立的可选产品，本轮不改动。
> 本文以仓库当前 `main` 和现网 Compose 为准，历史规划章节仅记录决策背景。

[快速开始](#-快速开始) · [这是什么](#-这是什么) · [核心能力](#-核心能力) · [商城前台](#-map-shop-商城前台) · [架构](#-架构总览) · [一期/二期/三期/四期](#-一期说明与二期三期四期规划) · [部署](#-部署) · [API](#-api-速查)

</div>

---

## 统一前端 v5 本地回归（2026-09-12）

统一 runner 已接入 `sparse-discovery.behavior.test.mjs`。本轮 v5 `scope all` 已通过 `61/61`：`57 unit + 2 typecheck + 2 build`，`not_run=[]`；报告与完整 stdout/stderr 分别为 `/tmp/map-shop-luna-full-release-final-20260912-v5.json` 与 `/tmp/map-shop-luna-full-release-final-20260912-v5.log`。对完整 log 扫描 `24678`、`WebSocket server error`、`dependency re-optimization` 均为零命中。v4 的 `60/60` 报告继续保留在 `/tmp/map-shop-luna-full-release-final-20260912-v4.json` 及对应 log。该结果是本地前端回归证据，不代表真实服务浏览器验收、生产部署或支付验收。

## 统一前端回归的 Vite 测试隔离（2026-09-12）

`MAPstore/webfront/test/vite-test-server.mjs` 是本地组件/契约测试的唯一 Vite SSR 启动入口：测试实例显式关闭 `hmr`、`ws` 和文件 watcher，并为每次实例创建可写的临时 `cacheDir`，关闭时清理缓存。Shopfront/ERP 的 `vite.config.ts` 仅在 `MAP_VITE_TEST=1` 时读取该测试缓存配置并关闭 Vite HMR；普通 `npm run dev` 不设置此变量，因此生产开发行为、代理 WebSocket 和固定开发端口保持不变。

`scripts/verify-shop-development.mjs --scope unit` 为每个检查注入独立临时缓存目录；`typecheck` 和 `build` 也使用同一隔离环境以避免跨检查依赖优化。测试日志保持原样输出，不通过过滤 stderr、降低断言或忽略退出码来掩盖问题。固定 `24678` 的来源是此前未关闭 HMR 的 middleware-mode Vite 实例；若受限沙箱仍报告端口/缓存警告，应记录原始 stderr、进程和具体启动点，不能标记为通过。

## 📌 这是什么

本仓同时包含多租户 Agent 产品与跨境多商家电商 X 应用。两者共享仓库，但运行时边界独立：电商核心由 Platform 认证/网关及 Catalog、Order、ERP、Support 四个业务服务组成，可独立构建、部署和运行；独立 Agent 只能作为可选消费者通过认证的 Compose 内网 MCP 读取电商事实，不持有商品、订单、支付、库存或履约 Authority。

**两层关系**：

| 层 | 是什么 | 交付物 |
|---|---|---|
| **Agent 基座** | 平台内核：鉴权租户、Run 编排、工具沙箱、HITL、成本与审计 | `/v1/runs` · Worker · 审批 · 记忆 · Skill · Agent Client / Desktop |
| **X 应用（电商）** | 独立经营面：商品 / 订单 / 履约 / 支付 / ERP / 客服；不要求 Agent 可用 | `/store/` · `/erp/` · `/admin/` + `api` / `shop-*` 微服务 |

**电商三端**（X App 入口）：

| 端 | 角色 | 入口 |
|---|---|---|
| 🛠 平台管理端（Admin / Console） | 商家审核/管理、资金提现、支付通道、Token 计费、平台运维、日志管理、用户管理 | `/admin/` |
| 🏪 商家后台（ERP） | 当前店铺经营；平台身份不会解锁平台治理或 Agent 模块 | `/erp/` |
| 🛒 买家商城前台（Storefront） | 跨境商品浏览、加购、下单、支付、工单 | `/store/` |

**适合谁**：需要独立跨境电商三端，或另行采用可治理 Agent 自动化能力的团队；选择电商不要求同时部署 Agent。

**平台解决的核心问题**：

| 痛点 | 本平台的答案 |
|---|---|
| 高风险自动化操作不可控 | HITL 人工审批闸门 + 声明式风控引擎 + gVisor 沙箱 |
| 模型/运营成本失控 | 三级预算硬熔断 + EWMA 烧钱预测 + 成本选路 |
| 出问题无法追溯 | RunEvent 全链路审计 + OTel Tracing + 审计回放 |
| 长任务崩溃丢进度 | RunState 检查点 + 崩溃续跑 + pause/resume |
| Agent 无长期记忆 | 会话摘要 + 分级长期记忆 + 检索注入 + memory 工具 |
| 多商家数据串台（X App） | 应用层过滤 + PostgreSQL RLS 双重兜底 |
| 商家/商品/订单耦合（X App） | 微服务拆分：catalog / erp / order / support 独立部署 |

---

## 🛒 MAP Shop 商城前台（Storefront）

面向跨境买家的**游客免登录也可下单**的商品商城，由后端当作静态资源统一托管。源码是 **React SPA**（`MAPstore/webfront/apps/shopfront`），vite `base=/store/`，构建产物落入 `MAPstore/static/store/`；原 `webfront/apps/shopfront` 与 `backend/app/static/store` 目录已经删除。旧 URL `/shopfront/` 仍 **301** 到 `/store/`。

**产品方向更新（2026-09-07）**：Shop 定位为跨境综合零售、多商家平台，原品类主题精品店定位及其视觉叙事已废止；旧设计文档不再作为品牌要求。见[商城平台化重构建议](docs/shop-marketplace-reconstruction.md)。已发布能力包括：移除 Shop 旧品牌文案与主题命名，改用 `marketplace.css`；首页采用分类侧栏和真实商品货架，导航以搜索、分类、优惠、比较、收藏和订单为主。商品/搜索/分类页支持服务端分类、排序与分页，商品页新增目的国运费及工作日时效试算，结账初始带入本机选定国家。登录买家的保存搜索由 Catalog 服务端按账号/租户持久化，游客保存搜索与最近浏览仍仅保存在本机；保存搜索保留查询、类目、品牌、动态属性、币种、库存、评分、价格和目的地条件，并支持刷新/新标签恢复、重命名、删除和重复幂等，服务故障不回退为假账号数据。最近浏览保留商家上下文；比较页增加后端已有结构化属性逐项比较。后续本地阶段已补齐商家目录及带卖家身份的全商城商品搜索、币种筛选和数据库统一排序。分组购物车、商品核验、库存/评分筛选和平台审核主档与精确 SKU 报价关联均已部署；结账仍按卖家/币种分别进行，不提供跨店合并支付。

重构建议已补充 AliExpress、京东、eBay、Etsy、Zalando 与 TikTok Shop 的能力参考，覆盖服务标签、送达预期、收藏回访、卖家信任、类目决策与商品内容，并注明实施顺序和效果指标；对应落地范围以本节及重构文档的实施记录为准，其他能力仍为待评估建议。

**部署前验证记录（2026-09-08，历史）**：本地类型检查、构建和七项前端门禁已通过；本地预览已验证真实目录、商品图、目的国运费试算和本机回访记录；390px 视口横向溢出已修复，并验证阿拉伯语 RTL。部署前公开搜索带 `q=keyboard` 曾返回 500；搜索迁移与生产切换后，单店/全商城同一查询均返回 200、1 件商品。当前状态见[当日发布记录](docs/phase4/releases/20260908-marketplace-preflight.md)。

- **入口**：`/store/`；生产裸域 `metaflowing.com` 以固定 `308` 保留路径和查询参数跳转到 `https://www.metaflowing.com`，不反射 Host；商城、Admin 与 ERP 的入口/SPA 深链显式支持无响应体的 `HEAD` 探测
- **入口配置修复**：`sh backend/deploy/repair-caddy-apex.sh /etc/caddy/Caddyfile` 用于修复 Caddy 中历史遗留的两条裸域停用 `404` 规则；先备份、验证候选配置并检查并发修改，再重载，重载失败恢复备份。它不修改其他虚拟主机、DNS 或浏览器设置；重载后必须从源站和公网检查跳转路径/查询参数及实际页面，不能用容器 healthy 或 HTTP 200 代替浏览器可用性验收。
- **2026-09-08 入口故障排查**：12:59 UTC 已在生产 Caddy 恢复裸域 `308`，源站与公网均验证保留 `/store/?lang=zh-CN&probe=apex`；回滚备份为 `/etc/caddy/Caddyfile.before-apex-redirect.uIotMM`。随后同机对照：www 首页与 ERP 直连均 `200`，经当时启用的系统 HTTP/HTTPS 代理 `127.0.0.1:7890` 均 CONNECT 成功后 TLS 超时。用户指定直接修改 FlClash 后，已通过其附加规则界面保存 `DOMAIN-SUFFIX,metaflowing.com,DIRECT` 并重启核心，运行 YAML 确认此规则排第一；首次复测代理路径仍有 TLS 失败。14:38 UTC 再次显式经 FlClash HTTP 代理验证，官网、ERP、Admin、`www` 与 `shop` 商城入口及各自抽查的脚本均返回 `200`，裸域仍以 `308` 跳转到正式 `www` 域名；该显式代理测试不依赖 macOS 代理例外。系统代理当前开启，例外列表已保存但通配域名误写为 `*.metaflowing.comz`，不能视为有效的子域名例外。浏览器恢复尚未验收：电脑控制工具无法取得 Chrome/FlClash 窗口，已请求用户保持解锁并打开窗口。历史旧域名不作为本次恢复入口。
- **技术**：React + react-router + TanStack Query + Tailwind；SEO（JSON-LD / sitemap / SSR 兜底）。`/store/*` 由 Platform 网关转发给 Catalog，Catalog 镜像显式携带 `MAPstore/static/store`，避免服务健康但买家入口因缺构建产物返回 `404`
- **SEO / AI 索引**：`/llms.txt` 保持纯文本五段结构，品牌简介稳定在 100–150 字符合同内，分类、商品、指南和内容页均从真实数据动态生成
- **品牌图标**：页头、页脚、favicon 与社交分享图统一使用原创四色 `M` 几何标，替代旧“青”字印章；四色分别表达发现、选择、交易与履约
- **i18n**：22 语种字典在 `MAPstore/webfront/apps/shopfront/src/i18n/`；导航、商品、购物车、结账、DDU/DAP、配送披露以及加载失败/重试等上线关键键均逐语种本地化，门禁会校验 22 个 locale、占位符一致性并拒绝 worldwide/190+/220+ 或未经验证的累计订单量承诺；首页信任条只陈述 22 语种、安全托管结账与支持地区的追踪配送，非关键缺词才回退英文；`ms` / `he` 已完成完整字典，不再是英文占位
- **装修主题故障隔离**：店铺装修主题是可选视觉增强。`/v1/shop/storefront/theme` 的短暂读取失败只会回退基础主题，不再显示全局“页面加载失败”提示或中断买家浏览、加购与结账；商品、价格、库存、配送和支付等交易数据失败仍保持各自明确、可重试的错误状态。
- **语言与配送目的地**：22 种界面语言与受控配送目的地在 `i18n/markets.ts` 显式对齐；可结账目的地仍须与服务端 `/v1/shop/zones` 实时取交集。`US`、`CA` 等代码表示国家，`HK`、`MO`、`TW` 分别建模为中国香港特别行政区、中国澳门特别行政区和中国台湾地区，界面不将它们展示为国家。两位代码只用于地址、承运、报价与税费接口的目的地识别，不改变行政层级；澳门是否可结账仍由服务端配送分区决定。覆盖英语、简繁中文、日语、韩语、德语、法语、西语、葡语、意大利语、荷兰语、俄语、波兰语、瑞典语、土耳其语、阿语、泰语、越南语、印尼语、印地语、马来语和希伯来语的主要国家/地区。结账使用受控配送目的地下拉，服务端配送分区不可用时禁止继续报价；语言支持不等于未经验证的承运线路或支付方式承诺。
- **真实数据**：商品/分类来自电商微服务 `GET /v1/shop/products`、`/v1/shop/categories`；支付用 Stripe + Waffo；履约由 `shop-order` 与 `shop-erp` 持有并接入云途/17TRACK，工单归 `shop-support`
- **商品优先买家路径**：首页围绕搜索、分类侧栏、营业商家入口以及新品/特惠/评价商品货架组织，不再把官网式视频/编辑/社交长页放在进店首屏；无效分类明确显示空状态。商品详情的价格、库存、图片、规格和吸底加购统一绑定当前 SKU，购物车按卖家和币种分组，结账在无有效运费报价时禁止提交并保留真实错误。
- **商城首页信息层级**：首页是平台交易入口而非单一商店的品牌页：主视觉使用内置 ImageGen 生成的多品类资产 `marketplace-multicategory-v1.png`，只表达平台活动氛围，首屏同时提供真实分类、商品/品牌/店铺搜索；其后固定呈现配送目的地、费用确认、商家入口与商品比较等真实能力，再进入新品、优惠和评价货架。商品卡继续以真实商品、卖家、价格、评价和库存数据渲染，不制造折扣、销量、配送时效或保障承诺。首次分析同意保持明确的允许/拒绝选项和随时撤回能力，但以紧凑文档流选择条呈现，不遮挡或抢占商品发现首屏。
- **支付方式读取与下单门禁**：`GET /v1/shop/payment-methods` 按精确国家/币种以及结账购物车的实际商品提供方返回真实可受理方式：实体商品仅展示 PaymentChannel 实际选中的收单方（例如 Stripe card）；数字商品的 Waffo 路径必须通过本地凭据与具体远端商品的只读预检，绝不把它伪装为 Stripe card。商城提交订单前必须等待该 Order-owned 查询成功且至少返回一个有 code 的方式。Order API 也会在创建 `CheckoutSaga` 或占用库存之前，重复校验同一目的地的真实收单方和至少一个受支持方式，或预检具体 Waffo 商品；直接调用 API、收单方读取异常、空方式或不可读 Waffo 商品都以 `502` 失败关闭，不留下订单、Saga 或库存占用。Waffo 后续建收银台的网络错误会统一转为可补偿的 `WaffoError`，与 Stripe 失败一样释放已占库存，而不会遗留不可识别的传输异常。加载、错误或空结果都会显示可重试的本地化不可用状态并禁用提交，不会由界面语言、配送分区或旧 Provider 猜测可支付性；当前可配送国家与可支付国家独立治理。`npm run verify:payment-availability --workspace @map/shopfront --prefix MAPstore/webfront` 会检查提交守卫、空结果提示与 22 语种关键购买路径词条。
- **问答身份真实性**：买家可对目标店铺的商品提问和回答，店铺租户从商品/问题事实解析而不误用买家账号租户；公开回答端点始终写入 `buyer` 身份，忽略客户端伪造的商家角色。
- **配送 SLA 与计价**：运费分区由 Order 服务持有并可在 Admin 的“运费分区”中配置；写入契约会规范化并校验 ISO-2 国家码、ISO-4217 币种、金额/重量和 SLA 区间。每个分区返回 tracked standard、处理/运输工作日 ETA 区间、计重费率、满额免邮门槛及可选的免邮最大重量。当前可重复执行的 `backend/scripts/seed_shop.py` 默认配置为 `United States · Tracked Standard`、US/USD、$14.99 首件（500g 内）、$6.00/kg、满 $125 且不超过 2kg 免邮、处理 2 天 + 运输 11–20 天（买家 ETA 13–22 天）。经营参数参考 Shopify 的分区/固定费率/免邮门槛模型与 eBay 的跨境标准时效、≤2 天处理建议；美国进口披露按 CBP 已取消全球 de minimis 免税的现行口径，因此不伪造 $800 豁免。
- **垂直库约束演进**：`backend/scripts/split_databases.py migrate` 是开发/受控切库工具，可幂等补齐归属表、列和索引，并为 PostgreSQL 既有表补齐模型中命名的 `CHECK` 约束；新增唯一键/外键仍走显式迁移，避免自动清洗或误改生产数据。已存在的 Order/ERP 电商库发布则只能使用 [`backend/scripts/commerce_schema_release.py`](backend/scripts/commerce_schema_release.py)：它只接受两条 owner 专用 admin URL，只对其显式 commerce 表集做增量 bootstrap、receipt guard、RLS、最小 runtime grant 与 verify，拒绝 `DATABASE_URL`/共享回退/Platform 或 Agent URL，绝不调用 `init_db`、全仓 `alembic upgrade head` 或 `schema-prune`。ERP 物理库遗留的 `erp_agent_*` 表会被报告为 unmanaged，既不建表、改表、授予权限，也不重写 RLS。Order 库因此与 `0154` 的运费非负及 SLA 区间约束保持一致。ERP 营销控制面的 11 张 Segment/Template/Campaign/Flow/Delivery/Event/Consent/Provider 回执表已全部显式登记为 ERP owner，并由拆库脚本导入模型元数据；支付成功事件不会再因目标物理库缺表返回 `500`，边界测试会同时阻止漏登记与 bootstrap 元数据遗漏。
- **上线配送与税费口径**：launch 配送区覆盖 `US/CA/GB/DE/JP/SG/AU/BR/ZA/AE`，商城界面支持的 22 种语言与配送国家分开治理，不能由语言自动推断物流可用性；每个目的地都在结账时以真实 Quote 确认。结算税规为 DDU/DAP，未接入关税/税费计算时不虚构税率或 de minimis 豁免，买家应被明确告知承运商可能在交付时收取进口关税、税费及报关费。Quote 返回 `tax.collected`、`due_on_delivery_cents` 与 `incoterm`，结算页仅在实际代收时显示已收税额，否则展示交付时可能收取的 DDU/DAP 说明，不把零显示为预付。上线关键配送/SEO 文案逐语种本地化，门禁拒绝旧的 worldwide/190+/220+ 或 prepaid claims。
- **生产配置边界**：`backend/scripts/seed_shop.py` 的默认 ORM 路径仅用于非生产演示；`ENV=production` 下无 `--production-config` 会 fail closed。生产路径通过 Order owner HTTP API 幂等核对/写入美国专属区、跨区域 launch 市场区及 DDU 税务规则，并通过 Catalog owner 的分页接口把跨区域销售商品从单一区域绑定中安全解绑；未知旧分区会先阻断，不能靠自然顺序命中。先运行 dry-run，实际写入必须同时传 `--apply` 与 `SHOP_CONFIG_APPLY=1`，写入后脚本重新 GET 校验批准的 10 个 launch 市场、分区无重叠、DDU、无 de-minimis waiver 及商品无残留单区绑定。
- **结算失败关闭与端到端幂等**：结算失败会保留购物车并展示真实错误，不再生成前端伪订单；商品、规格、店铺、目的地区域和只读 bundle 展开会先完整校验，无效请求既不写入 `CheckoutSaga` 也不消耗 `Idempotency-Key`，买家可用同一键修正后重试。有效结算才会在库存、优惠与支付副作用前预占并校验请求摘要，同键同请求重放原响应、同键异请求返回 `409`。Stripe 继续透传同一幂等键，Waffo 使用稳定外部流水号，支付或优惠失败会补偿已扣库存。
- **获客与转化闭环**：首页和页脚 Newsletter 均调用真实订阅接口，公开退订端点以非枚举响应同步本地 suppression 与 ERP email consent；买家可从页脚进入 `/store/email-preferences`，直接启用或停用营销邮件，页面不从 URL 读取邮箱，保持 `noindex` 并随商城 22 语种本地化。推荐有礼使用登录邮箱或用户输入邮箱并展示服务端稳定邀请码，不再使用硬编码邀请人或本地随机链接。页面行为、漏斗与下单统一复用同一匿名 session；Order 把 session 快照写入订单，只有支付服务端回调可产生 `payment_success`，并回填 `ShopSession.user_id/converted_order_id`、首末触点与收入。公开埋点拒绝客户端伪造支付成功，支付事实同时以幂等内部事件进入 ERP 营销域。Order 常驻任务会把超过 `SHOP_ABANDONED_CHECKOUT_MINUTES`（默认 60 分钟）的未支付订单以租户/订单幂等键发布为弃购事件，成功后才写本域 marker，ERP 不可用时留待下轮重试；扫描间隔由 `SHOP_ABANDONED_CHECKOUT_POLL_SECONDS`（默认 300 秒）控制。
- **促销与会员定价**：自动促销支持 threshold / step / BOGO / bundle / flash / member，非空 `stack_group` 内只取优先级最高的首个命中规则，exclusive 规则与其他自动规则互斥；优惠券使用次数按卖家租户更新。登录买家的会员等级由 Order 通过内部 RPC 读取 ERP `CustomerProfile`，不接受浏览器自报等级；ERP 不可用时 fail-safe 为不授予会员折扣，不阻断普通结算。
- **Stripe 收货国约束**：Stripe Checkout 只接收订单已校验的单一目的国，不再把整个分区列表传入后静默截断前 20 个；国家码会标准化、去重并按 Stripe Checkout 的地址枚举 fail closed，避免运费报价成功但托管收银台无法选择实际目的国。
- **库存副作用键边界**：Order 对“结账键 + 商品 + SKU”的完整业务身份做 SHA-256 后生成 Catalog 库存幂等键，稳定重放且始终满足 128 字符接口上限；不会因 UUID 组合过长让规格商品结账在库存扣减前返回 `422`。
- **多店铺上下文**：商家店铺 slug 从商品卡、详情、评价/问答、购物车、试算、支付一路传到订单；购物车可同时保存多店商品，每次结账仅提交选中的卖家与币种分组，后端再次校验目标店铺，避免跨租户串单。登录买家和持游客查单凭证的买家均可在 `/store/orders` 查看订单。
- **SPU/SKU 交易链路**：ERP 以商品主档（SPU）维护标题、图册、主价格和规格维度；无 SKU 时 SPU 库存生效，有 active SKU 时库存、安全库存和预警以 SKU 为权威，SPU 库存不重复累计。每个 SKU 独立维护规格组合、售价、库存、安全库存、图片与商城启用状态。商城商品页必须选中可售 SKU，购物车、运费试算和下单请求都会携带 `variant_id`，同一 SPU 的不同 SKU 分行结算并由 Catalog 原子扣减对应库存。
- **可见的 SPU/SKU 商品中心**：电商工作台商品列表直接显示每个 SPU 的 SKU 总数、可售 SKU、SKU 库存和商城就绪状态，并提供“管理 SPU / SKU”入口。规格矩阵按“维度=选项”构建（最多 5 个维度、单批 100 行），先预览，再逐行编辑编码/售价/库存/安全库存/启用状态或批量应用价格和库存，最后提交。前端在展开组合前检查数量，检查重复编码/组合、缺失维度及数值范围；失败保留草稿与错误说明，网络结果不明时需先核对刷新后的 SKU 列表。Catalog 通过单事务写入整批 SKU 与 SPU 维度，不再逐条 RPC 留下半批数据；已有 SKU 时禁止通过矩阵变更维度或顺序。同商品矩阵请求在 PostgreSQL 使用商品行锁串行化。详情支持 SKU/规格搜索、完整度筛选、缺图和库存提醒、安全库存编辑及删除确认；“完整”是编辑质量提示，不代表支付、物流、合规均已通过上架门禁。本轮是本地实现与回归，不代表已部署生产。
- **零售商品工作页**：商品详情由大弹窗改为独立工作页，按基本信息、商品图册、SKU 规格分区。`/erp/stock?product_id=<id>&section=overview|gallery|sku` 支持直达、刷新与浏览器历史导航；编辑值完整取自详情接口，不依赖曾经打开商品列表。分区切换与数据刷新保留编辑草稿，工作页的返回按钮在有草稿时确认放弃；关闭/刷新标签页时注册浏览器离开提示（受浏览器规则限制），草稿不持久化，不保证侧栏或浏览器前进后退保留未提交编辑。返回列表保留当前组件内的筛选状态，变更商品时重置 SKU 草稿/搜索/库存调整状态；详情加载失败明确提示并支持重试，不显示空白工作页。详情打开期间停止商品列表轮询，详情可手动刷新。
- **本轮产品边界：只做零售，不做批发**：融合竞品的商品组织、图文、多语言、SKU 选购与交易体验，不引入批发阶梯价、MOQ、RFQ、议价和账期。本轮试加的批发改动与未执行迁移已撤回，旧“B2B 定价”已移出侧栏及命令搜索；保留历史深链路由和后台模块，不删除历史业务数据。后续优化围绕搜索发现、规格选择、购物车结账、履约查询及售后零售链路展开，不以功能数量或竞品全部能力对等作为已完成声明。
- **搜索兜底**：自然语言导购查询复用真实 `/search` 与商品 API；无精确命中时展示新品/热门/优惠/礼物路径和热门商品，不把用户丢进空白结果页
- **商品目录维护**：`MAPstore/scripts/maintain_platform_catalog.py` 幂等维护平台自营商城目录；当前采用 Amazon Departments 式综合零售结构，视觉装修不参与业务分类，执行前默认仅预览，设置 `CATALOG_APPLY=1` 才写入
- **目录多语言**：`MAPstore/scripts/localize_platform_catalog.py` 补齐 22 语目录名；默认只审计缺失项，`CATALOG_LOCALIZE_APPLY=1` 时先在内存中生成并校验完整矩阵、全部批次成功后才持久化。所有译名均通过受治理内部模型路由并以 `catalog_translation` 记账，不调用公共翻译服务；线上展示始终读取已持久化结果
- **生产目录直写**：`MAPstore/scripts/direct_localize_platform_catalog.py` 使用本地静态电商词典生成缺失 20 语，完全不调用模型路由或公共翻译服务；通过 Catalog 内部 API 幂等写入、失效树缓存，并在写入后审计 135×22 完整性。可用 `CATALOG_LOCALIZE_ONLY=zh-TW` 对单一语言做窄范围修订
- **平台自营商品铺货**：`MAPstore/scripts/seed_luna_catalog_products.py` 从 19 个一级类目和 116 个子类目生成可审计的 135 行白牌商品清单（`MAPstore/ops/luna-catalog-products.json` / `.csv`）。脚本以 `source + external_id` 和稳定 slug 幂等调用 Catalog import/update API，每个分类直挂一个 active SPU、一个有库存的 active SKU，图片统一引用 `/store/products/catalog/<category-slug>.png`；设置 `CATALOG_APPLY=1` 并传 `--apply` 才会写入，完成后自动失效商品/分类缓存并逐类审计。图片分批交付时可用 `--category-slugs` 仅发布已有正式商品图的品类，防止无图商品提前上架。Catalog import/create 只接受显式 `stripe` / `waffo` 支付渠道；若历史 Luna 商品曾因导入旧逻辑落成 `waffo`，使用 `MAPstore/scripts/repair_luna_catalog_payment_provider.py`（默认 dry-run，`--apply` 还需 `CATALOG_APPLY=1`）按该 source 与 manifest 的 exact external_id 窄范围修复，缺失引用只报告、不创建商品。
- **商品上架与合规写入门禁**：商品 create/update/batch/import 在 Catalog owner 内对合并后的最终状态 fail closed 校验；active 商品必须同时具备大于 0 的售价和分类，且在主文案或任一语言译文声称 CE、FCC、RoHS、UN38.3 等认证时必须提交匹配的结构化、未过期证书，电池合规商品必须持有 UN38.3。未上架草稿可保留待核文案，但激活时必须重新通过同一门禁；`backend/scripts/audit_cert_claims.py` 与在线写路径复用同一套标志识别和类型归一规则，避免平台 facade、ERP、批量导入或历史扫描出现规则漂移。
- 平台批量创建/更新逐项委托 Catalog owner 的同一上架门禁并返回逐项结果；规格创建失败会补偿删除本次新建商品。仍被在售商品引用的分类禁止删除，需先下架相关商品，避免破坏可售目录不变量。
- **跨服务与渠道发布幂等**：ERP 供货导入以“租户 + 渠道 + 外部商品 ID”生成稳定 Catalog `operation_id`；Catalog 草稿先提交而 ERP 落库失败时，仅对本次新建草稿做条件补偿并原子清理幂等引用，重试仍只产生一件商品。Temu/TikTok 刊登在 ERP owner 先持久预留发布键：TikTok 同时向官方 create API 传稳定 `idempotency_key`；Temu 明确失败可安全重试，网络结果不明则进入 `reconcile_required` 并禁止再次 create，避免重复刊登。
- **Catalog 所有者读取**：公开商品列表在 `shop-catalog` 内直接批量读取本域 active SKU，不再通过 `catalog_client` 反向 RPC 自己；商品首次有规格后仍可正常返回列表，不会因未配置自调用 URL 出现 503。
- **渠道连接器所有者边界与状态**：ERP 的自有商城连接器通过 Catalog owner RPC 分页读取商品并写回多语文案/上架状态，通过 Order owner RPC 拉取订单；任一 owner 不可用时同步状态为 `unavailable`，不会把空结果伪报为已验证，也不会退回 ERP 跨库写。渠道页会列出已注册的电商连接器：`not_configured` 表示当前商户尚未保存可用配置，`configured` 表示配置已保存但尚未收到成功远端回执，只有 `connected` 才表示成功同步验证；未知遗留行和无真实 API 合约的渠道显示 `unavailable`、禁用同步并不透传其自报能力。`manual` 是显式的供应商跟进回调服务，不是商城/订单/库存连接器。外部平台发布会校验商品租户归属，批量库存同步只读取该租户已发布的渠道 listing，并以每批最多 200 个商品调用 Catalog 快照接口。
- **商城到工作台的真实投影**：自营库存同步把 Catalog 的 SPU/SKU `stock`、占用、可售、安全库存和启用状态写为带时间戳的只读渠道快照，不伪造 ERP 仓位；请求的非英文上架语言必须已有 Catalog 持久化译文，缺失即拒绝。Order 分页返回运单事实，工作台订单列表/导出使用这一 owner 分页契约并明确标记未完整的显式分页导出。APAC 支付方式可用性由 Order 按精确国家/币种和实际选中的收单方判定；ERP 不再用本地或 Stub provider 推断“可支付”。
- **电商工作台实时性与首屏负载**：React Query 在窗口重新聚焦和网络恢复时自动刷新；商品中心可见期间每 10 秒同步 Catalog，并显示最近同步时间和“立即同步”按钮。商城订单、库存/低库存、履约批次与售后申请等外部状态页每 15 秒刷新，标签页进入后台后停止轮询，兼顾运营时效与服务负载。ERP 入口仅保留认证、权限、导航壳和重定向，业务页以路由级 `React.lazy`/`Suspense` 按需加载；加载时保留已挂载的工作台壳，不改变既有路由、角色门禁或旧链接重定向语义。
- **库存一致性与未分仓投影**：商品列表、CSV 导出、Catalog 统计、低库存筛选/预警、补货紧急度和商品详情统一按实际销售单元计算；有 active SKU 时不再把 `SPU.stock=0` 误判为缺货。历史导入但尚未建立 ERP 仓位台账的商城库存会在库存页显示为“未分仓（商城库存）”，包含 SKU、可用、占用和安全库存；它是只读投影，不会伪造默认仓分配。支付后的订单库存 outbox 不允许以“无仓库”空结果伪装为 `sent`：首笔订单 RPC 会建立中性默认履约仓，按已提交的 Catalog 当前库存初始化 ERP 镜像并记录一条幂等流水，后续重试只读回同一流水，避免二次扣减。订单行的完整引用继续参与幂等 UUID 计算，但写入 `erp_stock_movements.ref_id` 前会对超长引用保存完整 SHA-256（不截断、不碰撞，严格适配 PostgreSQL `varchar(64)`）。商品详情在 ERP 图册为空时会回退显示 Catalog 主图，渠道分发状态与自有商城可售状态分栏表达。
- **目录导航**：公开分类树在客户端保留一级/二级关系；首页只展示一级部门，桌面端商城菜单使用“全部部门 + 当前部门二级类目”的双栏导航，分类页继续展示所属二级入口，避免 135 个节点被错误平铺
- **多端复用**：`MAPstore/webfront/apps/erp` 与平台侧 `webfront/apps/console` 共享设计令牌；Console 属于平台管理面，不迁入 X 应用目录

**首页模块**（`MAPstore/webfront/apps/shopfront/src/components/home.tsx`）：

| 模块 | 实现 |
|---|---|
| HomeSections | 紧凑标题、真实分类侧栏、新品商品网格；无大幅导购宣传区 |
| ProductShelf | 新品/优惠/有评价商品货架；接口加载、失败可重试与空状态分别展示；无重置倒计时 |
| CatalogControls | 商品、搜索、分类页沿用真实分类和排序 API，每页 24 件，URL 保留筛选/页码 |
| DestinationPicker / DeliveryEstimate | 公共配送区域提供国家选项；选定 SKU/数量/商家后的真实只读报价，区分估算和结账确认 |
| SavedSearches / RecentlyViewed | 登录买家保存搜索服务端按账号/租户持久化并稳定分页，游客保存搜索与最近浏览本机保存；删除/重命名/重复幂等，服务故障不显示假数据 |
| 多语言 | 新增市场体验文案覆盖 22 语；除英/简中外按需下载字典，失败沿用英文兜底；原有非关键缺词仍可回退 |
| Newsletter | 保留页脚真实订阅入口，不再占据首页大幅营销区 |

**本地预览**：

```bash
cd backend
# 仅本机 Platform / Agent authority 数据库；拆分 Order/ERP 请用 commerce_schema_release.py
alembic upgrade head
PYTHONPATH=.. uvicorn app.main:app --reload
# 浏览器打开 http://127.0.0.1:8000/store/
```

**线上入口**：

| 入口 | 地址 | 说明 |
|---|---|---|
| 🛒 商城前台 | <https://shop.metaflowing.com/store/> | 公网 HTTPS 入口 |
| 📖 API 文档 | <https://shop.metaflowing.com/docs> | 平台 API / 网关文档 |
| ❤️ 存活检查 | <https://shop.metaflowing.com/healthz> | 仅表示进程可响应，返回 `{"ok": true}` |
| 🚦 就绪检查 | <https://shop.metaflowing.com/readyz> | 校验本服务数据库与 Redis；依赖异常时返回 `503` |

旧的 `shop.cabvqfg.kdns.fr` 已下线，不再作为访问入口。

---

## 🏪 商家后台（ERP）与平台管理端（Admin）分工

### 电商工作台（技术路径 `/erp/`）

导航登记在 `MAPstore/webfront/apps/erp/src/navigation.tsx`（20 项），按六个纯电商经营域组织：

| 域 | 当前入口 |
|---|---|
| 经营 | 经营总览、异常中心、经营分析、经营报表 |
| 商品 | 商品中心、采购与供应 |
| 履约 | 物流与履约、订单处理、外贸单据、仓配路由、库存完整性 |
| 客户 | 客户与客服、会员与忠诚度、B2B 定价、客户通知 |
| 增长 | 营销运营、店铺与渠道 |
| 自动化 | API 与 Webhook、数据迁移、数据资产（只读） |

此处“自动化”指电商集成与数据工具，不是 Agent 或 Workflow 工作台。

### 电商工作台最小权限

ERP 只承载当前店铺经营职责。`owner/admin` 可执行经营写操作，`member` 仅可查看总览与经营分析；前端角色过滤不替代服务端鉴权。生产 ERP 使用独立 `CommerceAuthProvider`，不构造共享的 Agent/Admin API 面；bundle 不注册 Agent/Workflow 路由或 API。Agent Console 是独立可选产品，不是 ERP 运行依赖。

自营账号可通过 `/v1/auth/erp-session` 在其全部 `self_operated` 商城租户间切换；每个租户的数据范围独立，普通商户只获得 `merchant` 租户。`tenants.commerce_kind` 是经营类型权威字段，迁移 `0192` 将 canonical `platform` 回填为自营、其他既有租户回填为商户；公开创建入口固定为商户。平台管理员可在 Admin 的“商家与自营商城”页面创建自营商城、指定首位经营账号并增删后续经营账号，对应 API 为 `/v1/platform/self-operated-stores`、`/v1/platform/tenants/{tenant_id}/commerce-kind` 和 `/self-operated-members/{user_id}`。为兼容历史自营账号，存在 self-operated 成员关系时 ERP 只投影 self-operated 租户，merchant 成员关系永远不能取得自营经营权限；平台管理员始终没有店铺经营权限。ERP 侧栏商城切换器会在切换前检查商品编辑与客服草稿，切换后清空缓存并回到目标商城工作台。本能力于 2026-09-09 部署生产，公网 69 项验收通过；真实自营商城目前为 1 家，可由平台管理员新增并授权其他自营商城。切换后刷新保持目标商城的回归已通过。

ERP「店铺资料」会识别平台自营租户并读取惰性创建的默认 `platform` 店铺：该页面以自营店概览呈现经营身份、零平台抽成、前台可见性、商品在售进度、店铺地址及商品管理入口，不显示普通商家的“申请入驻”操作。普通商户仍沿用申请、审核、营业与冻结状态。

ERP「店铺与渠道 → 销售渠道」按自有商城、外部销售平台、供货渠道和服务连接分组展示。每一个非自有渠道都可打开“配置接入”页，查看所需授权、保存非敏感的店铺识别信息，并在平台密钥库完成凭据配置后执行验证与同步；密钥、令牌和 Client Secret 不会写入浏览器或普通 ERP 配置记录。

ERP「设置 → SOP 中心」提供按日常经营、商品上架、订单履约和营销复盘划分的可执行流程模板。每项包含检查步骤、应留存证据、进度清单及可复制的 AI 分析提示词；提示词明确要求基于真实数据、标注信息缺口，并且不允许 AI 直接修改库存、价格、订单或资金。执行勾选按当前工作空间保存在浏览器本地。

ERP 设置中的“检查更新”先以无缓存请求对比服务器入口与当前已加载的哈希资源；发现新版本后，“已保存，加载新版本”会以唯一查询参数替换当前 URL，强制重新取得入口 HTML，避免普通浏览器刷新仍复用旧入口页。

平台管理员通过 `POST /v1/platform/self-operated-stores` 创建自营商城时，会先绑定平台服务数据库上下文，再原子写入租户、首位经营成员、默认审批策略与营业中的零抽成店铺门面；该上下文绑定保证生产行级隔离不会将新自营店误拒绝为跨租户写入。

### 跨平台商品导入（Preview → 确认 → Apply）

ERP `/data-transfer` 支持 `shopify`、`amazon`、`temu`、`tiktok`、`1688`、`alibaba`、`csv` 七类来源。连接器只读拉取通过 Preview 提交 `rows: []`，但该远端动作必须先有当前商户 `connected` 的渠道记录和运行时就绪凭据；未验证、未配置或不可用时返回 `409`，不会绕过渠道状态直接访问 provider。手工 JSON/CSV 由服务端标准化并限制最多 500 行，不依赖渠道连接；服务端按不超过 100 行的保守 provider 页大小拉取，支持 cursor 的来源可继续累积至 500 行，当前无 cursor 的 1688/Alibaba 同步最多冻结首 100 行。页面先展示逐行来源 ID、名称、价格/币种、规格数、图片数与 warning/error，再由操作者明确确认 Apply。Preview 不写 Catalog，Apply 才由 Catalog owner 创建或更新下架（`inactive`）草稿，库存必须另行核对，成功后从商品管理进入刊登上货。来源库存、active 和可售性不可信；命中 active 商品且未显式 `update_existing=true` 时 conflict。Preview token 只存 hash、30 分钟过期，操作键按租户幂等，批次保留部分失败与审计；ERP 页面不展示或收集平台 secret。完整字段、授权变量与迁移回滚见 [`docs/phase4/cross-platform-import.md`](docs/phase4/cross-platform-import.md)。

CRM 的销售核心由 `crm_accounts`、租户自有的 `crm_pipelines`/`crm_pipeline_stages`、`crm_deals` 与 append-only `crm_deal_stage_history` 构成；这些权威表全部登记为 ERP 物理库所有，拆库迁移不会把销售管道误留在 Platform 库。每个租户可配置多条销售管道、有序阶段、阶段默认概率、forecast category 和 open/won/lost 关闭语义；数据库保证同一租户最多一个启用中的默认管道，旧商机自动回填到默认管道，阶段历史保存目标管道身份。已关联商机的管道或阶段禁止破坏性删除/改 key，跨管道移动与关闭态转换经过服务端阶段定义校验。联系人除标准字段外，可由租户管理 text/number/date/boolean/select 类型属性，并将结构化筛选、显示列和排序保存为视图；属性筛选、排序、计数与分页均在数据库执行。运营台支持筛选结果 CSV 安全导出、CSV dry-run 预览后按规范化邮箱幂等导入，以及最多 100 人的负责人、生命周期、标签和自定义属性批量更新。企业账户、联系人、商机和任务支持可恢复归档；联系人删除语义为软归档，不会级联删除任务或互动。联系人列表与详情默认只展示活跃记录，归档后详情返回 `404`，必须通过显式 restore 操作恢复后才重新可见。重复联系人可由操作者明确选择主档并进行不可逆合并：主档优先补齐空字段，标签和自定义属性安全合并，交易快照取较大值、健康分取更保守的较低值，互动、任务、商机及营销历史原子重定向，许可按 `suppressed > unsubscribed > subscribed` 保守决议；会员积分/储值守恒合并，账本、订阅和 B2B 报价随主档迁移，冲突的用户归属、偏好或账本缓存会 fail closed 并留下拒绝审计。从档保留 `merged_into_id/merged_at` lineage，永久只读且不能恢复；会员/B2B/营销写入口均先锁定 active、unmerged 联系人，防止并发合并后重新产生从档关联。互动时间线按真实发生时间稳定分页，外部 ID 在租户内幂等且相同 ID 的冲突 payload 返回 `409`，错误记录通过 void + correction 保留完整证据链；归档联系人不能新增或更正互动。全局任务台支持最多 100 条批量完成/重开，已关闭商机只能通过 reopen 操作回到所属管道的合法开放阶段，普通编辑不能绕过。账户、商机及关联详情采用稳定服务端分页，Pipeline、forecast 与总览预测由 SQL 按管道、阶段和币种分组聚合，输赢指标使用 `(pipeline_id, stage)` 定义，不会因不同管道复用阶段 key 而串算，也不会把不同货币相加；联系人恢复同时要求关联企业账户仍有效。归档/作废记录不污染运营指标，CRM 写操作与审计记录保持同一事务。

营销控制面由结构化动态人群规则、不可变模板版本、Campaign、Flow enrollment、投递审计、事件和渠道许可记录构成。动态人群使用字段/类型/操作符白名单编译为参数化 SQL，tags 为 JSON 数组精确成员语义；Segment 列表与成员预览稳定分页，默认排除已归档 CRM 联系人。Campaign 受众是一个启用中的包含 Segment 减去最多 15 个排除 Segment，计数、预检与投递物化共用同一组 SQL 谓词，delivery 保存当时的受众定义与版本快照。Campaign 支持列表/日历视图、复制、预检、日期与状态筛选、稳定 hash 的 Variant 权重分流、0–50% Holdout 与跨 Campaign 渠道频控。预检统一返回 audience/eligible/suppressed/missing-route/holdout/frequency-capped 统计和 errors/warnings：errors fail closed，warnings 必须由操作者显式确认；手工激活和常驻 scheduler 共用该规则并通过行锁防止双重推进。预检与物化按联系人 ID 每 500 条 keyset 分批，每批查询 consent、已有 delivery 和频控并 flush，不保留全量受众、不按批提交；暂停/归档会将当前未执行计划标记为 `superseded`。

内容模板每次内容变更都追加新版本，Campaign 显式锁定创建/编辑当时的 revision，历史投递不随模板后续变更；运营端可查看版本历史，恢复旧版会再创建新 revision。Flow 除触发事件外，可配置 Profile 规则、包含/排除 Segment、`once/always/after_delay` 重入策略、每步骤最大尝试和指数退避；还支持最多 50 个步骤的 `split`/`exit` 控制节点：split 只读取白名单 Profile/触发事件字段，分支按 first-match 后进入 otherwise，目标只能前向跳转且选择结果固化到 delivery/audit 供幂等重放；exit 保存原因并确定性结束 enrollment。含 split 的可视化编辑器锁定会令数字目标失效的重排/删除操作。入口与每个步骤执行前都会重新校验联系人资格，失配写入 `skipped_profile_filter` 而不执行 send/tag/task。暂停会暂停在途 enrollment，恢复只恢复暂停实例，归档 Flow 会终止在途实例；运行结果分页展示最近 delivery、分支/退出快照、跳过/抑制原因、尝试与失败时间。事件与 consent 入站以 active、unmerged 联系人为串行化边界；首次 Newsletter/退订用租户+规范化邮箱生成确定性联系人 ID，并以 savepoint 收敛并发建档，归档、合并或多主档歧义继续 fail closed。provider feedback 入口同时支持管理员和内部 token 调用：soft bounce 只保留回执，hard bounce/complaint 原子写入全局 suppression 与 append-only consent history；provider+receipt 和 event key 由租户级回执账本唯一约束，精确重放收敛，冲突 payload 返回 `409`，运营台展示原因、provider 与 receipt。事件还校验类型白名单、租户内 Campaign/Contact 引用、收入与 Variant schema，并单独保存时区感知的真实发生时间（最多未来 5 分钟、回溯 365 天）与接收时间。Campaign/Flow 写操作、状态迁移、失败 enrollment 重试与 consent 更新均在同一事务写入审计；列表、投递、enrollment、consent history 与营销审计稳定分页，Campaign 和 Variant 指标完全由数据库分组聚合，不以行数截断。营销发送复用统一通知 provider registry/outbox；Campaign 与 Flow 的 send 事务内创建 `NotificationMessage`，由 SMTP、LINE 或 WhatsApp worker 投递、重试并保存 provider receipt。未配置 provider 时记录 `provider_unavailable`；SMS/Kakao 在真实 adapter 接入前失败关闭。指标把 queued/provider-unavailable、holdout、frequency-capped、suppressed 与真实 sent/delivered 严格分开，不把排队量伪报成发送量。AI 富集、文案和推荐能力仍沿用既有入口，本轮未扩展。

补充的历史与送达质量不依赖 AI：跨管道商机变更显式保存 from/to 管道与阶段，被当前商机或历史引用的管道/阶段都不能破坏性删除；含 split 的编辑器同时锁定会使数字跳转目标失效的步骤新增、删除和重排。Provider 终态按 `soft bounce < hard bounce < complaint` 单调升级且全部进入频控窗口，低严重度后到回执不会覆盖高严重度结论；Campaign 与 Variant 分组指标分别暴露投递尝试、硬/软退信、投诉、总退信率与投诉率。新营销事件还持久记录 `occurred_at` 是否由调用方提供，使同 key 重放能够区分字段缺省与显式时间；历史事件因无法反推该事实保留原比较语义。

对应 schema 迁移保持单头线性链：`0158` 营销控制面 → `0159` CRM 销售核心 → `0160` 订单营销 session → `0161` 通知 provider receipt → `0162` 营销模板/实验 → `0163` Agent 控制审计 → `0164` 亚太开站幂等 → `0165` B2B 订单交接 → `0166` CRM 自定义属性/保存视图 → `0167` 订阅计费回执/发票交接 → `0168` CRM 生命周期/互动更正 → `0169` 营销模板版本 → `0170` Campaign 排除受众与 Flow 可靠性 → `0171` CRM 联系人合并 lineage → `0172` Platform→ERP 决策结算事件可靠 relay → `0173` 模型路由策略 authority → `0174` Waffo 订阅 webhook 持久回执 → `0175` CRM 多销售管道 → `0176` 履约路由规则 → `0177` 营销 provider feedback 回执账本 → `0178` 履约承运商有序备用通道 → `0179` CommerceSignal v1 envelope → `0180` DecisionOutcome correlation metadata → `0181` ERP 跨平台商品导入 Preview/Apply → `0182` ERP 外贸单据版本化快照 → `0183` 商品 HS Code/ISO-2 原产国与采购单 ISO-4217 币种权威事实 → `0184` ORDER 验签 webhook delivery receipt → `0185` ERP 云途建单 receipt 与 Shipment DTO 链 → `0186` ORDER provider-confirmed refund receipt → `0187` Order/ERP receipt storage guards → `0192` Tenant commerce kind。当前单一 head 为 `0192`；历史行保持 `NULL`，不猜测报关或币种事实。生产拆分数据库按归属表增量 bootstrap，新增唯一键/外键仍走显式迁移；Order 的退款凭证和 ERP 的云途建单凭证由数据库 CHECK 与不可变 trigger 保护，生产电商库只可通过 owner-scoped `commerce-schema-release` 写入此硬化，仍禁止盲跑整仓 `alembic upgrade head`，以免把独立 Agent/Platform 迁移混入目标库。PostgreSQL 对本次明确归属的电商租户表应用 owner-scoped RLS。

### 非营销/CRM MVP 收口（2026-08-31）

本轮在不改营销与 CRM 业务面的前提下，把其余 MVP 的“单库能跑”收紧为可验证的所有者边界：提现金额与币种显式绑定，只有验签通过的 Stripe Connect webhook 能确认成功，Wise/PayPal 未实现路径保持失败关闭；开放 Webhook 使用规范化签名体、DNS/IP 复核、私网阻断、租户幂等、锁与可恢复退避；拆单、合单、改址、改品和补发在 Order owner 内维持原子库存与金额不变量，补发单不产生新的应付金额。默认平台店铺、店铺状态缓存失效、平台提现聚合、SKU 库存、分区价与市场税规也都通过对应 owner RPC，不再依赖共享数据库偶然可见。

Platform 订单管理兼容层在进程内直调 Order owner 端点时，会显式传入所有 FastAPI `Query` 参数的基础类型；订单列表与 CSV 导出因此不会把参数描述对象传入 SQLAlchemy，筛选、分页与批量导出使用同一 owner 查询契约。

平台租户与店铺解析只使用 `simple_cache` 的 Redis/进程内降级实现，并以进程内 single-flight 锁合并冷缓存并发；可靠性测试直接控制共享缓存 seam 与锁表，不再依赖已删除的第二套 `_shopid_cache`。

登录买家订单继续以 `user_id` 标识身份，`guest_email` 与 guest token 只属于匿名结算；支付渠道使用的账户邮箱快照保存在 ORDER-owned `CheckoutSaga.checkout_payload`，支付成功后的营销事件从该快照取值，不会为了归因把会员订单误标成访客订单。

商城 22 种语言字典由英文基准校验键名与模板占位符；马来语字典中带 `{n}`、`{author}`、`{amount}` 等变量的词条保持独立声明，避免相邻词条被解析为同一翻译或把模板变量泄漏给用户。

通知中心的 SMTP、LINE 与 WhatsApp 已接真实 provider 调用、回执分类、退避与 dead 状态；缺凭据或 provider 能力时不会伪报发送成功。自有商城/外部渠道连接器、Merchant OpenAPI、对象存储数据迁移、Source 扩展与 Desktop shell 都移除假成功路径并保留明确的不可用状态。B2B 接受报价会原子形成未支付 Order handoff，订阅到期会形成可重放的未支付 invoice；APAC 支付、税务、承运商和开站流程校验国家/币种/方法并持久化幂等 lease，未配置真实收单、税务或物流 authority 时失败关闭。

Agent 控制面现已把应用/数据源/连接器/绑定生命周期与 connector test receipt 写入 `AGENT_CONTROL` 持久审计；ConnectorRuntime 每次调用重新读取 binding/policy，并只经注入的 secret resolver/transport 执行。Dataset metadata 已提供严格的 `POST /v1/dataset-metadata/read|diff|export` 适配器，绑定登录身份、tenant/env、版本、审批、授权与审计回执；部署未注入真实 authorizer/audit/export authority 时返回不可用或拒绝，不回退到本地 allowlist。Agent Outcome 在 PLATFORM 事务内同时写 `decision_outcomes` 与 `decision_outcome_event_outbox`，后台以宕机可恢复、退避和幂等 RPC 交给 ERP-owned outbox，避免分库后把 ERP ORM 写进 Platform 会话；父 Workflow 在启动子流程前先提交父事务，避免 SQLite 锁死及父子状态丢失。

Agent 模型路由不再停在“优化器返回权重”层：带人工确认审计的已批准 MODEL OptimizationJob 会在同一 PLATFORM 事务中持久化 gate evidence 与不可变 `model_route_policies` 版本；canonical candidate digest 把 change type、L 级、target、params 与 payload 绑定进不可改写的 `apply_audit`，阻断 gate 后换权重。同一 tenant/env/target 只允许一个 active 版本，重放幂等，回滚以 compare-and-set 绑定当前版本并创建新的历史版本。Platform Admin 可通过 `/v1/rsi/model-route-policies` 按已持久化 job/candidate 身份激活（请求不能提交权重）、查询历史并回滚，RSI Operations 页面展示 active/历史权重和回滚入口。`MODEL_ROUTE_POLICY_ENABLED=true` 时 Router 每请求读取 active provider 权重并按权重选主，原有优先级/成本顺序继续作为故障转移；authority 异常、畸形权重或没有可用 provider 时失败关闭。Registry 模型解析也只返回已经 Eval 准入且存在正权重 `serving` Deployment 的版本，不再把仅 `evaluated` 的最新版直接送入流量。

Waffo 订阅 webhook 不再依赖进程内 LRU 去重。每个签名通过的 delivery ID 会以原始 payload SHA-256、事件类型与租户写入 PLATFORM-owned、不可更新/删除的 `billing_webhook_receipts`；收据和 `BillingAccount` 套餐、周期及配额变更处于同一事务。精确重放直接返回成功而不重复延长订阅周期，处理失败同时回滚收据并允许安全重试，同一 delivery ID 携带不同 payload 会返回 `409` 并记录冲突；缺失或超长 ID、畸形事件结构在写库前失败。

电商发布 Authority 包括商城 Stripe/Waffo 回执、SMTP/LINE/WhatsApp、税务/承运商、对象存储、PostgreSQL RLS 与备份恢复；缺少所选真实能力时对应路径失败关闭，不使用 fake service 换取绿灯。Agent Secret Manager、live connector 与 Dataset authorizer/audit/export 只在独立 Agent 产品启用时验收，缺少它们不会阻塞电商 X 应用。Wise/PayPal 提现保持明确未实现。

商城独立发布不注入或启动 Agent：Compose 与 `k8s-shop.yaml` 的 `shop-erp` 均不配置 `AGENT_SERVICE_URL`，相关入口已从 ERP routes、navigation、auth surface 与 production bundle 移除。商户开放 API 的商品详情同时核验快照 `tenant_id`，跨租户 ID 一律按不存在返回 `404`。

### Admin 平台管理端（`/admin/`）

Admin 只保留平台级职责，导航见 `webfront/apps/console/src/navigation.tsx`：

商城运维页增加资源使用趋势（5/15/60 分钟窗口、实际采样点、均值/峰值）、内存与磁盘容量环图、服务探针耗时排行、Catalog 规模条形图与数据质量明细；服务表包含 HTTP 状态，告警显示检查来源。趋势仅保存本页打开后的最多 240 个采样，离开或刷新重置，超过 45 秒的间隔断线，不伪造历史数据。资源/服务每 15 秒、数据每 30 秒刷新，失败保留旧值并提示。资源口径为 Platform API 可见的系统 `/proc` 与根文件系统，运行时长不是容器启动时长；探针耗时不是业务请求延迟。Admin 与 ERP 按桌面端使用，不要求手机适配；Admin 主内容区支持纵向滚动以查看完整运维明细。此项已随 `admin-erp-commerce-20260908` 统一部署：公网 `/admin/ops` 与 JS/CSS 均返回 200，哈希与本地制品一致；登录态真实图表仍待验收。详见 [运维发布记录](docs/phase4/releases/20260908-admin-ops.md)。验证：`cd webfront && npm run typecheck --workspace @map/console`，隔离构建使用 `npm exec --workspace @map/console -- vite build --outDir /tmp/map-ops-admin-build`。 本地类型检查与隔离构建通过；无头 Chrome 使用隔离 API 测试数据验证了桌面滚动、采样累积、时间窗口切换、零商品与刷新失败提示，未发现浏览器运行错误；该验证不代表生产服务健康。


| 模块 | 说明 |
|---|---|
| 概览 | 平台总览 |
| 用户 / 成员 | 全部用户、角色、授权/收回平台账号、禁用/启用 |
| 商家 / 店铺 | 入驻审核、冻结/解冻、抽成 |
| 资金 / 提现 | 提现审核、打款/驳回 |
| 支付通道 | 收单通道配置、密钥加密录入、国家/币种选路、连通性自测 |
| Token 计费 | 平台 vs 商家 token 用量、套餐/席位/优惠码 |

平台禁用用户或收回平台管理员权限时，先写入共享 Redis 拒绝标记，再提交授权变更；Platform HTTP/SSE、WebSocket（握手及已连接命令）和电商微服务都会即时拒绝旧 JWT。支付通道变更由 Order 持有事实，Platform 仅通过 DTO RPC 写入 ERP 审计所有者，避免跨库 ORM；审计暂时不可用会记录告警但不会把已成功的通道变更伪装成失败并诱发重试。
| 风控 / 沙箱 / MCP / 编排 | 平台级治理（与 ERP 平台账号模块对应） |
| Eval Registry | 套件 / 运行 / 门禁 / 回归 / 背离（三期 3B） |
| 标注工作台 | 标注任务领取与提交（三期 3B） |
| 开放 API Key | 平台 API Key 签发 / 轮换 |
| 电商运营 | 平台侧商品 / 分类 / 订单 / 券 / 内容 / 博客 |
| 运维 / 日志 / 审计 | 服务器与管道心跳、日志检索、审计回放 |

### 统一埋点（`analytics_events`）

平台内置一套自建埋点管道，替代对第三方 GA 的依赖，统一写入 `analytics_events`：

| 来源 | 说明 | 上报端点 |
|---|---|---|
| 商城买家（`shopfront`） | `page_view` / `search` / 转化漏斗 | `POST /v1/shop/track` |
| 电商工作台商家（技术标识 `erp`） | `page_view` / `login` / `ship` / `purchase` / `ticket` | `POST /v1/erp/analytics/track` |

商城公开埋点先通过 Platform RPC 解析自营租户，再把该权威租户显式绑定到 Order 数据库会话的 PostgreSQL RLS 上下文后写入 `analytics_events`、漏斗与会话表；回归测试固定“解析 → 绑定 → 写入”的顺序，避免接口返回 `204` 却静默丢失买家漏斗。

ERP「数据统计」页的「运营分析」卡片按 7/30 天聚合商家使用行为与买家转化漏斗。

### Token 计费（平台 vs 商家）

- 每个租户的 `billing_accounts` 记录 `monthly_token_quota` 与 `tokens_used`。
- `GET /v1/platform/token-usage` 返回平台自营用量与各商家用量明细，Admin「Token 计费」页直接展示。

---

## 🏗 架构总览

定位：同仓交付两个边界独立的产品：跨境多商家电商 X 应用，以及可选 Agent 运行时。电商由 catalog / order / erp / support 微服务化实现，不以前者或后者的进程可用性互相冒充。

### 电商 X 应用拓扑（独立部署）

```
┌─ 买家 ──────────────────┐  ┌─ 商家 ────────────┐  ┌─ 平台 ──────────────┐
│ /store/ React SPA        │  │ /erp/ React 产物  │  │ /admin/ React 产物  │
│ shopfront → /store/      │  │ erp.* → /erp/     │  │ admin.* → /admin/   │
└────────────┬────────────┘  └─────────┬─────────┘  └──────────┬──────────┘
             └─────────────────────────┼────────────────────────┘
                                       ▼
                    ┌── api :8000（对外唯一宿主入口）──┐
                    │ 认证 /v1/auth · 电商 platform facade│
                    │ HTTP 网关（不加载电商实现）：      │
                    │   /v1/shop · /v1/erp · /v1/support│
                    │ 平台静态资源 + /site · /desktop   │
                    └───┬──────────┬──────────┬────────┘
            ┌───────────┼──────────┼──────────┐
            ▼           ▼          ▼          ▼
      shop-catalog  shop-order  shop-erp  shop-support
       :8000        :8000       :8000      :8000
       /v1/shop/*    /v1/shop/*  /v1/erp/*  /v1/support/*
       (目录)        (交易/履约)  (经营)       (工单)
            │           │          │          │
            └────── Platform/Catalog/Order/ERP/Support PostgreSQL(RLS) ──────┘
                                   Redis · MinIO · Nacos
```

Agent API、worker、scheduler、Agent Control DB、Kafka/Flink/Doris 属于独立可选拓扑。若启用，只能经认证的 Compose 内网 MCP 消费电商只读事实；其停止、升级或故障不会进入电商 readiness、发布门禁或交易故障域。

| 部署要点 | 说明 |
|---|---|
| **默认入口** | 浏览器只打到 `api:8000`；电商的 `api` 与四个 `shop-*` 服务通过 Compose DNS / HTTP URL 通信 |
| **服务边界** | `backend/app/main.py` 只挂平台路由与纯 HTTP 网关；不导入 catalog/order/erp/support 的 router、ORM 或业务实现，缺少目标服务时 fail closed；Order 内部运费/税务读取 owner-local 权威表，Catalog 在 Compose/Kubernetes 均显式注入 `ORDER_SERVICE_URL`，展示侧通过 Order RPC 获取相同规则 |
| **进程发现** | 四个 `shop-*` 独立进程；经 Nacos 注册发现，或用 `*_SERVICE_URL` 显式指定对端 |
| **数据** | platform、catalog、order、support、erp 使用五个逻辑/物理 PostgreSQL 权威库；跨域只允许 HTTP RPC / outbox，不允许跨库 ORM；租户表启用并强制 RLS |
| **数据库账号** | 每个商城库的 migration/admin owner 与 runtime 登录分离；runtime 为 `NOSUPERUSER NOBYPASSRLS`，只持有本库表与 sequence 的数据面权限 |
| **商城内部 RLS** | Platform 的店铺创建/申请/查询 RPC 在通过内部令牌后显式绑定目标租户或 service 上下文；生产 runtime 账号保持强制 RLS，不依赖 owner/bypass 权限 |
| **Agent 引擎** | 二期四引擎与三期智能闭环统一归属 `agent` 微服务：`agent/engine`、`agent/execution`、`agent/intelligence`；旧 `backend/app/{engine,execution,intelligence}` 命名空间已删除 |
| **X 应用边界** | 电商唯一物理实现位于 `MAPstore/`：微服务、Commerce Pack、纯电商模型/适配器、ERP/Storefront 源码与构建产物；旧目录与兼容符号链接均已删除，消费者直接使用 `MAPstore.*` |
| **镜像边界** | `agent/Dockerfile` 承载 Agent 实现；`MAPstore/services/Dockerfile.microservice` 使用 catalog/order/support/erp 四个显式 stage，每个镜像只复制本服务、本域模型、contracts 与经启动/支付链路测试覆盖的 `app.infra` 客户端白名单，不复制完整 `backend/app` 或其他商城服务实现。ERP 先在中间 stage 过滤 Agent/Workflow/patrol 源，再复制到新的最终 stage，避免“同层 COPY 后 rm”让这些源仍留在可提取的镜像历史层 |
| **数据面** | 本机 compose：`doris-fe` + `doris-be` 单节点（[ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md)）；交易面 VPS 与分析数据面分离，商城不依赖 Doris 才能提供基础服务 |

#### 传统电商三端边界

传统电商主链路按用户与事实源分为三端；Agent 与数据中台是独立可选产品，不混入 ERP 的平台管理面。

| 入口 | 用户 | 负责 | 明确不负责 |
|---|---|---|---|
| **Shopfront `/store/`** | 买家 | 浏览、搜索、购物车、结账、订单与售后入口 | 商家经营配置、平台治理、Agent 配置 |
| **电商工作台 `/erp/`** | 商家员工/商家管理员 | 商品库存、采购供应、订单履约、客户客服、店铺渠道与经营报表 | 平台级成员/风险/沙箱/MCP/Agent 配置；生产路由和 bundle 均不包含这些入口 |
| **Platform Admin `/admin/`** | 平台管理员 | 租户与店铺准入、平台治理、计费风险和跨店运营 facade | 直接持有 Catalog/Order/ERP 业务实现或数据库 |
| **Agent Console** | Agent/平台治理人员 | Application、DataSource、Connector、Binding、Policy、Health、Audit | 电商订单、库存、支付等业务事实 |

电商工作台侧边栏按六域“经营 / 商品 / 履约 / 客户 / 增长 / 自动化”分区，数据资产标为只读；这里的自动化仅指 API、Webhook 和数据迁移。ERP 不保留 Agent 工作台、Agent 审批或 Workflow 深链兼容。独立 Agent Console 如需读取电商事实，只能通过认证的内部 MCP 接入。前端 role→permission 与 `RoleRoute` 只做粗粒度入口过滤，服务端 endpoint authorization 才是最终安全边界。

支付通道配置由 Order 服务统一持有：密钥仅加密入库、管理响应只返回掩码，启用通道
禁止直接删除并支持真实 provider 探测；Platform facade 只负责管理员鉴权和脱敏审计。
Compose 会把 `STRIPE_SHOP_KEY` 与独立的 `STRIPE_SHOP_WEBHOOK_SECRET` 显式注入
`shop-order`，由 Order 创建 Checkout Session 并校验 Stripe Webhook 签名；生产值只存
部署环境或密钥系统，不写入镜像、README 或 Git。Stripe 公钥只允许进入前端公开配置。
Order 微服务镜像显式包含 SMTP mailer，并在应用启动阶段加载通知依赖；打包缺失会让
readiness 失败，而不会在订单与库存已经提交后才向买家返回 `500`。
商城 Stripe REST 请求固定在 `2026-07-29.dahlia` API 版本；Checkout 使用动态支付方式
（不硬编码 `payment_method_types`），并带稳定的 `Idempotency-Key` 与
`integration_identifier`，超时重试不会重复建会话。Webhook 使用商城专用签名密钥、
原始请求体验签（含时间窗口与密钥轮换下的多个 `v1`）后才解析；生产密钥优先使用最小
权限的 Restricted API Key（`rk_`），并通过密钥系统注入，禁止写入源码、镜像或日志。
订单只接受 `payment_status=paid` 且带真实 `payment_intent` 的 Checkout 事件，并同时处理
异步支付成功事件，避免未完成付款被履约或把 `cs_` 会话号误当成退款号。
Stripe Checkout webhook 还必须把事件的已付金额与 ISO 4217 币种逐分、逐币种匹配
Order 持久化的 `total_cents`/`currency`；任一缺失或不匹配都会 fail closed，不会置为
`paid`。非 webhook 的历史三参数 `confirm_shop_order` 调用保持兼容。
管理端退款也按订单身份与本次退款后的累计退款位置生成稳定 Stripe `Idempotency-Key`；
远端退款成功而本地事务随后重试时复用同键，下一累计退款位置使用不同键，避免重复退款。每个
已确认退款在推进 Order 计数、结算和库存前，还必须把金额、币种、PaymentIntent、provider refund ID、
幂等键和累计位置交叉核验后写入 ORDER-owned 的不可变 `PaymentRefundReceipt`；同一 provider refund、
provider 幂等键或订单累计位置冲突一律失败关闭。签名通过的 `charge.refunded` 只会为相同交易补充
webhook 交付证据，或为 provider 后台退款建立带 `provider_webhook` 来源的同类凭证，不会用未签名的
旧聚合对账伪造退款事实。
`charge.refunded` 按 Stripe 累计已退额做差额对账，并同步累计可冲减的 DDP 销项税；
订单行锁串行化不同退款事件，防止并发重复冲销台账、领域事件或库存回补。Stripe 原始
charge 总额或累计退款额与订单快照不一致时 fail closed。`charge.dispute.created` 只触发
争议告警；两类事件先以数据库 `(provider, event_id)` 去重，业务处理失败会释放 claim
并返回失败，让 Stripe 按投递策略重试。
退款台账冲回属于退款事务的关键步骤：写入失败会回滚本地退款状态并让 Stripe webhook
重投，禁止在买家已经退款后吞掉异常而永久留下虚高商家余额。Webhook 签名配置允许用
逗号分隔新旧 endpoint secret 做无中断轮换；任一配置值都必须是 `whsec_`，签名有效但
缺少 Stripe event id 的请求仍返回 `400`，不进入业务处理。
继续支付与超时取消触发的 Stripe 主动查单同样要求真实 `payment_intent`，并逐分、逐币种核对订单。所有主动退款、迟到付款自动退款和孤儿 Checkout 补偿只有在 Stripe Refund `status=succeeded` 时才推进本地退款状态、累计退款额、库存和结算台账；`pending/requires_action` 只允许按同一 `re_` 对象回读一次，`failed/canceled/unknown` 或空响应一律失败关闭并保持可重试。`charge.refunded` 继续作为独立最终对账路径。

支付确认 CAS 失败后会回滚并重读已提交订单状态，不能盲目 ACK Webhook。若取消先赢，则重新扣减库存并完成付款，或以稳定幂等键退款；退款未确认时返回失败让 Stripe 重投，禁止留下“订单已取消但付款已 ACK”的分叉状态。若支付先赢，取消请求返回冲突且不回补库存。

Stripe Dashboard 的商城 webhook endpoint 必须订阅完整事件集：
`checkout.session.completed`、`checkout.session.async_payment_succeeded`、
`charge.refunded`、`charge.dispute.created`。缺少异步支付成功事件会让部分已付款订单
永远停留在待支付；缺少退款或争议事件会让售后与风险对账失真。
支付确认中的商家分账属于非关键副作用，运行在独立数据库 SAVEPOINT 内；结算表缺失或
写入失败只记录告警并回滚该副作用，不会污染支付确认事务、阻断订单置为 `paid` 或支付通知。
分账计提所需的店铺 `store_slug` 与 `commission_rate_bps` 属于 Platform 域；Order
通过 `PlatformClient.seller_shop_by_tenant` 读取不可变快照，单体模式才复用同一会话，
分库生产绝不在 Order 数据库直接查询 `SellerShop`。SAVEPOINT 是故障隔离兜底，不是
跨库读取的正常路径；平台 RPC 不可用时必须告警并阻断上线验证，避免支付成功而商家账未计提。
平台数据库跨区域冷启动可能超过通用 5 秒 RPC 预算，因此 Platform 权威读取使用 10 秒预算；安全的 GET/HEAD 瞬态失败最多有一次有界重试，写请求绝不做传输层自动重试。Catalog 的平台租户/店铺冷缓存使用 single-flight，将同一进程的并发首次请求合并为一次权威 RPC；API→Catalog 的公开商城读取外层预算为 15 秒，避免 Catalog 最终成功但网关提前返回 `503`。
Stripe 公网入口到 Order 的支付回调使用 15 秒端到端预算；其他商城内部 RPC 仍保持 5 秒快速失败。
支付成功邮件与售后/低库存/争议通知由 Order 服务统一持有 SMTP mailer：游客直接使用订单
快照中的 `guest_email`，登录买家通过 Platform 的 `user_brief` RPC 获取邮箱。生产环境的
`shop-order /readyz` 会以不泄密的原因码校验 SMTP host、sender、端口、认证配对及管理员
收件人；缺失或不完整时返回 `503`（`component=smtp`、`release_blocker=smtp_configuration`），
不进入流量池。已配置后的瞬时投递失败仍是支付后的非关键副作用，但只记录不含收件人/正文
的订单级告警，不能把“未配置”伪装成成功。

独立 `shop-erp` 镜像的领域事件 outbox 只负责把 `inventory.adjusted` 等电商领域事件可靠发布到 Redis，并将行推进为 `published`；它不会导入或调用 `agent_dispatch`，也不会创建 `ErpAgentRun`。可选 Agent 消费者在 ERP 进程外订阅事件，其启停不影响电商写入、就绪探针或发布门禁。该边界由 `backend/tests/test_shop_erp_standalone_boundary.py` 验证。

Agent 决策结算由 PLATFORM 持有：结算器在同一事务写入 `DecisionOutcome` 与
`decision_outcome_event_outbox`，不再把 `ErpOutboxEvent` ORM 塞进 Platform session。
后台 relay 先提交 claim 再调用 ERP 内部 RPC，失败指数退避、重试耗尽进入 `dead`，进程
中断后的 `processing` claim 五分钟后可恢复；ERP 以租户和稳定幂等键落自己的 outbox，
因此“远端已提交但响应丢失”也不会重复发布业务事件。

Catalog 库存调整以 `(tenant_id, idempotency_key)` 的数据库收据与库存更新组成同一事务，
不依赖易丢失的 Redis `SETNX`。完全相同的请求可安全重放，请求体冲突返回 `409`；商品、
SKU 与父商品租户不一致返回 `404`。Order 的扣减、取消回补与售后回补均传递租户和稳定
操作键。Checkout 另由 `checkout_sagas` 持久化协调：任何 Catalog/Stripe 副作用前先提交
意图，后台 worker 或内部维护接口会重放库存意图、查询并过期未付款孤儿 Stripe Checkout，
对已付款孤儿使用稳定幂等键退款，再释放库存。无法安全确认补偿结果的非 Stripe 通道进入
`manual_review`，禁止盲目回补或假成功。

ERP 发货使用 `erp_fulfillment_sagas` durable saga：先提交发货意图，再分步推进 ERP
库存 movement 与幂等 Order shipment；失败由 worker 从已提交步骤恢复，避免跨库双提交
窗口和重复出库。movement ref 包含订单、订单行、商品、variant 与操作标识；首次 ERP
镜像使用当前 Catalog 快照初始化，后续由可靠库存事件推进，不重复应用历史变更。Order
同时提供仅平台管理员可用的 ERP 库存 outbox 查询与安全重放接口；已发送记录保持幂等，
处理中记录拒绝并发重放。隔离的 `shop-erp` 镜像显式复制 saga 模型模块，部署边界测试会
阻止“本机测试通过、容器启动时缺模块”的发布回归。

履约不再固定取默认仓。商家可在 ERP「物流与履约 → 订单规则」按国家、币种、订单金额、
商品/SKU 与总件数配置白名单条件，并用数字优先级指定承运商和/或仓库；全部条件使用 AND，
首个命中规则生效。建批次时会把规则 ID、物流和仓库分配固化到批次行并写同事务审计，规则
后续编辑不会改变已进入仓库作业的批次。未指定仓库时，发货按目的地区域、仓库优先级和
整包可用库存选择一个能完整履约的仓；重复 SKU 先聚合数量，不能以“单行都够”绕过整包
库存校验。规则指定仓停用/缺货或没有任何单仓能完整履约时返回 `409`，不创建会无限重试的
错误出库意图；尚未分仓的 Catalog 库存只在该 SKU 没有任何 ERP 仓存行时参与首次分配。

RMA 验收入库按订单的卖家租户回补 Catalog，只回补实际收到且判定可二次销售的数量；
同一操作同时写入 Order 持久化 ERP 库存 outbox，RPC 重试依靠稳定 return 操作键去重，
避免买家租户误用于商品归属而返回 404，也避免 Catalog 与 ERP 库存投影分叉。

所有六个应用容器区分 `/healthz` 存活探针和 `/readyz` 就绪探针：后者按服务逻辑库执行 `SELECT 1` 并检查 Redis。Compose 与 Kubernetes 的 readiness/healthcheck 均使用 `/readyz`，liveness 保持 `/healthz`；生产 `TrustedHost` 除公网域名外显式允许 compose/Kubernetes 内部服务 DNS 名，保证服务间 RPC 不会被 Host 校验误拒绝。

前端 CI 分别安装平台与 `MAPstore/webfront` 两个 workspace 后执行类型检查及三端构建；
两个 workspace 的所有应用统一使用 `react-router-dom` 7.18.2（与 React 18
兼容），锁文件必须同步更新；发布前分别执行 `npm audit --omit=dev`，生产依赖审计
必须为零漏洞。
`webfront/package-lock.json` 同步纳入 `apps/agent-console` workspace，发布门禁使用 `npm ci` 验证锁文件与 workspace 清单一致。
Admin 与电商工作台总览默认继续以 Registry/ADS 为主路径；微服务镜像显式打包 Metric Registry 运行时。如生产 ADS/DWS 未备齐，只能显式设置 `ANALYTICS_DATA_API_ENABLED=false` 且 `ANALYTICS_PG_FALLBACK_ENABLED=true` 进入迁移期 PG 直读，避先等待必然失败的 Doris 查询；不允许静默降级。
迁移期 `/v1/platform/overview` 的租户、用户、禁用用户、运行和 token 计数在一次
平台库 `SELECT` 中完成（标量子查询保持原统计口径），避免跨区 Neon 的多次顺序往返；
商城 Catalog/Order 聚合仍按各自服务边界调用，接口返回契约不变。
Kubernetes 发布门禁对 `shop-catalog`、`shop-order`、`shop-support`、`shop-erp` 全部执行
镜像固定、rollout 等待和服务内健康烟测，避免电商工作台漏发。ERP 生产构建把 React 与
TanStack Query 拆为稳定 vendor chunk，避免单个入口包超过 Vite 的 500 kB 发布告警。

VPS 生产发布执行 [`backend/scripts/shop_release_gate.sh`](backend/scripts/shop_release_gate.sh)，
门禁优先使用项目 `.venv-test` 解释器（也可通过 `PYTHON` 显式指定），并在运行测试前硬性要求 Python 3.10+，避免系统旧 Python 造成假失败。
公网烟测默认使用 5 秒连接超时、30 秒单请求上限和 2 次全错误重试（可通过 `SHOP_CONNECT_TIMEOUT_SECONDS` / `SHOP_REQUEST_TIMEOUT_SECONDS` / `SHOP_CURL_RETRIES` 收紧），网络异常会可控失败而不会无限挂起发布任务。
必须显式提供 `SHOP_BASE_URL`、生产公开商城 `SHOP_PUBLIC_URL`、`STRIPE_SHOP_KEY` 和
`STRIPE_SHOP_WEBHOOK_SECRET`、`SMTP_HOST`、`SMTP_FROM` 与 `PLATFORM_ADMIN_EMAILS`；
`SMTP_PORT` 默认为 465 但必须是 1–65535 的整数，SMTP 用户名与密码必须成对出现。
HTTPS 生产目标若缺少公开商城 URL，或 URL 指向
`localhost`/回落到 `BILLING_PUBLIC_URL`，门禁直接失败，不会降级为仅构建检查。
Checkout 回跳统一生成 `/store/orders`（成功）和 `/store/cart`（取消）；仅本地开发保留
`BILLING_PUBLIC_URL/desktop/#/orders` 默认值。
线上烟测按“`/v1/shop/zones` 非空且每个分区有国家 → 可售商品及其可售 SKU（有规格时）→ `/v1/shop/quote`
成功且金额自洽 → 同一国家/币种的 `/v1/shop/payment-methods` 至少包含一个 `kind=online`
且 `cod=false` 的方式”顺序校验；空配送分区、无可售商品、试算失败、无在线收单方式或
非法 JSON 均直接阻断发布。
当前上线基线是 22 种商城语言与跨区域配送分别验收：语言门禁逐一校验所有 locale 的
导航、购物车、结账与 DDU/DAP 关键文案；配送门禁要求美国独立 tracked standard 区和
批准的跨区域 launch 市场区无国家码重叠。门禁会对
`US/CA/GB/DE/JP/SG/AU/BR/ZA/AE` 分别验证可追踪报价、1–35 个工作日内的有效时效、
在线非 COD 支付方式，以及 `DDU` 且 `collected=false` 的税费声明。跨区域经营默认值为
USD 19.99 基础运费、首 500g 后 USD 8/kg、满 USD 199 且不超过 2kg 免邮、2 个工作日
处理加 8–22 个工作日运输；这是参考 DHL eCommerce 跨境 tracked standard 与保守
长距离时效的可逆启动值，不等于承运商保证。Store 元数据只声明“支持目的地”，并扫描拒绝
“所有地区必达、190+/220+、预付关税/税费”等假声明；找不到税务规则时保持 `DDU`，不能伪装为已代收零税费。
经营基准来源：DHL eCommerce 官方的
[International Shipping Services](https://www.dhl.com/us-en/home/ecommerce/shipping-services/international-shipping-services.html)
给出 Europe/Canada 4–8 工作日、rest-of-world 8–14 工作日及 DDU 税费到付边界；本站把
长距离上限放宽到 22 工作日。Stripe 官方
[Supported currencies](https://docs.stripe.com/currencies) 说明卡支付可覆盖 135+ 展示币种；
当前商品仍以 USD 展示，具体本地支付方式由 Checkout 按买家国家和账户资格动态显示。
源码契约测试从测试文件位置解析仓库根目录，不依赖调用者当前工作目录，保证本机、CI 与生产门禁执行同一组检查。
订单到 Checkout Session 的成功路径与缺少支付配置时的回滚由
`backend/tests/test_shop_release_gate.py` 在隔离测试库中验证，不向生产经营库写入烟测订单；
并按 [`商城生产发布门禁`](docs/phase2/runbooks/shop-production-release.md) 留存迁移、四库 RLS、
异机备份/恢复演练和支付 sandbox 全链路证据。

| 组件 | 职责 |
|------|------|
| **api** | REST + SSE/WS + JWT 多租户；平台管理面与平台静态资源；以 HTTP gateway 转发公开电商和管理 facade，不持有商城数据库凭据 |
| **shop-catalog / shop-order / shop-erp / shop-support** | 商品目录 · 交易履约 · 商家后台 · 客服工单 |
| **agent** | Agent 能力面：agents / models / memories / skills，以及 Run / Workflow / Eval / Experiment / RSI API |
| **worker** | Agent 服务的执行进程，从 `agent.execution.worker` 消费 Run 队列（compose replicas=3） |
| **scheduler** | 卡住 Run 恢复、审批过期、paused Run 自动 requeue |
| **event-relay / audit-writer / risk-consumer** | Kafka 事件分流、审计落库、风控评估 |
| **Flink** | 1 分钟窗口 7 指标聚合 → `risk-metrics`（JSON）；`flink-submit` 自动提交；默认 checkpoint 写 MinIO（`s3://map-flink-checkpoints/`） |
| **Doris** | 分析仓（事实 / ODS / DWD / MV）；routine load 消费 JSON topic；查询走 `app.analytics`（强制 tenant/env 谓词） |
| **sandbox-reaper** | 清理过期沙箱 |
| **burn-monitor / billing-reporter** | 预算燃烧率、Stripe 用量上报 |
| **nacos / new-api** | 配置与服务注册（可关）；LLM 网关 |

### Agent 引擎子系统（内嵌自动化）

下图仅为平台内嵌的 **AI Agent 运行时**（非整站唯一架构）。电商三端与微服务见上节。

![Agent 引擎架构（平台子系统）](WechatIMG451.jpg)

```
┌────────────────────────────────────────────────────────────────────────┐
│ 用户入口   工作台 · 审批 · 实时查看 · 产物下载 · ERP Agent / 导购对话        │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 接入层     JWT鉴权 → Tenant解析 → Workspace校验 → Message/Run创建 → SSE/WS  │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 业务域层   Tenant · Workspace · Session · Message · Run · RunEvent ...     │  ← 全表 tenant_id
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 调度层     Agent Run Queue → Scheduler → Distributed Lock                  │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 执行层     Agent Worker  →  Runner / Agent Loop                            │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ Runtime层  Agent · ModelRouter · Tools · Handoffs · Guardrails · Approval  │
│            Sandbox：gVisor Pod · Browser · Sidecar · exec API              │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 平台服务   Skill · Approval · Sandbox · Artifact · Usage · Policy · Billing │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 基础设施   PostgreSQL(RLS) · Redis · MinIO · Kafka · Flink · Doris · Compose（交易面 VPS 分服务） │
└────────────────────────────────────────────────────────────────────────┘
```

---

## ☁️ 免费云服务映射

架构组件全部可映射到免费额度云服务，零成本即可跑起完整平台：

| 组件 | 免费云服务方案 | 免费额度 |
|------|--------------|---------|
| 🗄 数据库 | Neon / Turso / Postgres | 每月 10 亿读写免费 |
| 📦 对象存储 | Cloudflare R2 / S3 / MinIO | 10GB 存储 + 100 万次读免费 |
| 📡 消息队列 | Redpanda / Kafka | 免费层 100MB/s 吞吐 |
| 📈 监控日志 | Axiom / Logtail | 每月 100GB 免费写入 |
| 👤 用户认证 | Supabase / Clerk | 月活 1 万内免费 |
| ⚡ 缓存 | Upstash | 每天 10k 请求免费 |

> 对应关系：PostgreSQL(RLS) → Supabase/Neon，Redis 事件总线与缓存 → Upstash，
> 产物存储 → Cloudflare R2，官网/静态页 → Cloudflare Pages。
> API / Worker / Scheduler 等常驻进程仍需一个容器宿主（任意免费 VPS 或
> 容器服务即可，见 `docker-compose.yml`）。

---

## 🔄 核心执行链路（8 步）

```
①发消息 → ②鉴权/权限 → ③创建Run并入队 → ④Worker启动Runner → ⑤模型推理
                                                                    ↓
⑧结果回填(Artifact/Usage/Events) ← ⑦审批/沙箱执行 ← ⑥ToolCall→Guardrails/Policy
```

| # | 步骤 | 实现要点 | 代码位置 |
|---|---|---|---|
| ① | 用户发消息 | 控制台 / REST / WebSocket | `app/api/routes_run.py` |
| ② | 鉴权与权限 | JWT(kid 轮换) → TenantMember → Workspace + RLS | `app/api/deps.py` |
| ③ | 创建 Run 入队 | 事务落库 → Kafka/Redis（按 tenant 分区有序） | `app/scheduling/queue.py` |
| ④ | Worker 启 Runner | 消费组 + 分布式锁 + XAUTOCLAIM 故障接管 | `agent/execution/worker.py` |
| ⑤ | 模型推理 | 成本评分选路 → 熔断 failover → 流式 delta | `app/runtime/model_router.py` |
| ⑥ | ToolCall 守卫 | AST 危险命令 + SSRF + 租户策略 + 预算预占 | `app/runtime/guardrails.py` |
| ⑦ | 审批/沙箱执行 | HITL 阻塞 + gVisor Pod exec（容器复用） | `app/runtime/sandbox.py` |
| ⑧ | 结果回填 | Message 落库 + 摘要/记忆写入 + Artifact + Usage + 事件广播 | `agent/execution/runner.py` |

---

## ⭐ 核心能力

> **同仓双边界**：MAP 同时交付可隔离 / 可审批 / 可计量 / 可观测的 **AI Agent 产品**与跨境多商家电商 **X 应用**。两者共享代码仓库但可独立构建、部署和运行；电商不复用 Agent 的进程、路由、就绪探针或发布门禁。需要时，独立 Agent 只能通过认证的内部 MCP 消费电商事实。

### A. Agent 基座（平台内核）

<table>
<tr><td width="50%" valign="top">

### 🔐 多租户隔离（4 层）
- **应用层**：ORM / API 自动注入 `tenant_id`
- **数据库**：PostgreSQL Row-Level Security 兜底
- **网络**：Sandbox NetworkPolicy 按租户隔离（K8s 模式）
- **配额**：Redis Lua 原子预占三级预算

### 📦 安全沙箱（3 后端可切换）
| 后端 | 隔离 | 场景 |
|---|---|---|
| `k8s+gVisor` | 内核级 | 沙箱后端选项（现网未启用，T-BIZ4） |
| `docker` | 容器级 | 单机 |
| `local` | 进程级 | 开发/CI / 现网 VPS 默认 |

### 🤖 多 Agent 编排
- Handoff 栈式交接
- Agents-as-Tools 子代理
- 检查点崩溃续跑 + pause/resume

### 🧠 Agent 记忆
- `session_summaries` 滚动会话摘要
- `memory_items` 四级作用域：`user` / `workspace` / `session` / `run`
- Runner 自动注入摘要 + 检索记忆
- 工具：`memory_search` · `memory_write` · `memory_update` · `memory_forget`
- REST：`/v1/memories` CRUD + 关键词检索（embedding 可选）

三期 3C5 另有一个本地、离线的 Memory/RAG optimization seam：它消费当前
Runner `retrieval.result` 信号形状，复用 Context/Memory/RAG 的离线 optimizer，
在 tenant/env scoped evidence、现有 `gate_change()`（全量 held-out）与独立人审后只生成 `shadow` draft 和
可回退 baseline，不会修改 Runner、检索 k/threshold 或任何真实流量。证据见
[`batch3C5-memory-rag-optimization-verification.md`](docs/phase3/evidence/batch3C5-memory-rag-optimization-verification.md)，
状态为 **PARTIAL**：真实 relevance authority、OptimizationJob 持久化、影子流量
和生产观察窗均未运行。

### 📚 Skill 目录与导入
- 内置精选目录（OpenAI / Anthropic 官方 Skill）
- HTTPS `SKILL.md` 安全拉取 + frontmatter 解析
- 预览后安装，同名冲突 HTTP 409
- 控制台配置页一键安装

</td><td width="50%" valign="top">

### 💰 成本智能
```
有效成本 = 名义成本/(1-失败率) + 延迟惩罚
```
- 跨 Worker Redis 共享 EWMA
- ε-greedy 探索 + 熔断 failover
- **三级预算硬熔断**（run / 租户日 / 平台日）
- EWMA 烧钱预测 → 三级告警

### 🛡 风控引擎
- AST 白名单 DSL（拒绝注入）
- Redis pub/sub **秒级热更新**
- 4 类动作：throttle / flag / pause / notify
- cooldown 去重 + dry-run 回放

### 📊 全链路可观测
- RunEvent 全量审计（Kafka→PG 幂等）
- 分析事实 Kafka JSON → Doris（routine load）
- OpenTelemetry Tracing
- 管理员审计回放 + 路由仪表盘

### 💳 平台计费（Stripe）
阶梯 metered · 多币种 · 优惠券 · **双订阅模型**（年付 licensed ↔ 月付 metered）· 席位 proration

</td></tr>
</table>

#### 🔁 Run 状态机

```
queued ──► running ──► awaiting_approval ──► running
   ▲          │  │                            │
   │          │  └──────► paused ◄────────────┘
   │          │             │
   │          │   (resume: paused ──► queued 重新入队)
   │          ▼             ▼
   └──────  completed / failed / cancelled
```

- **CAS 状态变更**（`WHERE status=from`）→ Worker 与风控并发安全
- **安全点暂停**：仅在 iteration 边界 / 审批间隙截停，保证检查点自洽
- **PAUSED 是正常出口**：Worker ack 不进 DLQ，不污染失败率 EWMA

### B. 垂直应用 · 跨境电商（首个 X App）

独立经营面：多商家开店卖货、买家跨店采购。可选 Agent 只能通过认证的内部 MCP 读取电商事实，不参与电商核心交易 Authority。

<table>
<tr><td width="50%" valign="top">

### 🛒 买家商城（Storefront）
- 入口 `/store/`：React SPA，游客亦可下单
- 商品 / 分类 / 购物车 / 优惠券 / 地址簿
- Stripe + Waffo 支付；运费分区与库存原子扣减
- 约 22 语种 i18n、SEO（JSON-LD / sitemap / SSR 兜底）

### 🏪 商家 ERP
- 入口 `/erp/`：租户级唯一经营工作台
- 商品 · SKU · 仓存台账 · 采购 PO · 履约发货
- 刊登 / 搬家任务、营销券、售后审批、客服工单
- API/Webhook、数据迁移和数据资产工具均由电商工作台自身提供

</td><td width="50%" valign="top">

### 🛠 平台治理（Admin）
- 入口 `/admin/`：租户与商家治理、风控与运维看板
- 不承载租户日常卖货（卖货在 ERP）

### 📦 电商微服务边界
| 服务 | 职责 | 物理数据库 | 跨域方式 |
|---|---|---|---|
| `shop-catalog` | 分类、商品、规格、评价、内容/SEO | `shop_catalog` | Catalog internal HTTP API |
| `shop-order` | 下单、支付、退款、运费、券、履约 | `shop_order` | Order internal HTTP API + outbox |
| `shop-erp` | 商家后台、采购/库存、渠道、CRM 销售、营销控制面 | `shop_erp` | ERP internal HTTP API + outbox |
| `shop-support` | 客服工单、SLA | `shop_support` | Support internal HTTP API |

平台 API 只保留认证、授权和 HTTP facade；它不加载上述服务的 router/ORM，
也不持有四个商城数据库凭据。每库由 `*_admin` 执行 schema 迁移，应用只使用
`*_runtime`（`NOSUPERUSER`、`NOBYPASSRLS`）。旧 volume 的 bootstrap 账号升级
流程见 `backend/deploy/bootstrap-shop-db-admin.sql` 与
`backend/deploy/upgrade-shop-db-runtime-role.sql`。

内部 MCP 兼容适配器是可选的 **Agent ↔ 电商适配器**，只供显式启用的独立 Agent 集成；它不属于电商入口、readiness、发布门禁或交易 Authority。电商部署默认不播种、不启动也不调用 Agent / Workflow。

### 🔗 卖货主路径
`注册开店 → 上架 → 收款 → 履约 → 售后`；支付/取消/webhook 防资损（预检、复活、退款对账）

</td></tr>
</table>

---

## 🛠 技术栈

| 层 | 选型 |
|---|---|
| **API** | FastAPI · JWT(kid 轮换 + refresh rotation) · SSE · WebSocket |
| **数据库** | PostgreSQL 16 · SQLAlchemy async · **Alembic 迁移** · **RLS** |
| **缓存/锁/队列** | Redis 7（分布式锁 / 配额 / pub-sub 桥接） |
| **事件总线** | Kafka + Schema Registry / Avro + DLQ（可降级 Redis） |
| **流计算** | Apache Flink（1 分钟窗口 7 指标 → `risk-metrics` JSON） |
| **分析仓** | Apache Doris 4.0（本机 compose 单节点 FE+BE；routine load / PG 批同步） |
| **沙箱** | `local` / `docker` / `k8s+gVisor` 三后端；现网交易面按 T-BIZ4 走 VPS compose（默认 `local`） |
| **对象存储** | S3 / MinIO |
| **模型** | 多 Provider（OpenAI / Anthropic / vLLM）+ 成本选路 + 熔断 |
| **计费** | Stripe |
| **可观测** | OpenTelemetry + RunEvent 审计 + Doris 分析仓 |
| **前端（平台端 + X 应用）** | Vite + React + TypeScript + Tailwind；平台 Admin 仅提供跨租户治理、电商监管与系统运维，不承载 Agent 配置/运行/工作流/MCP/评测；平台端源码在 `webfront/`，电商 ERP/Storefront 源码在 `MAPstore/webfront/`，构建产物分别由后端以绝对静态目录托管 `backend/app/static/admin/` 与 `MAPstore/static/{erp,store}/`，不依赖启动 cwd。|
| **前端（官网/条款/desktop）** | 静态 HTML，后端 `StaticFiles` 托管；官网 `/site/` 提供多语言产品叙事、Agent 工作流示意、跨产品入口、canonical / Open Graph / JSON-LD 与同源 SVG 产品图标 |

---

## 🚀 快速开始

### 前置要求

- Docker & Docker Compose v2
- Python 3.12+（本地开发可选）
- 运行 Agent 需配置 **OPENAI_API_KEY**（或自定义 Provider）

### 60 秒启动（本地 mock 沙箱，默认 Redis 事件总线）

`.env.example` 默认 `SANDBOX_BACKEND=local`、`EVENT_BUS=redis`，**无需 Kafka 即可跑通对话**。

```bash
git clone https://github.com/QiShengZhao/MAP.git && cd MAP
cp .env.example .env
# 编辑 JWT_SECRET（≥32 字节）、OPENAI_API_KEY

# 1. 基础设施 + 核心服务
docker compose up -d postgres redis minio api worker scheduler sandbox-reaper

# 2. 仅初始化 Platform / Agent authority 数据库（Alembic 建表 + 启用 RLS）
docker compose --profile platform-tools run --rm platform-db-migrate
# 等价于：alembic upgrade head
```

| 服务 | 地址 |
|---|---|
| 🖥 控制台 | http://localhost:8000 |
| 📖 API 文档 | http://localhost:8000/docs |
| ❤️ 健康检查 | http://localhost:8000/healthz |
| 🗄 MinIO Console | http://localhost:29001（minioadmin / minioadmin） |

> **宿主端口**（容器内端口不变，容器互访仍用服务名）：Postgres `5433`、Redis `6380`、MinIO `29000/29001`、Nacos `18848/19848`、Kafka `19092`。原因见 [ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md)。

### 完整模式（Kafka + Flink + Doris + 事件消费者）

此命令用于需要独立 Agent/分析拓扑的完整本地模式，不是电商核心发布路径。

```bash
docker compose up -d
docker compose --profile platform-tools run --rm platform-db-migrate
```

| 服务 | 地址 |
|---|---|
| 🌊 Flink UI | http://localhost:8082 |
| 📋 Schema Registry | http://localhost:8081 |
| 📊 Doris FE HTTP / MySQL | http://localhost:8030 · `localhost:9030` |
| 🗄 MinIO API / Console | http://localhost:29000 / http://localhost:29001 |

> `flink-submit` 会在 JobManager 就绪后自动提交 `risk-metric-aggregation` 作业。Doris 表与 routine load 由 `backend/analytics/` 脚本创建（见该目录 DDL / ingest）。4F 新增/升级 DDL [`012_ods_analytics_events_signal.sql`](backend/analytics/ddl/012_ods_analytics_events_signal.sql) 与 [`013_fact_outcomes_correlation.sql`](backend/analytics/ddl/013_fact_outcomes_correlation.sql)；文件存在不等于 Doris 已在目标环境执行，当前真实 Doris upgrade 仍未验证。

### 第一次使用

```
1. 打开控制台 → 注册租户（自动成为 owner）
2. 登录（多租户时选择租户）→ 选择工作区 → 输入任务 → Ctrl+Enter 发送
3. (admin) 风控页：规则 CRUD / dry-run / 暂停管理
   运维页：Run 列表 / 审计时间线 / 模型路由 / 沙箱
   配置页：Policy / Agents / Skills（目录安装）/ Billing
```

### 本地开发（Python 热重载）

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
cp .env.example .env

# 改 DATABASE_URL / REDIS_URL / S3_ENDPOINT 为 localhost（宿主端口，不是容器内端口）
docker compose up -d postgres redis minio
cd backend
DATABASE_URL=postgresql+asyncpg://agent_admin:agent_admin@localhost:5433/agent_platform \
  python scripts/init_db.py

# 后端代码在 backend/ 下运行，根目录 agent 包通过 PYTHONPATH 注入
PYTHONPATH=.. uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload   # 终端 1
PYTHONPATH=.. python -m agent.execution.worker                          # 终端 2
PYTHONPATH=.. python -m app.scheduling.scheduler                        # 终端 3
```

### 数据库迁移

```bash
cd backend
alembic current                    # 以目标数据库实际状态为准
alembic heads                      # 当前仓库应为单头：0183
alembic history                    # 0001 初始 schema → … → 0183 trade fact fields
../.venv-test/bin/python scripts/check_alembic_revisions.py  # 检查单头与实际 revision 数
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

> 迁移使用同步 `psycopg2`；应用运行时仍用 `asyncpg`，`DATABASE_URL` 在 `alembic/env.py` 中自动转换。
> `alembic/env.py` 会显式注册仓库根目录与 `backend/` 导入根，因此从仓库根、`backend/`、CI 或迁移容器执行时都能一致加载 `MAPstore`、`agent` 与 `app` 模型，不依赖调用终端预设 `PYTHONPATH`。
> PostgreSQL 按 revision 分事务执行迁移，避免多次全表重放 RLS 时把整条迁移链的 relation locks 一直持有到 `head`、耗尽默认 `max_locks_per_transaction`；每个已完成 revision 都以 Alembic 版本号作为可审计前滚边界。
> 上述 `init_db` / Alembic 命令只适用于 Platform / Agent authority 数据库，**绝不能**指向已拆分的 Order 或 ERP 物理库。已有电商库的唯一发布路径是 `python scripts/commerce_schema_release.py apply-and-verify [--target order|erp]`（Compose 见下文）：它要求且只读取 `ORDER_DATABASE_ADMIN_URL` / `ERP_DATABASE_ADMIN_URL`，在单个 owner 事务中做增量 schema bootstrap、receipt hardening、owner-scoped RLS/grant 与验证。它不执行全局 `RLS_SQL`、不读写其他域表、更不运行 `schema-prune`；ERP 的 legacy `erp_agent_*` 表只会作为 unmanaged 对象报告。`split_databases.py migrate` 仍用于新的受控拆库/开发路径；对已有生产 Order/ERP 库不作为发布入口。
> Platform / Agent 生产库需为运行时角色执行 `backend/deploy/postgres-init.sql`（CI 与 compose 已包含），可用 `python scripts/check_rls.py` 验证 RLS 不可绕过；Order/ERP 的发布时 RLS 验证必须由 `commerce_schema_release.py verify` 完成，不能把通用扫描器作为电商库发布入口。
> 历史 `0037` 的 ERP 部分唯一索引及 `0113` 的 lineage 唯一约束均兼容 `0001` 已按当前模型预建对象的空库路径：存在时幂等复用，不存在时按历史迁移补齐；因此从空库执行完整迁移链与目标 PostgreSQL 前滚可使用同一迁移语义。

---

## 📂 项目结构

> ### ⚠️ AI / Agent 强制约定（不可跳过）
>
> **凡改动本仓库的目录布局、模块边界、入口文件、微服务拆分、前端应用位置、迁移 head、部署拓扑、或关键路径语义时，必须在同一变更中同步更新本节「项目结构」与「🏗 架构总览」。**
>
> - 新增 / 删除 / 重命名目录或关键文件 → 立刻改本节树与注释
> - 职责迁移（如 API 从 `backend` 迁到 `MAPstore/services/*`）→ 立刻改边界说明、路径注释与架构拓扑图
> - 服务端口 / compose 拓扑 / 三端入口变化 → 立刻改「🏗 架构总览」
> - **任何代码、测试、迁移、配置、构建或部署变更，都必须在同一变更中同步更新 `README.md`**；即使目录结构未变，也要更新相关状态、能力、API、验证或部署说明
> - **禁止**只改代码、让文件说明滞后；未同步更新视为未完成
> - 提交前必须检查：只要暂存区含代码类变更，暂存区就必须同时包含 `README.md`
>
> 权威位置：`README.md` →「📂 项目结构」+「🏗 架构总览」。Cursor 规则见 `.cursor/rules/readme-structure-sync.mdc`。

<details>
<summary><b>点击展开完整目录树</b></summary>

```
MAP/                                # Monorepo 根（部署编排与文档）
├── backend/                        # 🖥 总后端（FastAPI API / Worker / Scheduler / 基础设施）
│   ├── app/
│   │   ├── main.py                    # FastAPI 入口 + 静态资源托管
│   │   ├── config.py                  # 全配置 + 生产环境强校验
│   │   │
│   │   ├── infra/                     # 基础设施层（db / redis / object_storage / cache / AI·社交爬虫 UA …）
│   │   ├── domain/                    # 平台/共享领域模型；纯电商模型仅位于 MAPstore/backend/domain
│   │   │
│   │   ├── api/                       # 接入层（deps + 26× routes_*.py）
│   │   │   ├── deps.py                #   JWT → Tenant → Workspace
│   │   │   ├── routes_auth.py · routes_run.py · routes_stream.py · routes_ws.py
│   │   │   ├── routes_approval.py · routes_artifact.py · routes_usage.py
│   │   │   ├── routes_skill.py · routes_agent.py · routes_policy.py · routes_memory.py
│   │   │   ├── routes_sandbox.py · routes_billing.py · routes_admin.py · routes_risk.py
│   │   │   ├── routes_internal.py     #   Sidecar 回调
│   │   │   ├── routes_platform.py · routes_platform_ops.py · routes_platform_agent.py
│   │   │   ├── routes_agent_accounts.py · routes_eval.py · routes_annotation.py
│   │   │   ├── routes_mcp.py · routes_workflow.py · routes_workspace.py
│   │   │   └── routes_seo.py          #   sitemap / SSR 商品页 / llms.txt
│   │   │
│   │   ├── scheduling/                # 调度层（queue · lock · scheduler）
│   │   ├── runtime/                   # 模型路由 / 预算 / 沙箱 / 防护
│   │   ├── eventbus/                  # Kafka 事件总线（relay / audit / risk / dlq）
│   │   ├── risk/                      # 风控规则引擎（expression · engine）
│   │   ├── platform_services/         # 策略 / 用量 / 计费 / Artifact（不含电商适配）
│   │   ├── security/                  # JWT 轮换 · headers · 限流 · 密码 · SecretBox
│   │   ├── observability/             # Tracing 等
│   │   ├── packs/                     # 平台 Domain Pack（Commerce Pack 仅位于 MAPstore）
│   │   ├── analytics/                 # 分析查询服务层（强制 tenant/env 谓词；3I Data API 地基）
│   │   ├── i18n/                      # 站点文案（site_texts）
│   │   │
│   │   └── static/                    # StaticFiles 以 main.py 绝对路径托管（不依赖启动 cwd）
│   │       ├── admin/                  #   平台管理控制台（React，webfront/apps/console 产物）
│   │       ├── billing/ · pricing/ · privacy/ · terms/ · site/ · desktop/  # site 含产品 SVG 图标与多语言官网模板
│   │       ├── css/ · js/             #   共享样式与脚本
│   │       └── robots.txt
│   │
│   ├── alembic/                       # 数据库迁移
│   │   ├── env.py
│   │   └── versions/
│   │       ├── 20250611_0001_initial_schema.py
│   │       ├── ……                       #   中间版本（RLS / 记忆 / 电商 / 履约 / ERP merge …）
│   │       ├── 20260819_0127_experiment_platform.py      #   实验平台
│   │       ├── 20260819_0128_experiment_execution.py     #   Shadow / Report 落表
│   │       ├── 20260819_0129_order_erp_stock_outbox.py   #   订单库存 outbox
│   │       ├── 20260819_0130_order_domain_events.py      #   订单领域事件
│   │       ├── ……                                        #   后续平台/电商/ERP 演进
│   │       ├── 20260830_0170_marketing_audience_flow_reliability.py # Campaign/Flow 可靠性
│   │       ├── 20260830_0171_crm_contact_merge.py        #   CRM 联系人合并 lineage
│   │       ├── 20260831_0172_outcome_event_relay.py      #   Platform→ERP 决策结算可靠 relay
│   │       ├── 20260831_0173_model_route_policies.py     #   模型路由权重/回滚 authority
│   │       ├── 20260831_0174_billing_webhook_receipts.py #   Waffo 订阅回调持久回执
│   │       ├── 20260901_0175_crm_deal_pipelines.py       #   CRM 多销售管道与阶段
│   │       ├── 20260901_0176_fulfillment_routing_rules.py #   履约路由规则与批次分配
│   │       ├── 20260901_0177_marketing_provider_feedback_receipts.py # provider feedback 回执账本
│   │       ├── 20260902_0178_fulfillment_carrier_fallbacks.py #   承运商有序备用通道
│   │       ├── 20260902_0179_commerce_signal_contract.py #   CommerceSignal v1 envelope
│   │       ├── 20260902_0180_outcome_correlation.py #   DecisionOutcome correlation
│   │       ├── 20260902_0181_import_preview_apply.py #   ERP 跨平台商品导入 Preview/Apply
│   │       ├── 20260904_0182_trade_documents.py #   ERP 外贸单据版本化快照
│   │       ├── 20260904_0183_trade_fact_fields.py # 商品 HS/原产国与采购币种
│   │       ├── 20260907_0184_order_webhook_receipts.py # ORDER 验签 webhook delivery receipt
│   │       ├── 20260907_0185_yunexpress_booking_receipts.py # ERP 云途建单证据链
│   │       └── 20260907_0186_payment_refund_receipts.py # ORDER provider-confirmed refund receipt（当前 head）
│   ├── analytics/                     # 三期数据面（与 app/analytics 查询层分开）
│   │   ├── ddl/                       #   000 库 → 007 冷热策略（维/事实/ODS/DWD/MV）
│   │   ├── ingest/                    #   routine_load · pg_sync · domain_events_bridge
│   │   ├── doris/ (fe.conf · be.conf)
│   │   └── doris_client.py
│   ├── sidecar/ (watcher.py · Dockerfile)
│   ├── browser/Dockerfile             # Headless Chromium
│   ├── sandbox/Dockerfile             # 沙箱主镜像
│   ├── flink/ (Dockerfile · risk_job.py · metrics_transform.py · configure-flink.sh)
│   ├── scripts/ (init_db.py · commerce_schema_release.py · init_stripe.py · seed_shop.py · check_rls.py · rotate_channel_secrets.py · …)
│   ├── deploy/ (k8s.yaml · k8s-local.yaml · k8s-shop.yaml · gvisor-runtimeclass.yaml · postgres-init.sql)
│   ├── tests/                         # pytest + fakeredis + aiosqlite
│   ├── requirements.txt · requirements-dev.txt · requirements-flink.txt
│   └── alembic.ini · pytest.ini
│
├── agent/                         # 🤖 智能体微服务（二期四引擎 + 三期智能闭环的唯一实现）
│   ├── main.py                        # Agent API 入口（定义/记忆/技能/执行/工作流/Eval/Experiment/RSI）
│   ├── __init__.py                    # 对外能力入口（AgentRegistry / ToolRegistry / MemoryService …）
│   ├── Dockerfile · requirements.txt  # 独立 Agent 镜像；包含共享平台层与 Commerce Pack
│   ├── runtime/ (agents.py · state.py · tools.py)
│   ├── memory/service.py              # 会话摘要 + 长期记忆
│   ├── skills/ (catalog.py · importer.py)
│   ├── engine/                        # 二期 Loop · Graph · Harness · RSI · Eval · Reward · Failure
│   ├── execution/                     # Worker · Runner · 状态机 · Pause/Resume · Workflow
│   └── intelligence/                  # 三期 Eval Registry · Outcome · Reward · Experiment · Governance
│
├── MAPstore/                       # 🛒 首个垂直 X 应用：跨境电商（唯一物理实现目录）
│   ├── services/                      # catalog / order / erp / support 微服务 + 电商镜像；shop_erp/fulfillment_rules*.py 为履约规则 authority/API
│   ├── packs/commerce/                # Commerce Domain Pack
│   ├── backend/
│   │   ├── domain/                    # 纯电商 ORM 模型（ERP / 商品 / 店面 / UGC / 亚太等）
│   │   └── platform_services/         # tax / FX / RMA / 结算 / 支付 / 物流等电商适配
│   ├── webfront/apps/
│   │   ├── shopfront/                 # 买家商城 React 源码
│   │   └── erp/                       # 商家后台 React 源码（LogisticsPage + FulfillmentRulesPage）
│   └── static/ (store/ · erp/)        # 两个 X 应用的生产构建产物
│
├── client/desktop/                # 💻 Tauri 桌面端（壳，加载服务端 /desktop/）
│
├── webfront/                      # 🌐 Web 前端（npm workspaces · Vite + React + TS + Tailwind）
│   ├── apps/
│   │   ├── client/                    #   智能体工作台
│   │   ├── console/                   #   管理员控制台
│   │   └── source-extension/          #   浏览器扩展壳
│   └── packages/shared/               #   共享包（api / auth / i18n / ui / types / 设计令牌）
│
├── docs/                          # 设计与阶段文档
│   ├── phase1/ (plans · specs · seo · summary …)
│   ├── phase2/ (plan · batch0 · batchB · batchC · batchF · decisions · engine)
│   ├── phase3/ (plan · batch3A–3J · adr · evidence · parallel-plan)
│   └── microservices/
│
├── .cursor/rules/                 # AI 强制约定（含 readme-structure-sync.mdc）
├── .github/workflows/ (ci.yml · desktop.yml)
├── docker-compose.yml · Dockerfile · llms.example.txt
├── .env.example · .env.production.example
└── README.md                      # ← 本节为权威文件说明，结构变更必须同步更新
```

</details>

---

## ⚙️ 配置与灰度开关

所有重大组件均带灰度开关，可独立回退：

| 开关 | 取值 | 开发默认 | 说明 |
|---|---|---|---|
| `EVENT_BUS` | `kafka` / `redis` | **`redis`** | 事件总线后端 |
| `EVENT_SERIALIZATION` | `avro` / `json` | **`json`** | 序列化格式 |
| `SANDBOX_BACKEND` | `k8s` / `docker` / `local` | **`local`** | 沙箱后端 |
| `ROUTE_STRATEGY` | `cost` / `round_robin` / `manual` | `cost` | 模型路由策略 |
| `MODEL_ROUTE_POLICY_ENABLED` | `true` / `false` | **`false`** | 启用 PLATFORM 权威 provider 权重；authority 故障失败关闭 |
| `SANDBOX_RUNTIME_FALLBACK` | `true` / `false` | `true` | 模型 failover |
| `RELAY_MIRROR_JSON` | `true` / `false` | compose 内 `true` | 镜像 JSON 流给 Flink / Doris routine load |
| `EVENT_SCHEMA_V3_ENABLED` | `true` / `false` | **`false`** | RunEvent v3 生产者灰度（env/版本/step 成本） |
| `NACOS_ENABLED` | `true` / `false` | **`false`** | Nacos 配置中心 + 注册中心开关 |

### 🌀 Nacos（配置中心 + 注册中心）

`NACOS_ENABLED=true` 时启用：

1. **配置中心**：启动时从 `NACOS_DATA_ID`（默认 `map-config`，JSON 格式）拉取配置覆盖本地 `.env`——所有配置项统一在 Nacos 管理，`.env` 只保留 Nacos 连接信息与 `NACOS_ENABLED`。
2. **注册中心**：电商核心的五个应用容器（`api` / `shop-catalog` / `shop-erp` / `shop-order` / `shop-support`）启动时自动注册到 Nacos 并维护心跳（5s），支持服务发现。独立 Agent 若启用，使用自己的启动与注册流程，不纳入电商启动示例或依赖。

```bash
# 1. 启动基础设施（含 nacos）
docker compose up -d postgres redis minio nacos

# 2. 首次发布初始配置到 Nacos（后续在 Nacos 控制台 http://localhost:18848/nacos 修改）
docker compose --profile tools run --rm nacos-init

# 3. 启用 Nacos 后启动电商核心应用容器（Agent 为可选独立系统）
# .env 中设 NACOS_ENABLED=true
docker compose up -d api shop-catalog shop-erp shop-order shop-support
```

- Nacos 控制台：http://localhost:18848/nacos（默认账号 `nacos` / `nacos`）
- `NACOS_ENABLED=false`（默认）时行为与拆分前完全一致，全部走本地 `.env`
- Nacos 不可达时**静默降级**：服务仍按本地配置启动（注册失败不阻塞，心跳失败自动忽略）

> 完整配置见 [`.env.example`](.env.example)；生产模板见 [`.env.production.example`](.env.production.example)。

---

## 📡 API 速查

> 全项目 HTTP API 总览，按模块分组。**总后端**（`backend`，默认 `:8000`）承载 Agent 引擎、平台管理面与 SSR 页面；**电商业务**由独立微服务承载，经网关聚合到 `/v1/shop`（catalog + order）、`/v1/erp`、`/v1/support` 前缀。完整交互式文档见 `/docs`（Swagger）与 `/redoc`。

| 模块 | 前缀 | 归属 | 主要资源 |
|---|---|---|---|
| 认证 / 多租户 | `/v1/auth` | 总后端 | 注册·登录·OAuth·租户切换 |
| 对话与运行 | `/v1/messages` `/v1/runs` `/v1/ws` | 总后端 | 消息·运行·SSE·WebSocket |
| 审批 | `/v1/approvals` | 总后端 | 人工审批闸门 |
| 智能体 / 模型 | `/v1/agents` `/v1/models` | 总后端 | Agent CRUD·模型 |
| 记忆 | `/v1/memories` | 总后端 | 长期记忆 |
| Skills | `/v1/skills` | 总后端 | 技能安装/目录 |
| 工作流 | `/v1/workflows` `/v1/workflow-runs` | 总后端 | 工作流编排 |
| 工作区 | `/v1/workspaces` | 总后端 | 工作区/会话 |
| 风控 | `/v1/risk` | 总后端 | 规则·事件·暂停 |
| 用量与预算 | `/v1/usage` | 总后端 | 用量·预算·预测 |
| 计费与支付 | `/v1/billing` | 总后端 | Stripe·Waffo·席位 |
| MCP 服务器 | `/v1/mcp-servers` | 总后端 | MCP 连接 |
| 沙箱 | `/v1/sandboxes` | 总后端 | 代码沙箱 |
| 产物 | `/v1/artifacts` | 总后端 | 运行产物 |
| 平台管理面 | `/v1/platform` | 总后端（admin） | 租户/商品/订单/店铺/结算 |
| 平台运维 | `/v1/admin` | 总后端（admin） | 运行监控/成员 |
| 内部 API | `/internal/platform` | 服务间 | 租户/用户/店铺查询 |
| 政策 | `/v1/policy` | 总后端 | 策略 |
| Eval Registry | `/v1/eval` | 总后端（admin） | 套件·运行·门禁·回归·背离 |
| 标注 | `/v1/annotation` | 总后端（admin） | 标注任务领取/提交 |
| SEO / 页面 | `/sitemap.xml` `/product/*` `/shop/*` | 总后端（SSR） | 搜索引擎/落地页 |
| 商城前台 | `/v1/shop`（catalog + order） | shop_catalog / shop_order | 商品·下单·订单·售后 |
| 商家后台 | `/v1/erp` | shop_erp | 商品·库存·采购·履约·站点·CRM |
| 客服 | `/v1/support` | shop_support | 工单 |

<details>
<summary><b>认证 / 多租户</b></summary>

```http
POST /v1/auth/register               注册租户（自动 owner）
POST /v1/auth/login                 登录 → access + refresh（可选 tenant_id）
POST /v1/auth/login-code            邮箱验证码登录
POST /v1/auth/email-code            发送邮箱验证码
POST /v1/auth/refresh               刷新（rotation：旧 token 立即吊销）
POST /v1/auth/switch-tenant         切换租户 → 新 access + refresh
POST /v1/auth/tenants               创建租户
POST /v1/auth/logout                登出（jti 加黑名单）
GET  /v1/auth/oauth/providers       OAuth 提供方列表
GET  /v1/auth/oauth/{provider}/start   OAuth 发起
GET  /v1/auth/oauth/{provider}/callback OAuth 回调
```

</details>

<details>
<summary><b>对话与运行（Agent 引擎）</b></summary>

```http
POST   /v1/messages                 发消息 → 创建 Run
GET    /v1/runs/{id}               Run 详情
POST   /v1/runs/{id}/cancel        终止 Run
GET    /v1/runs/{id}/events        Run 事件流
GET    /v1/runs/{id}/stream        SSE 流式输出（token 走 query）
GET    /v1/sessions/{id}/messages  会话历史（含 run_id / run_status）
POST   /v1/approvals/{id}/decide   审批决定 {"approved": true|false}
WS     /v1/ws                       实时事件 WebSocket（token 鉴权）
```

</details>

<details>
<summary><b>审批 · 智能体 · 产物</b></summary>

```http
# 审批闸门
GET    /v1/approvals               待审批列表
POST   /v1/approvals/{id}/decide   审批决定

# 智能体与模型
POST   /v1/agents                  创建智能体
GET    /v1/agents                  智能体列表
PUT    /v1/agents/{agent_id}       更新智能体
GET    /v1/models                  模型列表（含路由策略）

# 运行产物
GET    /v1/artifacts               产物列表
GET    /v1/artifacts/{id}/download 下载产物
```

</details>

<details>
<summary><b>记忆 · Skills · 工作流 · 工作区</b></summary>

```http
# 长期记忆（scope: user|workspace|session|run）
GET    /v1/memories                检索
POST   /v1/memories                创建
PATCH  /v1/memories/{id}           更新
DELETE /v1/memories/{id}           软删除

# Skills（admin 安装）
GET    /v1/skills                  已安装列表
POST   /v1/skills                  手动创建
GET    /v1/skills/catalog          精选目录（含 installed 标记）
POST   /v1/skills/import/preview   预览远程 SKILL.md
POST   /v1/skills/import           安装（catalog_id 或 url）
PUT    /v1/skills/{id}             更新
DELETE /v1/skills/{id}             删除

# 工作流
POST   /v1/workflows               创建
GET    /v1/workflows               列表
GET    /v1/workflows/{id}          详情
PUT    /v1/workflows/{id}          更新
DELETE /v1/workflows/{id}          删除
POST   /v1/workflows/{id}/validate 校验
POST   /v1/workflows/{id}/runs     触发运行（workflow-runs）

# 工作区
POST   /v1/workspaces              创建
GET    /v1/workspaces              列表
GET    /v1/workspaces/{id}/sessions 会话列表
POST   /v1/workspaces/{id}/members  添加成员
```

</details>

<details>
<summary><b>风控</b></summary>

```http
GET    /v1/risk/rules              规则列表
POST   /v1/risk/rules              创建规则
PUT    /v1/risk/rules/{id}         更新
PATCH  /v1/risk/rules/{id}/toggle  启停
DELETE /v1/risk/rules/{id}         删除
POST   /v1/risk/rules/dry-run      试运行（不执行动作）
GET    /v1/risk/incidents          事件列表
GET    /v1/risk/pause/status       暂停状态
DELETE /v1/risk/pause              解除租户暂停
POST   /v1/risk/runs/{id}/pause    暂停 Run（安全点生效）
POST   /v1/risk/runs/{id}/resume   恢复 Run
```

</details>

<details>
<summary><b>Eval Registry /v1/eval · 标注 /v1/annotation（平台账号）</b></summary>

```http
# Eval Registry（require_platform_admin）
POST   /v1/eval/cases                      注册评测用例
GET    /v1/eval/cases                      用例列表
POST   /v1/eval/suites                     创建套件
GET    /v1/eval/suites                     套件列表
GET    /v1/eval/suites/{suite_key}         套件详情
POST   /v1/eval/suites/{suite_key}/versions 新版本
POST   /v1/eval/suites/{suite_key}/runs    触发运行
GET    /v1/eval/suites/{suite_key}/runs    运行列表
GET    /v1/eval/runs/{run_id}              运行详情
GET    /v1/eval/runs/{run_id}/results      结果
GET    /v1/eval/suites/{suite_key}/gate    门禁状态
GET    /v1/eval/suites/{suite_key}/regression 回归
GET    /v1/eval/suites/{suite_key}/divergence 背离
POST   /v1/eval/suites/{suite_key}/gate/freeze   冻结门禁
POST   /v1/eval/suites/{suite_key}/gate/unfreeze 解冻

# 标注工作台
POST   /v1/annotation/tasks                创建任务
GET    /v1/annotation/tasks                任务列表
GET    /v1/annotation/tasks/{id}           详情
POST   /v1/annotation/tasks/{id}/claim     领取（冲突 409）
POST   /v1/annotation/tasks/{id}/submit    提交
POST   /v1/annotation/tasks/reclaim-expired 回收过期领取
```

</details>

<details>
<summary><b>用量与预算 · 计费与支付</b></summary>

```http
# 用量与预算
GET    /v1/usage/summary           用量汇总
GET    /v1/usage/budget            预算
GET    /v1/usage/budget/forecast   烧钱预测

# 计费与支付（Stripe + Waffo）
GET    /v1/billing                 订阅/账单详情
POST   /v1/billing/checkout        Stripe 结账
POST   /v1/billing/portal          账单门户
POST   /v1/billing/interval        切换计费周期
GET    /v1/billing/seats           席位
PUT    /v1/billing/seats           调整席位
POST   /v1/billing/coupon          兑换优惠码
GET    /v1/billing/preview         费用预览
GET    /v1/billing/promo/{code}/validate 促销码校验
POST   /v1/billing/waffo/checkout  Waffo 结账
POST   /v1/billing/waffo-webhook   Waffo 回调（签名校验 + PLATFORM 持久幂等回执）
POST   /v1/billing/stripe-shop-webhook  Stripe 支付回调（内部）
```

</details>

<details>
<summary><b>MCP 服务器 · 沙箱</b></summary>

```http
# MCP 服务器
POST   /v1/mcp-servers             注册
GET    /v1/mcp-servers             列表
PUT    /v1/mcp-servers/{id}        更新
DELETE /v1/mcp-servers/{id}        删除
POST   /v1/mcp-servers/{id}/test   连通性测试

# 商城内置 MCP（Compose 内网地址）
POST   http://shop-order:8000/mcp  # operations.overview / orders.* /
                                   # fulfillment.list_exceptions /
                                   # refunds.list_pending；仅只读事实
POST   http://shop-erp:8000/mcp    # 商品、库存、补货、采购与供应商只读查询

# 代码沙箱（gVisor）
GET    /v1/sandboxes               沙箱列表
DELETE /v1/sandboxes/{id}          销毁
POST   /v1/sandboxes/{id}/exec     执行命令
```

仅在显式启用独立 Agent 产品、并由 Agent 侧部署流程调用时，才使用
[`backend/scripts/seed_commerce_operator_mcp.py`](backend/scripts/seed_commerce_operator_mcp.py)
为一个租户创建可撤销的 `commerce-operator-mcp` 服务账号（`operator` 角色与
`commerce:read` / `erp:read` 最小 scope），把其非敏感账号 ID 注册到 `shop-mcp` 和
`erp-mcp` 两个连接，并按需播种只读的「商城日常运营巡检」Agent/工作流。该脚本
不是电商 Compose 启动、迁移或发布门禁的一部分；电商部署默认不创建这些账号、连接
或工作流。运行时会为每次 MCP 调用签发短时断言；商城服务再实时校验账号仍处于
启用状态，因此配置不保存服务账号明文密钥，撤销即时生效。人类直接调用仍要求租户
`owner/admin` JWT。

商城 MCP 的订单数据始终按卖家租户过滤，买家邮箱和地址只返回最小化脱敏快照。Shop
与 ERP MCP 默认都只提供受租户和 scope 限制的只读事实：Shop 为经营、订单、履约异常
和退款待办，ERP 为商品、库存、补货、采购和供应商。发货和退款不会作为 MCP 工具发布；
因为现有 MCP 请求没有可由订单权威服务验证的一次性审批回执，不能仅凭客户端
`requires_approval` 元数据放行资金或履约写入。此类动作只能通过电商权威 API/界面执行。
直接暴露给模型的仅是 MCP 输入 schema；MCP 服务不能从公网匿名调用。电商服务启动、
readiness 与交易链路不依赖 Agent 是否可用。

若启用独立 Agent，须由 Agent 自身部署显式注入 `AGENT_CONTROL_DATABASE_URL`（可使用
专用控制面库）；电商 Compose 不注入该控制面连接，也不要求 Agent、Worker 或 Workflow
可用。控制面拆库时只需改为专用连接，不可依赖隐式 fallback。

若独立 Agent 产品明确启用该巡检，播种定义会把商城总览、待退款、履约异常、低库存
和补货建议作为顺序执行的只读 MCP 节点，再交由无 MCP 权限的 Agent 汇总。这是可选的
Agent↔电商适配流程；电商部署不会主动播种、调用 Agent 或执行 Workflow。

</details>

<details>
<summary><b>平台管理面 /v1/platform（admin）</b></summary>

```http
# 租户与用户
GET    /v1/platform/overview               总览
GET    /v1/platform/tenants                租户列表
PUT    /v1/platform/tenants/{id}/plan      调整套餐
POST   /v1/platform/tenants/{id}/pause     暂停租户
POST   /v1/platform/tenants/{id}/resume    恢复租户
GET    /v1/platform/users                  用户列表
POST   /v1/platform/users/{id}/disable     禁用用户
PUT    /v1/platform/users/{id}/platform-admin  设平台管理员

# 商品 / 分类 / 规格（平台侧）
GET    /v1/platform/products               商品列表
POST   /v1/platform/products               创建
POST   /v1/platform/products/batch-create  批量创建
PUT    /v1/platform/products/{id}          编辑
DELETE /v1/platform/products/{id}          下架
GET    /v1/platform/categories             分类管理
GET    /v1/platform/products/{id}/variants 规格

# 店铺内容与营销（前台 /journal、订阅、推荐的运营面）
GET    /v1/platform/shop/blog              文章列表（含草稿）
POST   /v1/platform/shop/blog              新建文章
PUT    /v1/platform/shop/blog/{id}         编辑 / 发布
DELETE /v1/platform/shop/blog/{id}         删除
GET    /v1/platform/shop/newsletter        订阅名单
GET    /v1/platform/shop/referrals         推荐有礼登记

# 订单 / 退货 / 退款
GET    /v1/platform/orders                 订单列表
POST   /v1/platform/orders/{id}/ship       发货
GET    /v1/platform/returns                退货列表
POST   /v1/platform/returns/{id}/approve   审批退货
POST   /v1/platform/returns/{id}/refund    退款
GET    /v1/platform/refund-requests        退款申请列表
POST   /v1/platform/refund-requests/{id}/approve  审批退款

# 运费 / 税 / 优惠券
GET    /v1/platform/shipping-zones         运费区（费率、免邮门槛/重量上限、tracked SLA 与 ETA）
GET    /v1/platform/tax-rules              税率规则
GET    /v1/platform/coupons                优惠券
PUT    /v1/platform/coupons/{id}           编辑优惠券
GET    /v1/platform/coupons/{id}/usages    核销记录

# 店铺 / 结算 / 提现
GET    /v1/platform/shops                  店铺列表
POST   /v1/platform/shops/{id}/approve     审核通过
POST   /v1/platform/shops/{id}/reject      驳回
POST   /v1/platform/shops/{id}/suspend     封禁
GET    /v1/platform/shops/{id}/settlement  结算单
GET    /v1/platform/payouts                提现记录
POST   /v1/platform/payouts/{id}/settle     打款
GET    /v1/platform/payment-channels       支付通道列表
POST   /v1/platform/payment-channels       新建通道（密钥加密入库）
PUT    /v1/platform/payment-channels/{p}   更新通道
DELETE /v1/platform/payment-channels/{p}   删除（须先停用）
POST   /v1/platform/payment-channels/{p}/probe  连通性自测

# 风控 / 模型策略 / 网关
GET    /v1/platform/incidents               事件列表
GET    /v1/platform/model-policy            模型策略
PUT    /v1/platform/model-policy            更新策略
GET    /v1/platform/gateway-status          网关状态

# 运营（platform-ops）
GET    /v1/platform/purchase-orders         采购单
POST   /v1/platform/automation/run          触发自动化；返回逐条运行记录及动作汇总
GET    /v1/platform/automation/runs         按平台租户隔离的自动化运行记录
GET    /v1/platform/fx-rates                Catalog 权威当前汇率快照
GET/POST/PUT/DELETE /v1/platform/shop/blog  Catalog owner 内容运营；草稿不落发布时间，首次发布写入且后续编辑保留原发布时间
GET    /v1/platform/shop/newsletter · /shop/referrals  Catalog owner 运营列表，返回租户隔离明细与 total
GET    /v1/platform/inventory               库存
GET    /v1/platform/observability/pipelines 数据管道
GET    /v1/platform/server-health            服务器状态（CPU/内存/磁盘/负载）
GET    /v1/platform/logs                     日志管理（api 进程最近日志）
GET    /v1/platform/token-usage              Token 用量（平台 vs 商家）
GET    /v1/platform/users                    用户列表
PUT    /v1/platform/users/{id}/platform-admin  授权/收回平台账号
POST   /v1/platform/users/{id}/disable       禁用用户
POST   /v1/platform/users/{id}/enable        启用用户
POST   /v1/platform/products/sync-waffo     同步 Waffo 商品
GET    /v1/platform/products/{id}/waffo      Waffo 映射
```

</details>

<details>
<summary><b>平台运维 /v1/admin · 内部 API · 政策 · SEO</b></summary>

```http
# 平台运维（admin 仪表盘）
GET    /v1/admin/runs               运行监控
GET    /v1/admin/runs/{id}/audit    审计时间线
GET    /v1/admin/members            成员管理
GET    /v1/admin/model-routing      路由仪表盘

# 内部 API（服务间调用，verify_internal 鉴权）
GET    /internal/platform/tenant            租户信息
GET    /internal/platform/users/{id}        用户信息
GET    /internal/platform/shops              店铺列表
GET    /internal/platform/shops/by-tenant/{tid}  按租户查店铺
GET    /internal/platform/shops/{slug}       店铺详情
POST   /internal/platform/artifacts          产物写入

# 政策
GET    /v1/policy                 策略查询
PUT    /v1/policy                 更新策略

# SEO / 页面渲染（SSR，无统一前缀）
GET    /sitemap.xml               站点地图
GET    /llms.txt                  LLMs 索引
GET    /product/{slug}            商品详情页（SSR；旧 /product/{id} 301 到 slug）
GET    /shop/{slug}               店铺页（SSR）
GET    /products                  商品列表页（SSR）
GET    /category/{slug}           分类页（SSR）
GET    /guides/{category}         指南页（SSR）
GET    /store/                    商城前台入口（React SPA）
GET    /site/                     官网入口
GET    /healthz                   进程存活探针（不检查外部依赖）
GET    /readyz                    就绪探针（本服务数据库 + Redis）
```

</details>

<details>
<summary><b>商城前台 /v1/shop（shop_catalog + shop_order）</b></summary>

```http
# 商品目录（shop_catalog）
GET    /v1/shop/categories                分类树
GET    /v1/shop/products                  商品列表（q 搜索/分面/零结果兜底/排序/分页）
GET    /v1/shop/products/{id_or_slug}     商品详情（id 或 slug）
GET    /v1/shop/shops                     店铺列表
GET    /v1/shop/shops/{slug}              店铺详情
GET    /v1/shop/collections/{handle}      商品合集（sale/new/trending/all 或运营标签）
GET    /v1/shop/products/{id}/reviews     评价列表
GET    /v1/shop/reviews                   全站晒单流（已发布评价）
POST   /v1/shop/reviews                   提交评价（登录 + 已妥订单行）
GET    /v1/shop/my-reviews                我的评价
GET    /v1/shop/reviewable                可评价订单项
GET    /v1/shop/images/{id}               商品图片

# 店铺内容与营销（shop_catalog）
GET    /v1/shop/blog                      品牌志列表（仅已发布）
GET    /v1/shop/blog/{slug}               文章详情
POST   /v1/shop/newsletter/subscribe      邮件订阅
POST   /v1/shop/newsletter/unsubscribe    邮件退订并同步 suppression（非枚举响应）
POST   /v1/shop/referrals                 推荐有礼（返回稳定邀请码）
GET    /v1/shop/wishlist                  心愿单（登录）
POST   /v1/shop/wishlist                  加入心愿单（登录）
DELETE /v1/shop/wishlist/{product_id}     移出心愿单（登录）
POST   /v1/shop/contact                   联系表单 → 客服工单（shop_support）

# 交易与订单（shop_order）
POST   /v1/shop/track                     买家行为/转化漏斗埋点（公开端点不接受 payment_success）
GET    /v1/shop/quote                     运费/税费试算（返回 tracked SLA、ETA 与满额免邮判定）
GET    /v1/shop/zones                     可配送区域（tracked SLA、ETA 区间、免邮门槛/重量上限）
POST   /v1/shop/orders                    下单（游客亦可；必须携带稳定 Idempotency-Key；单店铺）
GET    /v1/shop/orders                    订单列表
GET    /v1/shop/orders/{id}               会员订单详情（含 shipments/events/tracking）
POST   /v1/shop/orders/{id}/pay           会员支付；前台只使用本次响应 checkout_url
POST   /v1/shop/orders/{id}/cancel        会员取消
POST   /v1/shop/orders/{id}/confirm-receipt  会员确认收货
POST   /v1/shop/orders/{id}/refund-request   会员申请退款
POST   /v1/shop/orders/{id}/refund-request/cancel  会员撤销退款
POST   /v1/shop/orders/claim              认领匿名订单
POST   /v1/shop/coupons/validate          优惠券校验
GET    /v1/shop/addresses                 地址簿
POST   /v1/shop/addresses                 新增地址
PUT    /v1/shop/addresses/{id}            改地址
DELETE /v1/shop/addresses/{id}            删地址
POST   /v1/shop/orders/{id}/returns       会员申请退货
GET    /v1/shop/returns                   退货列表
POST   /v1/shop/returns/{id}/ship         寄回
POST   /v1/shop/returns/{id}/cancel       取消退货
POST   /v1/shop/guest/orders/lookup       游客查单（4C 前台只读，不暴露会员动作）
POST   /v1/shop/guest/orders/cancel       游客取消（后端端点存在；4C guest UI 保持只读）
POST   /v1/shop/ai-chat                   AI 导购对话
GET    /v1/shop/media/{key}               媒体文件
```

</details>

<details>
<summary><b>商家后台 /v1/erp（shop-erp 容器 :8000）</b></summary>

SKU 矩阵本地验证（2026-09-05）：

- `python -m pytest backend/tests/test_erp_api.py -k 'variant_matrix or variant_crud' -q`：15 个定向用例通过，覆盖整批创建、输入校验、跨租户拒绝、重复编码/组合、维度保护，以及实际插入后注入数据库异常时 SKU 和 SPU 维度全部回滚。使用 Python 3.12、分域 SQLite 与测试 RPC 路由；没有验证真实 PostgreSQL 并发压力或生产环境。
- `python -m pytest backend/tests/test_sku_inventory.py --no-cov -o addopts='' -q`：2 个库存回归通过，包括一个 SKU 售罄不阻断其他规格购买。定向运行产生既有弃用提示；第一条命令的默认覆盖率配置未收集到目标数据，因此不报告覆盖率达标。
- `npm run verify:sku-matrix --workspace @map/erp --prefix MAPstore/webfront`：直接执行页面的纯函数，验证规格解析、重复维度/选项、100 行展开前限额和资料完整度提示。`verify:product-trade-fields` 与 `build` 同 workspace 命令用于相邻字段契约、类型检查及生产静态构建。
- `node MAPstore/webfront/scripts/verify-sku-browser.mjs`：先启动本地 ERP Vite（默认 `127.0.0.1:5186`），并提供 Playwright 与 Chromium。可用 `MAP_PLAYWRIGHT_MODULE` 指定已有 Playwright 包、`SKU_UI_CHROME` 指定浏览器，`SKU_UI_BASE` 仅允许本机地址；`SKU_UI_SCREENSHOT` / `SKU_UI_MOBILE_SCREENSHOT` 可保存截图。浏览器测试显式拦截 API 使用夹具，覆盖工作页分区、切区/刷新数据不丢草稿、返回放弃确认、列表筛选保留、浏览器历史/刷新/直接链接编辑、详情 404 与重试，以及可见管理入口、SKU 预览零写入、重复/负库存禁用、失败草稿保留、单请求批量提交、SKU 搜索及 390px 页面溢出检查，不替代后端集成或真实买家链路验证。
- 零售工作页本轮执行 `npm run build --workspace @map/erp -- --outDir /private/tmp/map-retail-erp-build-20260905`（在 `MAPstore/webfront`）通过类型检查与生产模式构建，产物仅写临时目录，未覆盖现有部署产物。Vite 仍提示现有 `__dirname` 配置的未来兼容性，以及主包超过 500 kB；未降低告警阈值或据此宣称生产性能已达标。

```http
# 商品与库存
GET    /v1/erp/categories              商家分类
GET    /v1/erp/products                商品列表
POST   /v1/erp/products                上架/编辑
PUT    /v1/erp/products/{id}           编辑
POST   /v1/erp/products/batch          批量
GET    /v1/erp/products/export         导出
POST   /v1/erp/products/import         导入
POST   /v1/erp/products/{id}/variants 规格
PUT    /v1/erp/products/{id}/variants/{variant_id}  编辑 SKU（价格/库存/规格/商城启用状态）
POST   /v1/erp/products/{id}/variants/matrix  原子新增 SKU 矩阵（option_names + variants，最多 100 行；不覆盖已有 SKU）
DELETE /v1/erp/products/{id}/variants/{variant_id}  删除无未完成订单引用的 SKU
POST   /v1/erp/products/{id}/images    图片
GET    /v1/erp/inventory               库存
POST   /v1/erp/inventory/movement      库存变动
POST   /v1/erp/inventory/transfer      调拨
GET    /v1/erp/inventory/low-stock     低库存预警
GET    /v1/erp/warehouses              仓库

# 供应商与采购
GET    /v1/erp/suppliers               供应商
POST   /v1/erp/purchase/plans/generate 生成采购计划
GET    /v1/erp/purchase/orders         采购单
POST   /v1/erp/purchase/orders/{id}/receive  收货
GET    /v1/erp/purchase/reconciliations 对账
POST   /v1/erp/purchase/orders/{id}/reconcile 执行对账

# 渠道与履约
GET    /v1/erp/channels/connections    渠道连接与可验证状态（已验证/待验证/未配置/不可用）
PUT    /v1/erp/channels/connections/{c} 配置（保存后为待验证，不伪报已连接）
POST   /v1/erp/channels/connections/{c}/sync 真实同步；未配置/未注册时失败关闭
GET    /v1/erp/fulfillment/orders      履约单
GET    /v1/erp/fulfillment/rules       订单物流/分仓规则（按优先级）
POST   /v1/erp/fulfillment/rules       创建规则（条件白名单，承运商/仓库至少一个）
PATCH  /v1/erp/fulfillment/rules/{id}  编辑或启停规则
DELETE /v1/erp/fulfillment/rules/{id}  删除规则（历史批次分配保留）
POST   /v1/erp/fulfillment/rules/preview  以真实订单快照预览首个命中规则
POST   /v1/erp/fulfillment/batches     发货批次
POST   /v1/erp/fulfillment/batches/{id}/ship  发货
GET    /v1/erp/carriers                承运商
GET    /v1/erp/logistics/shipments     商城运单监控（状态/搜索/全租户概览）

# 站点与店铺
GET    /v1/erp/website/sites           站点
POST   /v1/erp/website/pages          页面
GET    /v1/erp/website/seo/{id}        站点 SEO
POST   /v1/erp/website/seo/{id}/generate 生成 SEO

# 订单 / 售后（商家侧）
GET    /v1/erp/shop/orders             商家订单（Order owner 真实分页：page/page_size、total、has_more；page_size ≤ 100；q 的订单号/买家邮箱搜索完整扫描上限 1000 行，超限明确 422）
GET    /v1/erp/shop/orders/export.csv  完整 CSV 仅在 ≤ 500 行时返回；超限明确 422，或以 page/page_size 导出带总数/续页响应头的编号页，绝不静默截断
POST   /v1/erp/shop/orders/{id}/refund 退款
GET    /v1/erp/shop/coupons            商家优惠券
PUT    /v1/erp/shop/coupons/{id}       编辑
GET    /v1/erp/shop/search-synonyms    搜索同义词
POST   /v1/erp/shop/search-synonyms    写入同义词
DELETE /v1/erp/shop/search-synonyms/{id} 删除同义词

# 结算 / CRM / 统计
GET    /v1/erp/settlement              结算
GET    /v1/erp/payouts                 提现
GET    /v1/erp/crm/contacts            CRM 联系人
GET    /v1/erp/crm/contacts/export     按当前筛选安全导出联系人 CSV（最多 10000 行）
POST   /v1/erp/crm/contacts/import     CSV dry-run 预览后按规范化邮箱幂等导入（最多 5000 行）
PATCH  /v1/erp/crm/contacts/bulk       最多 100 人批量负责人、生命周期、标签与自定义属性
POST   /v1/erp/crm/contacts/{id}/archive|restore  软归档/恢复联系人
POST   /v1/erp/crm/contacts/{id}/merge  原子合并重复联系人、会员余额/账本/订阅/B2B/营销关联并保留永久 lineage
GET    /v1/erp/crm/contacts/{id}/timeline  按发生时间分页的互动时间线
POST   /v1/erp/crm/interactions        租户内 external_id 幂等新建互动
POST   /v1/erp/crm/interactions/{id}/void|correction  作废错误互动/追加更正
GET|POST /v1/erp/crm/properties        类型化 CRM 自定义属性
PUT|DELETE /v1/erp/crm/properties/{id} 更新/删除未被引用的属性定义
GET|POST /v1/erp/crm/views             联系人保存视图
PUT|DELETE /v1/erp/crm/views/{id}      更新/删除保存视图
GET    /v1/erp/crm/tasks               全局任务筛选、分页与逾期状态
POST   /v1/erp/crm/tasks               新建 CRM 任务
PATCH  /v1/erp/crm/tasks/{id}          编辑、完成或重开 CRM 任务
PATCH  /v1/erp/crm/tasks/bulk          最多 100 条任务批量完成/重开
GET    /v1/erp/crm/overview            联系人、任务、近期活动与销售预测总览
GET    /v1/erp/crm/accounts            CRM 企业账户稳定分页
GET    /v1/erp/crm/accounts/{id}       企业账户及独立分页的联系人/商机详情
PUT    /v1/erp/crm/accounts/{id}       编辑企业账户
POST   /v1/erp/crm/accounts/{id}/archive|restore  受关联数据保护的账户归档/恢复
GET|POST /v1/erp/crm/pipelines         分页查看/新建租户销售管道
PUT|DELETE /v1/erp/crm/pipelines/{id}  编辑管道或删除未关联的非默认管道
GET|POST /v1/erp/crm/pipelines/{id}/stages  分页查看/新建有序阶段
PUT|DELETE /v1/erp/crm/pipelines/{id}/stages/{stage_id}  编辑或删除未关联阶段
GET    /v1/erp/crm/deals               CRM 商机稳定分页
PUT    /v1/erp/crm/deals/{id}          完整编辑商机与推进阶段
POST   /v1/erp/crm/deals/{id}/archive|restore|reopen  归档、恢复或重开已关闭商机
GET    /v1/erp/crm/pipeline            阶段金额、概率加权额与 forecast 汇总
GET    /v1/erp/crm/deals/{id}/history  含 from/to 管道与阶段的 append-only 商机历史
POST   /v1/erp/crm/sync-orders         从 Order RPC 幂等刷新商城客户/订单时间线投影
GET    /v1/erp/marketing/overview      营销总览与归因收入
GET    /v1/erp/marketing/segments      动态人群及当页 SQL 成员数（稳定分页）
POST   /v1/erp/marketing/segments/preview  保存前预览人群成员
GET    /v1/erp/marketing/segments/{id}/members  SQL 谓词下的稳定分页成员
GET    /v1/erp/marketing/templates     可复用渠道内容模板
POST   /v1/erp/marketing/templates     新建内容模板
PUT    /v1/erp/marketing/templates/{id} 编辑未被运行中/排期 Campaign 锁定的模板
GET    /v1/erp/marketing/templates/{id}/revisions  不可变模板版本历史
POST   /v1/erp/marketing/templates/{id}/revisions/{revision_id}/restore  将历史内容恢复为新版本
GET    /v1/erp/marketing/campaigns     Campaign 列表
POST   /v1/erp/marketing/campaigns/{id}/clone  复制为独立草稿
GET    /v1/erp/marketing/campaigns/{id}/preflight  受众/许可/路由/频控/Holdout 预检
GET    /v1/erp/marketing/campaigns/{id}/metrics  planned/真实发送/退信/投诉/转化/CPA/ROAS
GET    /v1/erp/marketing/campaigns/{id}/variant-metrics  Variant/Holdout/频控/送达质量与转化指标
GET    /v1/erp/marketing/campaigns/{id}/deliveries  Campaign 受众投递审计明细
GET    /v1/erp/marketing/flows         Flow 自动化
GET    /v1/erp/marketing/flows/{id}/enrollments  分页 Flow 运行实例、最近执行与失败/跳过原因
POST   /v1/erp/marketing/enrollments/{id}/retry  重新排队失败/暂停实例
GET    /v1/erp/marketing/trends        DB 按日分组的发送/互动/转化/收入归因趋势
POST   /v1/erp/marketing/tick          consent-aware dry-run runner
POST   /v1/erp/marketing/provider-feedback  管理员录入 hard/soft bounce 或 complaint 回执
POST   /internal/erp/marketing/provider-feedback  内部 token 回传 Provider 送达失败回执
GET    /v1/erp/marketing/contacts/{id}/consent   渠道许可
PUT    /v1/erp/marketing/contacts/{id}/consent   更新订阅/退订/抑制状态
GET    /v1/erp/marketing/contacts/{id}/consent/history   分页 append-only 许可变更历史
GET    /v1/erp/marketing/consents      全局许可/抑制筛选与分页
GET    /v1/erp/marketing/consents/export  按当前筛选安全导出许可 CSV
GET    /v1/erp/marketing/audit         租户内营销操作审计分页
GET    /v1/erp/stats/overview          经营概览
GET    /v1/erp/commerce/overview       电商概览
GET    /v1/erp/reports/daily           商城日经营报表（Order RPC）
GET    /v1/erp/reports/funnel          买家转化漏斗（Order analytics RPC）
GET    /v1/erp/reports/inventory-turnover  库存周转（Catalog + Order RPC）
POST   /v1/erp/analytics/track          电商工作台商家操作埋点
GET    /v1/erp/analytics/overview       运营埋点看板聚合

# 九类外贸单据（商城订单 / ERP 采购单权威快照）
GET    /v1/erp/trade-documents          租户内列表、类型/状态筛选与分页
POST   /v1/erp/trade-documents/preview  只读检查必填资料，不生成或签发
POST   /v1/erp/trade-documents          幂等冻结版本化草稿/待外部签发资料
GET    /v1/erp/trade-documents/{id}     读取本租户冻结快照详情
GET    /v1/erp/trade-documents/{id}/download  下载冻结版本 PDF/受控格式

# 跨平台商品导入（Preview → explicit confirm → Apply）
POST   /v1/erp/data-transfer/import/preview  连接器 rows=[] 或 JSON/CSV 商品行预览（最多 500）
POST   /v1/erp/data-transfer/import/apply    以 batch_id + preview_token + operation_key 应用
GET    /v1/erp/data-transfer/imports/{batch_id} 批次状态、逐行错误与部分失败结果

# 任务（采集 / 刊登 / 搬家）
POST   /v1/erp/collection/tasks        采集任务
POST   /v1/erp/listing/tasks           刊登任务
POST   /v1/erp/migration/tasks         搬家任务
```

</details>

<details>
<summary><b>客服 /v1/support（shop-support 容器 :8000）</b></summary>

```http
POST   /v1/support/tickets             提交工单（登录）
GET    /v1/support/tickets             工单列表
GET    /v1/support/tickets/{id}        工单详情
POST   /v1/support/tickets/{id}/messages  追加消息
POST   /v1/support/tickets/{id}/status    改状态
POST   /v1/support/tickets/{id}/close     关闭
POST   /v1/support/tickets/{id}/assign    分配
GET    /v1/support/templates           回复模板
POST   /v1/support/guest/tickets       游客工单
POST   /v1/support/guest/tickets/lookup 游客查单
POST   /v1/support/guest/tickets/reply   游客回复
POST   /v1/support/guest/tickets/reopen  重开工单
```

</details>


---

## 🐳 部署

### Docker Compose（单机/开发）

```bash
# Platform / Agent authority 初始化才使用这一 profile；它不是商城发布命令。
docker compose --profile platform-tools run --rm platform-db-migrate
# 已存在的商城 Order/ERP 库先运行专属安全发布器（缺少 owner admin URL 会失败关闭）。
docker compose --profile commerce-release run --rm commerce-schema-release
# 再启动电商核心应用容器；独立 Agent/分析拓扑按需另行启用。
docker compose up -d api shop-catalog shop-order shop-erp shop-support
```

**电商核心 Compose 应用容器**：`api` · `shop-catalog` · `shop-order` · `shop-erp` · `shop-support`。`worker×3`、`scheduler`、`sandbox-reaper`、`burn-monitor`、`billing-reporter`、`event-relay×2`、`audit-writer×2`、`risk-consumer`、Flink/Doris 与 NewAPI 等属于独立的 Agent 或分析拓扑，按需单独启用，不是电商核心发布依赖。

`api` 将已审核的 `MAPstore/static/erp` 以只读卷挂载为 ERP 前端资源；因此更新 ERP
静态包后可仅用 `docker compose up -d --no-deps --no-build api` 重建网关容器，不必构建、
重启或依赖独立 Agent 服务。Storefront 静态包仍随 `shop-catalog` 镜像发布。

Compose 的 `worker` healthcheck 通过 Redis Streams 实际检查 PID 1、`agent:run:queue`
消费者组 `workers` 及活跃 consumer（非 `ps`、固定成功或关键词占位）；本地 compose
健康不等于生产 worker、队列积压或外部告警已验证。

现网交易面按 [T-BIZ4](docs/phase2/decisions/topology.md) 使用 **VPS Docker Compose 分服务部署**；数据面（Doris 等）按 [ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md) 跑本机 compose，与交易面分离。

### VPS Compose 生产密钥注入（商城支付与物流）

生产密钥文件必须放在仓库外（例如 `/etc/map/shop-production.env`），权限设为
`0600`，由密钥管理系统写入；不要在仓库内创建 `.env.production`、把密钥写入
命令行，或把生产值复制到 `.env.production.example`。启动前用同一个外置文件渲染
Compose 并确认支付与物流变量已注入（不要打印值）：

```bash
SHOP_ENV=/etc/map/shop-production.env
test -r "$SHOP_ENV" && test "$(stat -f '%Lp' "$SHOP_ENV" 2>/dev/null || stat -c '%a' "$SHOP_ENV")" = 600
docker compose --env-file "$SHOP_ENV" config --quiet
# 备份完成后，按 owner-only 路径增量发布和验证 Order + ERP schema；不要将 URL 写进命令行。
docker compose --env-file "$SHOP_ENV" --profile commerce-release run --rm commerce-schema-release
# 可将一次变更收窄为一个 owner；另一个库不会被连接或修改。
docker compose --env-file "$SHOP_ENV" --profile commerce-release run --rm commerce-schema-release \
  python scripts/commerce_schema_release.py apply-and-verify --target order
# 仅在 schema gate 成功后重建电商应用；不会启动独立 Agent/分析拓扑。
docker compose --env-file "$SHOP_ENV" up -d shop-catalog shop-order shop-support shop-erp
```

`commerce-schema-release` 镜像保留独立的 `MAPstore.backend` 包路径，并让完整的 `/srv/backend` 电商包优先于精简的仓库根路径，只加载电商模型注册；它不加载 `.env`，也不接受运行时 `DATABASE_URL`：外置密钥文件中只能为这个
一次性 profile 提供 `ORDER_DATABASE_ADMIN_URL` 和 `ERP_DATABASE_ADMIN_URL`。该任务用独立事务处理每个
owner，因此双库发布前必须已有可恢复备份；任一 owner 验证失败会保留该 owner 事务回滚，随后不得把成功
的另一个 owner 误报为全量发布成功。对于 ERP 中现存的 legacy `erp_agent_*` 表，任务只输出其 unmanaged
数量，不会创建、删除、读取行、改 schema、授予 runtime 权限或改写 RLS。

当已有电商表缺少模型要求的唯一不变量时，发布器接受同列、非 partial 的既有唯一索引（历史 `0153` 的
checkout key 即属此形态）；否则只会在表不超过 10,000 行且精确重复预检为零时创建命名唯一约束。它从不
清洗、合并或推测已有订单/埋点数据；超限或有重复一律回滚并要求经审查的在线索引迁移。

`docker-compose.yml` 只向 `shop-order` 显式传入
`STRIPE_SHOP_KEY` 与 `STRIPE_SHOP_WEBHOOK_SECRET`；两者分别是 Stripe 私钥和
商城 webhook 签名密钥，不得出现在任何 `VITE_*`/`PUBLIC_*` 前端变量、镜像构建参数、
静态产物或 Git 文件中。发布前运行 `backend/tests/test_shop_deployment_boundaries.py`
并按 [`商城生产发布门禁`](docs/phase2/runbooks/shop-production-release.md) 留存
配置校验、迁移和 sandbox 支付证据；若任一支付变量为空，应保持商城真实收款关闭。
`SHOP_BASE_URL` 仅是 release gate 的公网探测地址，不会自动注入 Order；Compose 必须
显式传入 `SHOP_PUBLIC_URL`（商城订单回跳）和 `BILLING_PUBLIC_URL`（无独立商城门面时的
兼容回跳）。

公网 `/readyz` 必须由反向代理转发到平台 `api:8000/readyz`；若公网仍返回 404，说明
反代规则或运行镜像不是当前发布版本，属于上线阻断项。依赖数据库或 Redis 不可用时
`/readyz` 返回 503 是预期的 fail-closed 就绪信号，不能当作可发布；应先恢复依赖并在
同一公网地址重试，`/healthz` 只用于进程存活，不可替代就绪检查。

`TRACK17_API_KEY` 只显式注入 `shop-order` 与 `shop-erp`：前者负责买家订单运单注册、
轨迹轮询和状态回写，后者负责采购物流追踪。两类轮询均由各自业务所有者服务常驻执行，
独立商城部署不依赖平台/Agent scheduler。该值同样只能存在于权限为 `0600` 的外置生产
密钥文件中；未配置时两个服务保持手工运单模式，不伪造在线物流轨迹。

ERP 履约规则支持一个主承运商和至多 10 个有序备用承运商。建批次时按目的国、承运商
启用状态和 `carrier.config` 中的非敏感 `countries`/`service_code`/`auto_book` 路由；主通道
不覆盖目的国、停用、配置无效，或 API 自动下单通道缺少服务产品或凭据时，会选择下一个
合格通道，并把尝试列表及是否降级写入审计。`GET /v1/erp/carriers/availability?country=US`
仅返回无密钥的可用性状态。4PX 虽保留 `FOURPX_APP_KEY`/`FOURPX_APP_SECRET` 配置位，但当前没有真实 booking client，必须返回 `booking_client_unavailable`，不能被路由判定为自动下单可用。云途使用
`YUNEXPRESS_APP_ID`/`YUNEXPRESS_APP_SECRET`/`YUNEXPRESS_SOURCE_KEY`：生产配置样例与运行时均只使用这三个规范凭据名和 `YUNEXPRESS_API_BASE`；`shop-erp` 负责产品探针、建单、面单与取消，`shop-order` 负责轨迹轮询及 `Shipment/TrackingEvent` 持久化。电商服务的 Compose 定义不会把它们显式注入 Catalog、Support 或浏览器，凭据也绝不写入承运商 JSON、前端或 Git。云途沙盒 OAuth、HMAC-SHA256/Base64 签名、四变量和只读验收边界
见 [`docs/phase4/yunexpress-sandbox.md`](docs/phase4/yunexpress-sandbox.md)。当前流程在没有
云途目的国服务产品目录可用时，readiness 明确返回 `catalog_unavailable`（或
`catalog_empty`/`catalog_endpoint_unavailable`）并保持自动下单关闭；国家字典成功不再单独宣称物流可用。
承运商签发的真实运单号时仍拒绝手动发货；已通过产品、目的国和凭据门禁的云途 `auto_book`
批次可以不填 `tracking_no`，但服务端拿到云途真实下单回执后只会进入 `booked`，绝不伪造面单、
轨迹或已发货状态。完成双方账号、服务产品、发件人资料和商品报关资料后，再对各通道做 sandbox
下单联调并启用自动打单。

云途的“建单”和“交运”是两个不可混淆的状态。`yunexpress-book` 先以订单地址、商品重量、HS
Code、原产国和**实时目的国服务产品**做失败关闭预检，再请求真实面单；成功后仅把 ERP 批次/行
置为 `booked`，不会扣库存、不会创建买家 Shipment，也不会自动交运。多订单批次逐单持久化：首单已成功、后续项失败时批次为 `booking_partial`，行分别为 `booked` / `booking_failed`；全部失败为 `booking_failed`。这些状态只描述面单获取，绝不与真实交运后的 `partial` 混用。每个已签发面单都会在 ERP
写入不可变 `ErpYunExpressBookingReceipt`：仅包含服务代码、订单号、目的国、真实运单号、接收时间
和规范化请求的 SHA-256，绝不保存原始地址/联系人/请求载荷。取消窗口只在显式交运前存在。

交运必须由操作员调用 `/ship`；已建单的云途行只能使用 receipt 中相同的真实运单号，客户端传入
不同号码、缺 receipt、同订单混有已建单与未建单行，或批次仍为 `booking_partial` / `booking_failed` 都会返回 `409`。操作员必须先恢复失败项或取消批次；恢复/重试按稳定商城订单号先读云途远端状态，再决定是否创建，90 秒 provider 写入租约防止并发重复建单。取消先胜时保留已写入的 tracking/receipt 供审计，绝不以晚到成功覆盖 `cancel_pending`。Saga 在扣库存前复核 receipt，
并把 Order owner 返回的 `Shipment.id` 保存在 `ErpFulfillmentSaga.order_shipment_id`，形成
`云途回执 → ERP Saga → Order Shipment` 的可核查链。进程在云途回执与本地提交之间中断时，重试先按
稳定商城订单号查询云途，再决定是否创建，避免重复运单与重复扣费。
云途签名严格区分请求体：GET 无 body 时 canonical string 不包含 `body=`；有 JSON body 的
请求才将其作为首字段参与 HMAC-SHA256，避免沙盒鉴权失败。

云途请求由 Order 权威地址、币种和逐分金额，加 Catalog 权威重量、HS Code 与原产国组成；缺地址、币种、正重量或报关事实时失败关闭。产品接口兼容真实 `{success,t,detail:[...]}` envelope。取消先进入 `cancel_pending`；远端未确认时保持 `cancel_failed`，非自动取消承运商进入 `cancel_review`，不会删除远端状态未知的意图。Order poller 增量持久化 `Shipment/TrackingEvent`，不把 ERP 页面临时响应冒充买家轨迹。

ERP 物流承运商页面会展示云途连接可用性、服务产品数量/绑定状态和同步时间（均为脱敏元数据）；
打单发货页面按批次展示云途下单状态、面单链接和轨迹摘要（后端尚未回写时不显示占位成功）。
产品为 0、未绑定或 `booking_ready=false` 时，自动下单按钮保持关闭并展示服务端原因。

**国家开放口径已改为承运商能力证据。** 商城语言目录和 ShippingZone 只表示可浏览语言与
商家配置意图，云途国家字典也只证明 ISO 基础数据存在；三者都不能单独用于宣称“支持该国配送”。
发布门禁要求同一笔真实验收订单同时命中商城配送分区、云途实时返回且已绑定的服务产品、该产品
明确返回的目的国能力，并取得真实运单号、PDF 面单与至少一条轨迹。上游探针不可用、产品为 0、
服务代码未绑定或产品响应没有目的国能力时一律失败关闭，不回退到前端固定国家列表。

支付到物流的 v2 发布证据使用 `backend/scripts/verify_commerce_delivery_e2e.py` 校验。校验器会只读回查
Stripe Checkout Session、支付事件、Refund、退款事件，以及云途订单、面单、轨迹、产品和国家能力；金额、
币种、`livemode`、订单号、PaymentIntent、运单号和目的国必须交叉一致，并显式记录 `mock_used=false`。
Order 同时保留验签 webhook delivery receipt 和 `PaymentRefundReceipt`：后者只在 provider 返回
`succeeded` 且退款金额、币种、支付引用与订单一致时写入，并用 provider refund ID、provider
idempotency key 与累计退款位置三重唯一约束防重。缺少 Stripe/云途凭据、启用 `VITE_USE_MOCK=1`、
使用占位 provider ID、退款金额不一致或任一环节缺失均不能通过 `shop_release_gate.sh`。当前脚本本身
不会创建订单、支付、退款或云途面单；真实 E2E runner 仍须在同一运行中保存并审计上述 Order/ERP receipt，
不能把手工 JSON 或页面显示当作完成证据。

ERP「物流承运商」支持从 17TRACK 官方运输商代码目录导入：
`GET /v1/erp/carriers/17track/catalog` 按名称、数字代码或国家搜索公开目录，
`POST /v1/erp/carriers/17track/sync` 一次幂等写入至多 50 家租户级承运商。导入记录使用
稳定业务码 `17track:<provider_code>`，发货注册与轨迹查询都会把对应数字代码传给
17TRACK，避免仅靠运单号猜测。目录响应在服务进程内缓存一小时；上游不可用时接口返回
`503`，不会用陈旧的伪造目录兜底。17TRACK 没有公开读取账号后台「常用运输商」设置的
API，因此前端明确要求管理员从官方目录勾选同一批运输商，不依赖未文档化的后台私有
接口；重复同步只更新已导入主数据，不删除未勾选记录，移除仍走显式删除操作。

电商工作台发货时必须提交承运商签发的真实 `tracking_no`，缺失时返回 `422`，不得用
批次号或订单号拼接伪运单。ERP 承运商主数据的 UUID 会在租户边界内解析成稳定 `code`
再传给 Order；历史待处理履约任务在派发时也会重新解析。运单概览由 Order 所有者接口
聚合，手工或未知承运商可以显示真实人工轨迹，但不会被误报为“未注册 17TRACK”。

### 现网电商 X 应用拓扑（独立部署，不含 Agent）

现网商城部署在 VPS `45.207.195.102`，从零初始化独立数据面：

- `shop-catalog` → 独立 catalog PostgreSQL
- `shop-order` → 独立 order PostgreSQL
- `shop-support` → 独立 support PostgreSQL
- `shop-erp` → 独立 ERP PostgreSQL
- 平台 API 使用 VPS Compose 内独立 platform PostgreSQL；服务间通过 HTTP 网关通信，不跨库 ORM
- 商城发布边界不依赖、构建或重启 Agent；`shop-erp` 的 Compose 环境和依赖图均不包含 Agent。任何同机 Agent/worker/scheduler 都属于独立发布单元，不进入电商 readiness、发布门禁、可用性结论或故障域。ERP 调用 Order owner 时省略未设置的可选查询参数，避免把空值误编码成无效布尔条件
- Dockerized Nginx 负责 HTTPS 与入口路由；`shop.metaflowing.com/store/*` 直接服务当前不可变 Shopfront 静态发布目录，其余 Shopfront API 路径仍反代到 API `:8000`。Nginx 使用 Let’s Encrypt 证书，证书续期需在到期前运行同一 Certbot webroot 流程；Caddy 已移除。

> 远程部署允许重建商城数据；生产密钥和数据库密码只保存在部署环境，不写入 README 或 Git。

#### Platform 数据库本地化切换记录（2026-08-27）

Platform API 已从达到计算配额上限的 Neon 实例切换到 VPS Compose 的本地 PostgreSQL 16，
运行时使用独立的 `NOSUPERUSER NOBYPASSRLS` 账号，不复用迁移管理员。迁移使用服务器上
最新可恢复的 Platform 备份（2026-08-25 05:49 UTC），先恢复到隔离数据库，再将 Alembic
从 `0130` 升级到 `0155`；切换前后快照、环境回滚副本及 SHA-256 清单保存在服务器
`/opt/map/backups/platform-local-migration-20260827/`，目录权限为 `0700`、文件权限为
`0600`。恢复过程中产生的明文 SQL 已在生成并校验迁移后 custom-format dump 后删除。

切换后的生产核验：Platform API、本地 PostgreSQL、Catalog、Order、ERP、Support 容器均为
`healthy`；恢复库包含 9 个用户、9 个租户和 9 条租户成员关系；公网 ERP 登录页返回 `200`，
已存在账号的错误密码请求返回 `401 invalid credentials`，不再因外部数据库配额返回 `500`。
因 Neon 已拒绝新的数据库连接，无法取得 2026-08-25 05:49 UTC 之后的增量；这段时间若发生
Platform 用户、租户或权限写入，须以业务记录核对后再做定向补录。Catalog、Order、ERP、
Support 使用各自独立的现行数据库，不受该 Platform 备份时间点影响。

VPS SSH 入口使用 [`backend/scripts/install_ssh_guard.sh`](backend/scripts/install_ssh_guard.sh)
安装持久化 `MAP_SSH_GUARD` iptables 链，按源 IP 限制新的 SSH TCP 连接并由
`map-ssh-guard.service` 在重启后恢复。安装后必须用第二条独立 SSH 会话验证仍可登录；
回滚执行 `sudo bash backend/scripts/install_ssh_guard.sh remove`。该保护不替代后续的
密钥登录、关闭 root 密码认证和上游防火墙白名单。

每次发布先运行 [`backend/scripts/shop_backup.sh`](backend/scripts/shop_backup.sh) 生成运行时
快照、四个商城逻辑库 dump 与 SHA-256 清单，再用
[`backend/scripts/shop_restore_drill.sh`](backend/scripts/shop_restore_drill.sh) 在一次性数据库
中恢复校验，禁止向生产库回灌演练数据。服务器本地备份只提供快速回滚；真实上线还必须
把加密副本复制到独立故障域并验证保留策略，未配置异机目的地时应在发布结论中明确列为
灾备风险，不能宣称完整 DR 已通过。

### FlClash / Clash 通用规则

本地开启系统代理时，建议使用“国内直连、海外代理、局域网直连、兜底代理”的规则顺序：

```text
局域网 / RFC1918       → DIRECT
国内域名规则集         → DIRECT
海外域名 / 未匹配域名  → PROXY
metaflowing.com        → PROXY
```

如果出现大量 HTTPS 网站 `ERR_CONNECTION_CLOSED`，优先检查 Clash 的系统代理端口（默认 `127.0.0.1:7890`）、代理节点可用性和 DNS fake-ip 配置；不要把所有未匹配域名设为 `DIRECT`。

### Kubernetes（沙箱清单，非现网生产拓扑）

```bash
kubectl apply -f backend/deploy/gvisor-runtimeclass.yaml
kubectl apply -f backend/deploy/k8s.yaml
```

仓库仍保留 `backend/deploy/k8s.yaml`（API / Worker / Scheduler 与 Sandbox RBAC）及 gVisor RuntimeClass，供沙箱后端 `k8s` 与将来重估使用。**二期已定案不做 K8s 迁移**（T-BIZ4）；本机 K8s 已停用删除。

---

## 🧪 测试

```bash
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
cd backend
pytest tests/ -q --no-cov              # fakeredis + aiosqlite，无需外部依赖
pytest tests/ -q --cov=app --cov-fail-under=40   # 与 CI 一致
docker compose --profile test run --rm tests
pytest --cov=app --cov-report=html     # 覆盖率报告
```

商城资金回归 `backend/tests/test_shop_b0_money_leaks.py` 会在文件级 fixture
中清空微服务 URL，并通过 Catalog 所有者事务 helper 提供隔离的本地库存边界；
因此即使工作区 `.env` 含生产服务地址，定向测试也不会触发真实 RPC 或改变生产
服务的 fail-closed 行为。

### CI/CD 流水线

`main` 与 `codex/**` 分支 push / PR 触发 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)：

| Job | 说明 |
|---|---|
| **pytest** | 单元测试 + 覆盖率 ≥40% |
| **PostgreSQL RLS** | 迁移 + `scripts/check_rls.py` 租户隔离校验 |
| **compose smoke** | `docker compose` 启动；`/healthz` 验证存活、`/readyz` 验证数据库与 Redis 就绪 |
| **Container image** | Docker 镜像构建 |
| **Publish GHCR** | 仅 `main` push：发布至 `ghcr.io/<repo>` |

**核心测试矩阵**：

| 测试文件 | 覆盖 |
|---|---|
| `test_guardrails.py` | 危险命令 / SSRF / 密钥泄露拦截 |
| `test_risk_expression.py` | AST 白名单 + 注入拒绝 |
| `test_risk_engine.py` | cooldown / 动作执行 / dry-run 无副作用 |
| `test_routes_risk.py` | 风控 API CRUD / dry-run |
| `test_budget.py` | 三级预算 Lua 原子性 + 回滚 |
| `test_statemachine.py` | CAS 状态变更 / 非法转移拒绝 |
| `test_sandbox_local.py` | 路径穿越 / 超时杀进程组 / env 清洗 |
| `test_avro_serde.py` | wire format 往返 + v1→v2 兼容 |
| `test_model_router.py` | ε-greedy 探索 + 熔断 failover |
| `test_auth_security.py` | 锁定 / refresh rotation / token 类型校验 |
| `test_api_auth.py` | 注册登录流程 |
| `test_memory_service.py` · `test_memory_api_tools.py` · `test_runner_memory.py` | 记忆写入/检索/Runner 注入 |
| `test_skill_catalog.py` | 目录 + HTTPS 导入安全校验 |
| `test_queue_reliability.py` · `test_runner_reliability.py` | 队列接管 / Worker 可靠性 |
| `test_billing_reliability.py` · `test_security_regressions.py` | 计费上报 / 安全回归 |
| `test_payment_provider.py` · `test_payment_webhook_normalize.py` | Stripe Checkout 版本/幂等、动态支付方式约束、验签与事件规范化 |
| `test_refund_money_safety.py` · `test_payment_refund_receipts_migration.py` | 退款累计资金上限、Stripe 退款重试幂等位置与 ORDER 退款凭证；pending/requires_action/failed/canceled 不推进本地资金，provider 金额/币种/PaymentIntent 或凭证唯一身份不一致 fail-closed |
| `test_stripe_webhook_receipts.py` · `test_stripe_webhook_reliability.py` | Stripe 签名 delivery receipt、退款凭证关联/精确重放和失败释放 event claim，确保 Stripe 重试可恢复 |
| `test_shop_tenant_resolution_reliability.py` | 商城冷缓存 single-flight 与安全读瞬态重试，写请求不自动重试 |
| `test_shop_erp_customer_projection.py` · `test_shop_erp_report_routes.py` | 订单到 CRM 幂等投影、guest/profile 故障隔离与 split ERP 经营报表 RPC |
| `test_apac_market.py` · `test_channel_connectors.py` | APAC 支付/税规及自有商城/外部渠道连接器通过 Catalog/Order owner ASGI RPC 联调；owner 缺失 fail closed，不允许测试依赖掩盖生产跨库边界 |
| `test_payout_money_safety.py` · `test_openapi_webhooks.py` · `test_order_operations.py` | 提现币种/验签、Webhook SSRF/签名/重试和订单操作金额/库存原子性 |
| `test_notification_delivery.py` · `test_data_transfer.py` · `test_b2b_order_handoff.py` | 真实通知 provider 失败分类、对象存储搬运，以及 B2B 报价到未支付订单的持久交接 |
| `test_agent_connector_runtime_authority.py` · `test_connector_test_authority.py` | AGENT_CONTROL binding/policy 每次重读、注入式 secret/transport 与持久审计回执 |
| `test_dataset_metadata_http.py` · `test_outcome_settler.py` | Dataset metadata HTTP 授权/审计失败关闭，以及 Platform relay→ERP outbox 的幂等重试 |
| `test_shop_b0_money_leaks.py` | 支付/取消 CAS 双向竞态、支付确认与商家分账 SAVEPOINT 隔离，结算表故障不污染订单事务 |
| `test_commerce_delivery_release_evidence.py` | Stripe/YunExpress provider readback、跨引用一致性、pending refund 与 mock 证据拒绝 |
| `test_yunexpress_client.py` · `test_yunexpress_probe.py` · `test_yunexpress_booking_receipts_migration.py` · `test_logistics_deployment_contract.py` · `test_carrier_routing.py` · `test_fulfillment_saga.py` | 云途真实 envelope/签名/环境变量、目的国预检、只读探针、不可变建单回执、逐单 batch `booking_partial`/`booking_failed` 可见性、稳定订单号恢复、取消竞态和可恢复 Saga/Order Shipment 链 |
| `test_commerce_schema_release.py` · `test_receipt_storage_guards.py` | Order/ERP owner-only schema release、legacy `erp_agent_*` 不受管、退款/云途凭证 CHECK、不可变 trigger 与最小 runtime grant |
| `test_shop_mail.py` | 游客邮箱快照、登录用户 Platform RPC、SMTP 配置 fail-closed 与 readiness 发布阻断 |
| `test_db_security.py` | RLS 策略存在性 |
| `test_flink_metrics_sink.py` | Flink 7 指标 JSON 形状与 `risk_consumer` 口径交叉校验（不依赖 pyflink） |
| `test_event_schema_v3.py` | RunEvent v3 / DomainEvent 序列化 |
| `test_eval_registry.py` · `test_eval_api.py` | EvalRegistry 持久化与 API |
| `test_annotation_api.py` | 标注任务 CAS / 领取冲突 |

设计文档见 [`docs/phase1/specs/`](docs/phase1/specs/)（记忆架构、Skill 目录、控制台 UI）。

---

## 🔒 生产安全清单

`ENV=production` 时 `config.py` 启动强校验，不达标**直接拒绝启动**：

| 配置 | 开发默认 | ⚠️ 生产要求 |
|---|---|---|
| `JWT_SECRET` | dev | ≥32 字节随机 + kid 轮换 |
| `CORS_ORIGINS` | localhost | 显式白名单 |
| `TRUSTED_HOSTS` | `*` | 显式域名 |
| `KAFKA_SECURITY_PROTOCOL` | PLAINTEXT | SASL_SSL + mTLS |
| `SANDBOX_BACKEND` | local | 现网 T-BIZ4 为 compose + `local`/`docker`；`k8s + gVisor` 仅在启用 K8s 沙箱时 |
| `INTERNAL_TOKEN` | 弱默认值 | ≥32 字节随机 |

`CORS_ORIGINS` 推荐以 JSON 数组写入外置环境文件。Compose 若在服务环境中把
该数组转换为无引号的方括号白名单，运行时会只恢复这一受限列表形式；空项、通配符
和其他不合法生产配置仍会拒绝启动。

生产 `TRUSTED_HOSTS` 只列公网域名时，Platform API 会额外允许 Compose 内部 DNS
主机 `api`，供 Catalog、Order、Support、ERP 通过带内部令牌的 RPC 调用；它不替代公网
域名白名单。

迁移同时支持本地 SQLite 验证与 VPS PostgreSQL：涉及对象键约束时按数据库方言使用
相应的子串函数，发布前仍须在目标 PostgreSQL 上运行完整迁移。

`platform-db-migrate` 继承与 `api` 相同的 `.env` 数据库连接，且只用于 Platform / Agent authority；禁止把它
或 `alembic upgrade head` 指向 Order/ERP，否则会出现“迁移成功、线上 schema 未更新”并越界修改电商库的
假阳性。`commerce-schema-release` 则没有 `env_file`，只能拿到两个显式 owner admin URL，并在启动前拒绝任何
Platform、Agent、Catalog、Support 或 runtime connection URL。
| `SECURE_COOKIES` | false | true |
| `KAFKA_RF` | 1 | ≥3（min.insync.replicas=2） |
| `RISK_WEBHOOK_SECRET` | dev | ≥32 字节随机 |

---

## 🧭 关键工程决策

| 决策 | 理由 |
|---|---|
| 事件只写 Kafka，relay/audit 分流 | Runner 主循环低延迟，审计与实时解耦 |
| 外层 Avro 强 schema + 内层 JSON payload | 开放式 Agent 事件与强类型的折中 |
| 风控评估在平台侧而非 Flink | 规则热更新无需重启流作业 |
| 交易面 VPS Compose 分服务、不迁移整站 K8s（T-BIZ4） | 二期瓶颈是功能覆盖而非编排；K8s 清单保留作沙箱/重估 |
| 交易面与数据面分离（ADR-01） | 云侧 VPS 扛不住 Doris；分析栈本机 compose，故障不伤交易 |
| `risk-metrics` 走 JSON 而非 Avro | 生产者本就是 `SimpleStringSchema`；Doris 直连现 topic，无需桥接 |
| 分析查询强制拼 tenant/env 谓词 | 杜绝调用方旁路过滤；查询层（`app.analytics`）与灌数层（`backend/analytics`）分家 |
| 席位用 Stripe 双订阅 | 绕开混合计费周期限制，proration 交给 Stripe |
| RLS + 应用层双重租户过滤 | 业务代码漏写 tenant_id 时数据库兜底 |
| Resume 走 `paused→queued` 重新入队 | 复用 Worker 锁/并发/接管，无第二条执行路径 |
| 先落检查点再改状态 | 状态=paused 即承诺检查点可用 |
| `PAUSED` 是 Worker 正常出口 | 不进 DLQ、不污染失败率统计 |
| Alembic 管理 schema | 可版本化升级，替代裸 `create_all` |
| 记忆关键词检索优先、embedding 可选 | 无向量依赖也能跑通；有 OpenAI 配置时自动增强 |
| Skill 导入仅 HTTPS + SSRF 防护 | 远程 Markdown 只作 instructions 存储，导入器不执行 |
| 一切带灰度开关 | 出问题可独立回退 |

---

## 🗺 一期说明与二期三期四期规划

> 权威长文：一期 [`docs/phase1/summary.md`](docs/phase1/summary.md) · 二期 [`docs/phase2/plan.md`](docs/phase2/plan.md) · 二期结项 [`docs/phase2/decisions/phase2-closure.md`](docs/phase2/decisions/phase2-closure.md) · 三期 [`docs/phase3/plan.md`](docs/phase3/plan.md) · 四期 [`docs/phase4/plan.md`](docs/phase4/plan.md) · 北极星 [`docs/microservices/2030_agent_native_architecture.md`](docs/microservices/2030_agent_native_architecture.md)

> **历史记录说明**：本节保留一期/二期曾经的 Agent + 电商联合交付、联调和规划背景；这些历史叙述不代表当前运行时依赖。当前电商 X 应用仍可独立部署，Agent / Workflow 不进入电商路由、readiness、发布门禁或交易链路；以本文前面的当前快照、架构和部署章节为准。

### 一期说明（已交付 · 约 2026-06 → 2026-08）

**目标**：建成可隔离 / 可审批 / 可计量 / 可观测的多租户 AI Agent 底座，并落地跨境多商家电商，形成三端协同。

**交付标准**：主路径可「注册开店 → 上架售卖 → 收款履约 → 售后客服」；平台侧可「治理运行 Agent、控预算、审高风险动作」。

| 域 | 一期落地 |
|---|---|
| **AI Agent 底座** | 8 步执行链路 · CAS 状态机 · pause/resume · 四级记忆 · Skill 目录 · 三后端沙箱 · HITL 审批 · 三级预算熔断 · 风控 DSL · Kafka/Redis 事件 · Flink 指标 |
| **买家商城** | 商品/库存 · 购物车 · Stripe/Waffo 支付 · 防资损（取消预检/webhook 复活）· 物流轨迹 · 优惠券 · 售后 · 工单 · SEO/SSR/`llms.txt` · React `/store/`（`/shopfront` 已 301） |
| **商家 ERP** | 租户唯一经营台：商品/库存/采购/履约/营销/客服 · 原子库存 · 经营异常与审批 · 1688/API/Webhook 扩展 |
| **平台 Console** | `/admin` 治理风控计费 · 多租户注册登录/OAuth/`switch-tenant` · 官网 + Tauri 桌面壳 |
| **工程化** | 微服务拆分（catalog/order/erp/support + agent）· Alembic + RLS · VPS Compose 分服务 · CI（pytest/RLS/冒烟/GHCR） |

**一期明确未做 / 仅部分落地**（留给二期）：复杂促销引擎、完整多币种定价、部分退款语义、站内搜索、开放 API、以及 Agent 四引擎 / RSI 等（详见 summary §7）。

<details>
<summary><b>一期已勾选里程碑（工程项）</b></summary>

- [x] GitHub Actions CI（pytest + RLS 校验 + compose 冒烟 + GHCR 发布）
- [x] Agent 长期记忆（摘要 + memory_items + 工具 + API）
- [x] Skill 精选目录与安全 URL 导入
- [x] pause/resume 端到端集成测试
- [x] 工具幂等缓存（resume 不重放已执行 tool call）
- [x] 平台级风控规则（`is_platform_admin`）
- [x] Paused Run 超 7 天自动 cancel + 通知
- [x] 长会话检查点 `messages` 溢出转存 S3 引用
- [x] Flink Application 模式 + S3 checkpoint
- [x] 多租户在线切换（token 交换端点）
- [x] 电商微服务拆分 + ERP 经营闭环 + 商城防资损链路

</details>

### 二期（已结项 · 2026-08-17）

**一句话**：一期建了底座（隔离/队列/沙箱/计费/审批）；二期建成 **Agent 四引擎**，并用跨境电商把引擎跑穿——v5 曾重排为先补电商动作空间，引擎与舰队在批次 F 收口。

结项决策见 [`docs/phase2/decisions/phase2-closure.md`](docs/phase2/decisions/phase2-closure.md)：不等电商 prod 经营指标满足才结项，那类指标改为三期持续监控。

```
┌──────────── X 应用层 ────────────┐
│ 跨境电商（第一个）· 内容/SEO（第二，证伪）│
└────────────────┬─────────────────┘
                 │ Domain Pack 六件套
┌────────────────▼─────────────────┐
│ Loop · Graph · Harness · RSI 四引擎 │  ← 二期主交付（批次 F）
└────────────────┬─────────────────┘
                 ▼
┌──────── 平台底座（一期已建）────────┐
│ 多租户 RLS · 队列 · 沙箱 · 计费 · HITL │
└──────────────────────────────────┘
```

| 引擎 | 二期要点 |
|---|---|
| **Loop** | 可插拔循环范式（ReAct / Plan-Execute / Reflexion / Debate）· Critic · 上下文组装策略化 |
| **Graph** | 图 ↔ Agent 双向嵌套 · Saga 补偿 · HITL 一等节点 · 动态子图 |
| **Harness** | 统一工具注册表 · Eval Harness · Environment SDK · 结构化证据链 |
| **RSI** | 自改进雏形（L-A~L-E 窄通路）· **门禁完整不打折**（Eval Gate / 限速 / L-X 禁改） |

**Domain Pack 六件套**（换业务不换引擎）：Tools · Signals · Playbooks · Objectives · Environment · Evals。第二应用定为**内容/SEO 代运营**，契约定稿阶段即做双域纸面校验（见 `docs/phase2/engine/domain-pack-contracts.md`）。

| 批次 | 周期 | 内容 |
|---|---|---|
| **A · 极简地基** | ~3 周 | 不可追溯四项（漏斗/`decision_outcomes`/驳回样本/轨迹格式）· `PaymentProvider` 抽象 · 成本可见 · **启动支付/税务商务申请** |
| **B · 交易与资金** | ~8 周 | 订单完整性 · 价税合规 · RMA · 欧美本地支付 · 汇率与对账 |
| **C · 转化** | ~10 周 | 站内搜索（含搜索词落表）· 促销引擎（可程序化）· 商品模型 · 装修/UGC · SSR |
| **D · 履约与平台化** | ~10 周 | 分仓/库存完整性 · 开放 API+Webhook · 细粒度权限（含 agent 身份）· 多店多站 |
| **E · 客户渠道与亚太** | ~8 周 | 通知中心（LINE/Kakao/WhatsApp）· 会员/B2B · 亚太支付/税务/物流 |
| **F · 引擎与 Agent** | 已交付 | 契约落码 · 四引擎 · Eval · 仿真器 · Agent 舰队 · RSI 雏形 · SEO domain 证伪 |

批次 **A–F 已合入 main**。电商 prod 列指标改为三期持续监控，不挡结项。

**二期明确不做**：通用 Agent 市场、任意业务无契约接入、放开 RSI 改自身安全边界、把电商特例写进引擎层。

### 三期规划（进行中 · Agent Intelligence & Learning Platform）

**一句话**：从 Agent 执行平台演进为学习系统——数据地基（Doris）+ Eval/Reward + 双闭环（实验/训练）。

三期新增 **3J Agent Integration & Control Plane**：Agent 拥有独立的应用/能力/数据源/连接器/绑定管理端（Agent Console），以 Manifest/Capability/Connector Contract 接入 MAPstore、量化、工业及其他行业应用。ERP 仍负责电商交易，Admin 仍负责平台治理；接入授权、`secret_ref`、租户/env/操作范围、健康和审计统一归 Agent，X 应用不得直连控制面数据库，也不得复制接入事实。

权威：[`docs/phase3/plan.md`](docs/phase3/plan.md) · [三期当前审计摘要](docs/phase3/summary.md) · 批次计划 [`docs/phase3/`](docs/phase3/) · 数据面 [ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md) / [ADR-02](docs/phase3/adr/ADR-02-doris-table-model.md)

> **2026-08-31 状态快照**：三期不再使用总百分比汇报，按下表逐批次标记「已完成 / PARTIAL / 未完成」，并明确列出已落地能力和本地剩余项。**生产环境部署与验收不纳入本地三期完成状态**，单独跟踪。

| 批次 | 内容 | 文档状态 |
|---|---|---|
| **3A 数据地基** | `domain-events` · Doris 事实/ODS/DWD · Flink→Doris sink · Lake · 查询服务层 | **本地完成**：v3 事件、结算器、Platform→ERP durable relay、Doris/Flink/Lake 代码、对账与本地验证已落地；长期运行与故障恢复归部署验收 |
| **3B Eval 智能** | EvalRegistry · Judge · 背离监控 · Reward · 标注 | 已完成（含 Console Eval / Annotation 页） |
| **3C Optimization Platform** | OptimizationJob · RSI 窄通路 · Candidate / Gate | **本地完成**：统一 Job、各层窄通路、Workflow Experiment draft 与 Memory/RAG seam 已落代码和定向验证 |
| **3D Experiment Platform** | Experiment Service · 永久 holdout · Shadow / Canary / A-B / MAB · Promotion / Rollback · Drift | **本地完成**：平台代码、simulation/shadow authority、晋级/回滚契约和本地回放已落地 |
| **3E Dataset & Training** | Dataset Factory · Training · Distillation · Model/Reward Registry | **本地完成**：ContinuousTraining 先持久化并回读 scope-bound queued Run 后诚实停止；独立 completed-run authority 再将外部 succeeded receipt 接入 Registry admission→non-serving shadow→lineage；metadata read/diff/export 已有严格 HTTP seam；外部 authorizer/audit/object store/worker/GPU 保留为注入点 |
| **3F Policy Learning** | OPE · Signal Adapter · Policy Candidate · Process Reward · Shadow Adapter | **本地完成**：Signal→Bandit/OPE→Tool Policy Candidate→Gate→3D simulation draft 单一编排入口已落地；RM/Process Reward 诚实标记为未消费注入边界 |
| **3G Continuous Intelligence** | Continuous Eval/Training/Optimization · Auto Experiment/Promotion | **本地完成**：五类训练触发、持久 ledger、自动实验及 sim 白名单 L4 Promotion 全循环已落地，prod 强制转人工 |
| **3I 数据中台** | Metric Registry · DWS · Data API（指标口径唯一） | **本地完成**：Registry、DWD/DWS/ADS、Data API、DQ、Catalog、报表与定向测试已落地 |
| **3J Agent 接入控制面** | Agent Console · Application/Capability/DataSource/Connector/Binding · secret_ref · 租户/env/操作范围策略 · MAPstore/行业应用接入 | **PARTIAL**：控制面、Console、API、策略和本地验收已落地；DataSource rotation/revoke、durable lifecycle/connector-test audit 与 registry-backed ConnectorRuntime 已接入独立 `AGENT_CONTROL` authority（opaque `secret_ref`、semver patch、durable idempotency、退役级联）；真实 Secret Manager/live provider、PostgreSQL RLS/DR 和 MAPstore 端到端待验 |
| **3H Hardening** | 压测 / HA / 安全 / DR · artifact 完整性 · 四层删除治理 | **本地完成**：artifact SHA-256 authority、四层删除协调器，以及负载 P95/清理回读、manifest 备份恢复、ACL 越权负测和四类 Chaos 的 fail-closed 本地工具均已落地；真实基础设施运行与 RTO/RPO 归部署验收 |

#### 3H 本地硬化演练边界

`LocalLoadDrill`、`LocalBackupRestoreDrill`、`LocalAclDrill` 与
`LocalChaosDrill` 统一要求 `hardening-*` 专用租户和 `sim` 环境，并将负载清理、
恢复 manifest/readback、跨租户/env/任意 SQL/内联凭据/无审批写入拒绝，以及
消费者宕机、Doris 不可用、训练中断、结算器落后四场恢复信号绑定到精确、
secret-free receipt。异常、额外字段、scope 漂移或未验证回读一律失败关闭，Chaos
无论成功失败都执行 stop。证据见
[`batch3H0-4-local-hardening-verification.md`](docs/phase3/evidence/batch3H0-4-local-hardening-verification.md)。
这些工具不创建真实基础设施客户端，也不把本地 injected authority 外推为真实规模、
ACL、备份恢复、RTO/RPO 或生产故障演练证据。

#### 3E/3G 本地模型生命周期边界

ContinuousTraining 在 durable queued Run readback 后返回 `training_queued`，不会在同一
调用里假装 worker 已完成。`LocalModelLifecycleAdapters` 在后续收到外部 succeeded
receipt 后，将 `model_eval` 和 `shadow` 阶段接到显式注入的 completed-run、Registry、
shadow 与 lineage authority；仅接受
独立 `succeeded` TrainingRun receipt，并要求 Registry admission 精确绑定
tenant/env/run/model/artifact。最终 shadow 必须 `serving_enabled=false`，且
TriggerEvent→TrainingRun→ModelVersion→Experiment lineage 回读成功。Distilled 与
Reward Model 复用同一条 receipt 合约；scope 漂移、字段歧义、未成功 run、serving
shadow 或 prod 事件均在下游调用前失败关闭。证据见
[`batch3E-model-lifecycle-local-verification.md`](docs/phase3/evidence/batch3E-model-lifecycle-local-verification.md)。
该闭环不启动 worker/GPU，也不把 injected Registry/Gateway 当成真实部署。

#### 3C2-3 Workflow → 3D Experiment draft 边界

Workflow/Planning Optimizer 仍然只产生提案和人审，`apply_workflow_change` 的
hard tripwire 不变。`WorkflowOptimizationDraftService` 建立本地
Candidate → 真实 `gate_change()`（含 held-out）→ human review → 3D draft 链：
它只接受可回放 SHA-256 evidence 与时效/安全角色约束的人审 receipt，自己构造
PLAYBOOK/L-C candidate 和内部 canonical gate binding，红闸零 Experiment，绿闸仅
evaluation/rank/close 并由 `persist_job()` 自动落 Candidate，绝不 `mark_applied`。
tenant/env、workflow version、candidate/evaluation、idempotency、lineage、scope/extra/
伪造/冲突和 credential-shaped 输入均严格校验。
service 还要求显式 `evaluation_authority`/version；完整 EvalSuite（含实际 held-out
selection）fingerprint 与 reward 进入 Candidate preflight identity，既有 Job 会核对
kind/closed status/objective，故同 idempotency 不能通过替换 suite/authority 或 reward
把历史 red gate 改写为 green draft。
`ExperimentServiceWorkflowDraftAuthority` 已通过现有 `create_experiment()` 建立真实
SQLite 3D `simulation` draft：审计 envelope 持久于专用 `traffic_policy` 字段，两个
variant 均为 `serving_enabled=False` / `shadow_only=True`，同 idempotency 可跨新
session replay、不同 payload 在新写前拒绝。它不执行 Workflow、不分配流量、不晋级，
也不提供 apply。详见
[`batch3C2-workflow-experiment-draft-verification.md`](docs/phase3/evidence/batch3C2-workflow-experiment-draft-verification.md)。
该 seam 仍是 **PARTIAL**：这些 Workflow 审计字段目前是 authority-owned envelope，
不是 3D 一等列；`persist_job()` 与 3D draft 目前是两个 commit，尚无跨资源原子事务；
PostgreSQL/RLS、真实 EvalRegistry、跨进程并发唯一性和生产 shadow/执行验证仍待接线。

#### 3F Tool Policy Optimization 的本地闭环

Tool Policy Optimization 只接受经独立 authority 校验的 completed/frozen `tool_use`
Dataset publication receipt，且 request action allowlist 必须精确匹配构造时固定的
allowlist。它复用 PolicyPipeline 做离线 OPE，先以保守 safety/cost 置信边界
fail-closed，再调用仓内唯一 canonical `gate_change()`（含 held-out），最后要求严格
人工 review receipt，才可提交 existing 3D experiment 的 `simulation` draft。候选是
既有 policy/routing artifact 的 `MODEL`/L-A，不是新增工具实现，绝不伪造 `TOOL`/L-D。
通过 canonical gate 与人审的 candidate 先经 existing OptimizationJob/`persist_job`
持久化并回读，再交 3D authority；tenant/env/dataset/version、candidate、lineage/replay
fingerprint 与 idempotency 都绑定。Candidate payload 会持久保存 secret-free request
governance fingerprint/envelope（actor、dataset identity、allowlist、replay 与 guardrail
阈值）；跨新进程/session 的同 key 重放也会拒绝任一 envelope/payload 冲突。任一 receipt、guardrail、
canonical gate、review 或 authority 缺失即 fail-closed。

该接线硬性拒绝 `prod`，只允许 L-A、`serving_enabled=false` 的候选以及 draft
submission；draft 不是 shadow observation、训练完成或流量放行，绝不自动进入 prod/L5。
本地证据使用 SQLite 与 injected dataset/review authority，尚未连接真实 Dataset
Registry authority、HTTP/3J RLS、真实评测数据或生产 3D execution/traffic。

#### 3G0 Continuous Eval durable trigger replay

`ContinuousEvalTriggerConsumer` 只接受冻结的 scheduled/drift domain-event
envelope，并先向既有 `ContinuousEvalRegistryAdapter` 核对 suite scope。稳定评测的
run/result 必须由 Registry authority commit 后才能 ack；新 consumer/new SQLite
session 的同一 event 仅从既有 Registry evidence 回放同一 receipt，不会重跑评测。
`ContinuousEvalReport` 只描述本次执行：首次 stable report 后仍必须二次 readback
exact Registry receipt，才会 cache/ack；缺少 readback 绝不把 report 或内存状态伪装成
durable receipt，且 readback 的 status/run id 必须与该 report 精确一致。
replay authority receipt 必须精确回显 event id、envelope fingerprint、tenant/env/suite
scope、稳定 status、run id 与完整 trigger lineage；同 event id 的 payload/lineage
mutation、歧义或伪造 receipt 都在任何新 run/result 前 fail-closed。ack callback 失败不
nack 已持久结果；同 consumer retry 也会再读 Registry，不能只用内存 receipt 重新 ack；
临时 authority/readback 缺失仍按 retryable nack 处理。

这仍是 SQLite 与 injected ack/nack 的本地 seam：不启动 Kafka consumer、cron、线程或
wall-clock loop，未连接真实 Kafka ACL/consumer group、生产 EvalRegistry、3D drift
subscription 或真实告警传输，状态保持 **PARTIAL**。

#### 3E Dataset metadata 的应用访问与审计门禁

`DatasetMetadataAccessService` 复用 Dataset Registry metadata authority 的既有脱敏
read/diff/export 结果，但不会直接向应用释放。调用须带精确 request scope
（request、tenant/env、actor、dataset、operation 与版本）；仅同 scope、固定安全角色、
authority/version 与 aware time 的 allow receipt 才能继续，export 还要求安全的
approval reference。执行后必须取得同 scope 的审计 ack，才会返回 metadata；缺少或伪造
authorization/audit receipt、跨 scope、凭据形输入或审计故障均 fail-closed。export 仍受
底层 frozen-version 和既有 export authority 双重约束。

该接线现已有严格的 `POST /v1/dataset-metadata/read`、`diff`、`export` HTTP 适配器：
请求体拒绝额外字段和凭据形输入，登录身份必须与 tenant scope 一致，export 必须携带
与 authorization receipt 完全匹配的 approval reference；任何 authority、Registry 或
审计 ack 缺失都不会返回 metadata。默认依赖仍刻意为空，因此当前仍是 SQLite 加
injected authorizer/audit/export authority 的契约验证；尚未接真实 3J RLS/identity
provider、持久审计服务或对象存储，不能视为生产访问审计已验。

#### 3E/3G 连续训练的数据发布门禁

连续训练不会因为 DatasetVersion 已冻结就直接创建 TrainingJob。相同 context 的
FactoryResult 必须先经 Registry 审批并冻结，再由显式注入的 publication authority
发布 Parquet、持久登记精确 object inventory。Parquet authority 必须在任何 source
payload/materialisation 读取前返回严格 receipt，receipt 精确绑定 request、tenant/env、
dataset/version、actor、operation、规范 object key、row count 与由 Registry metadata 和
已准入 sample hash 组成的 source commitment；随后逐样本 canonical hash 校验才允许
序列化。完成前会回读实际持久化 Parquet bytes，核对最终 body SHA-256 和 row count，再写
inventory；最终 body hash 不会被伪装为预授权承诺。quality gate 仅接受绑定
`continuous-publication-{event_id}`、tenant/env/dataset/version/manifest、精确行数、
固定 `map-datasets` bucket 与规范 object key 的 completed receipt。缺少 authority、
发布失败或 receipt 任一 scope/identity 不匹配均 fail-closed 并返回可重试 gate 失败；
冻结版本会在相同 context 的后续调用中再次尝试发布，成功后才允许进入 TrainingJob。
成功路径会清除内存中携带样本的 FactoryResult 缓存，gate 输出和 lineage 不携带样本
payload。

0152 另把 publication request 持久化为 Platform-owned replay authority：同一
request ID 的 scope/actor/Factory 指纹变化在 publisher 调用前拒绝；失败只留下
无 receipt 的 `partial` 状态，成功才允许严格、无 secret 的 completed receipt 重放。
重放会再核对冻结 Registry 与 object inventory，未知 JSON 字段、跨 scope/hash、非
bool 标记或非 aware 时间均 fail-closed。SQLite 已覆盖跨新 service/session 的零
publisher replay 与 request-ID 唯一约束；生产 PostgreSQL 并发 lease/RLS 仍未验。

该接线的本地证据仅覆盖 SQLite 与 fake object store 的
Factory → Registry freeze → Parquet inventory → quality gate 路径；尚未连接真实
PostgreSQL/RLS 或 MinIO/S3，也不代表真实训练、GPU、Gateway shadow 或生产流量已验。

#### 3H5 四层删除：已实现边界与未签署出口

0151 将 Dataset 的 legal-hold/retention/reference 决定和 publisher 的单对象 inventory
持久化；Dataset execution seam 只用该固定对象，exact delete/readback=absent 后才受控
删除对应 metadata。Dataset object adapter 默认关闭，Raw Lake 也只允许固定的
`events/{env}/{tenant}/`、`trajectories/{env}/{tenant}/` 前缀。0150 durable deletion
ledger 与 strict completed receipt→ledger bridge 在 SQLite/注入 authority 下隔离验证，
不是 production coordinator。

状态保持 **PARTIAL**：真实 PG catalog 仍有表缺 `env`，Doris 固定 allowlist 也有
`env` schema gap；Raw/Dataset 尚未跑真实 S3/MinIO ACL/readback。没有生产
coordinator、真实 RLS、跨租户回读或跨进程 worker/API retry 演练，不能把局部 seam
或 completed receipt 当作四层删除已完成。

**数据面部署（ADR-01）**：本机 Docker Compose 单节点 Doris FE+BE；交易面（VPS）与数据面分离，数据面故障不伤交易。查询只走 `app.analytics`（强制 tenant/env 谓词），X 应用不直连 Doris。

#### Admin 商城数据接线（2026-08-27）

- Admin 商品列表以 Catalog 为唯一数据源：有在售 SKU 时，库存、低库存和安全库存均按 SKU 聚合；只有无 SKU 商品才回退 SPU 库存。界面会标明 `SKU` / `SPU`，并禁止在 Admin 误改 SKU 商品的 SPU 库存。
- “商家经营概览”只统计已经存在 `seller_shops` 门面的租户，不再把平台内部租户、账号租户或 Agent 租户误算为商家。
- `/v1/platform/data-health` 由 Catalog 实时计算在售商品、SKU、分类、缺分类、缺主图和低库存，不再使用已失效的通用数据基线；兼容的 `seed-baseline` 只返回标记为 `live_snapshot` 的实时快照，不写入伪基线。
- `/v1/platform/commerce-health` 检查 Platform API 的 PostgreSQL/Redis，以及 Catalog、Order、ERP、Support 四个商城服务的 `/readyz`。Admin 商城运维页不再展示 Agent/数据管道心跳。
- Admin 商城运维页将数据告警前置，提供资源使用进度条（80% / 90% 提示阈值）、服务状态与响应时间表、容器负载摘要及手动刷新。内存容量统一显示“已用 / 总量”；零容量与缺失数据分开显示。服务/资源每 15 秒、数据健康每 30 秒刷新；界面不展示虚构历史趋势。
- Admin 经营、店铺、提现、支付、商品、分类、订单、优惠券、内容、博客和运维查询均区分“真实空数据”与“接口失败”，失败时显示原因与重试入口。
- `/v1/platform/server-health` 明确为 Platform API 容器视角；`/v1/platform/logs` 明确为当前 API 进程内存日志（非持久、重启清空），避免把它误认为全服务器或全商城服务日志。

#### 三期 3D 实验平台（已交付）

3D 将优化环的 **Candidate → Experiment → Production** 闭环接入平台：

- Experiment Service 是唯一 Authority，实验指标和 Guardrail 统一引用 Metric Registry；`env` 强隔离，生产晋级只接受 prod 样本。
- 永久 holdout 默认保护 10% 单元，所有 assignment/apply 路径强制拦截；Guardrail 劣化会自动停止实验并提交回滚联动。
- Shadow 决策与反事实结果物理落表；Canary / Progressive Rollout 禁止跳级，并按 `2×observation_window` pacing。
- A/B 显著性分析、epsilon-greedy + EWMA MAB、Promotion 与 rollback/pin/freeze/disable/replay/reproduce 六操作均保留审计和 lineage。
- 九类 Drift 检测（PSI/KS）接通 Detect → Alert → Eval → Candidate/Retrain 响应链。

实现入口：[`docs/phase3/batch3D-plan.md`](docs/phase3/batch3D-plan.md) · Alembic `0127`–`0130` · `agent/intelligence/experiment/`。

---

### 四期进展（并行纵切已实现 · 发布硬化仍 BLOCKED）

**目标**：不受现有页面格式限制，在保留交易、租户、指标和高风险操作 Authority 的前提下，大幅重构商城与 ERP 前端。商城转向“自然意图驱动的可信购买”，ERP 转向“异常优先的电商经营”，并通过统一商业信号形成前后台决策闭环。

> 四期已进入并行纵切与本地门禁阶段。以下状态只表示当前本地/契约证据；未验证能力不得写成生产已交付。范围、指标和发布门槛以 [`docs/phase4/plan.md`](docs/phase4/plan.md) 及各批次计划为准。

| 批次 | 计划范围 | 状态 |
|---|---|---|
| **4A 体验基础** | 统一语义 token、共享状态 primitives、可访问性与兼容基线；Shop 已改为综合商城主题 | **PASS（原本地代码门禁）**；新商城方向适配与真实环境/跨浏览器验收待完成 |
| **4B 商城发现** | 首页、导航、搜索、意图草稿与传统筛选并存 | **PARTIAL**：基于真实目录字段提供确定性解释；无 prediction/recommendation authority-backed `why_this`，且完整 22 语种本地化未完成 |
| **4C 商城决策与交易** | 商品详情、比较、组合购买、购物车、结账、订单与售后体验 | **PARTIAL**：会员 `/orders/:orderId` 真实详情、shipments/events/tracking 及 pay/cancel/refund/cancel-refund/confirm-receipt/return API + refetch 已接入；guest 只读，review/rebuy 无 order-scoped authority；provider 回跳与真实 guest/member E2E 待验 |
| **4D ERP 工作台** | 六大经营域、角色化首页、统一密度规则、列表/详情/批量操作 | **PARTIAL**：20 项纯电商导航；Agent/Workflow routes、导航、共享全量 Auth surface 与生产 bundle 均已移除；登录、商品导入、九类外贸单据、支付配置、移动端导航和响应式密度通过 typecheck/build/ecommerce boundary contract，生产业务页仍需本轮部署后浏览器回归 |
| **4E 异常与行动闭环** | 统一异常中心、影响排序、电商健康与 Outbox 回执边界 | **PARTIAL**：纯电商 Exception Center、12 checks、typecheck/build 通过；不请求或展示 Agent 提案 |
| **4F 前后台信号闭环** | 买家意图、需求、退货原因与 ERP 库存、利润、履约约束互通 | **PARTIAL**：signal+metric correlation 本地通过；`source_signal_id` 无可信 producer，shopfront v1 consent BLOCKED，retention/Doris 未部署验证 |
| **4G 全渠道与质量** | 多语言/RTL、移动端/PDA、性能、可访问性、视觉回归与契约测试 | **PARTIAL**：自动门禁与 ERP PDA 本地通过（30 checks、typecheck/build）；真实设备/RTL/a11y/Web Vitals/登录会话待验 |
| **4H 发布加固** | 真实链路 E2E、灰度、可观测性、回滚演练与发布门槛 | **BLOCKED**：本地 14 项通过、6 项生产证据阻塞；不批准发布 |

ERP 电商工作台新增九类外贸单据纵切：商业发票、装箱单、形式发票、采购合同、销售合同、报关单资料、原产地证明资料、托运委托书和提单/运单。统一使用列表、预览、创建、详情和下载契约；来源事实只取商城 Order owner 或 ERP 采购单，生成版本化快照，不建立第二套订单/金额/物流事实。平台生成件默认仅为 `draft`；报关、原产地与提单/运单保持 `pending_external`，没有真实验签回执不得伪造 `issued`、运单号、海关号或签证编号。必填字段、状态边界、租户/金额一致性、幂等版本和审计门禁见 [`docs/phase4/trade-documents.md`](docs/phase4/trade-documents.md)。该状态只表示本地工程纵切，不代表外部机构签发或生产合规验收。

4C 的 `/orders/:orderId` 是会员真实详情入口，读取服务端订单、shipments、events 和 tracking，并在 pay、cancel、refund、cancel-refund、confirm-receipt、return 后 refetch 真实详情/退货列表。游客查单只读；review/rebuy 因无 order-scoped authority 保持 unavailable。支付跳转只接受本次 pay API 返回的 `checkout_url`，不信任本地 pending URL。以上不等于 provider callback、真实 guest/member E2E 或生产验收完成。

四期明确不重写稳定的订单、支付、税务、库存与租户底座，不建立第二套指标或权限事实，也不允许 AI 绕过审批静默修改价格、库存、财务、履约或营销预算。

四期本地验证（均不替代真实环境验收）可复核。以下是本轮实际整合命令；只覆盖选定契约/门禁，不声称整库测试全部通过：

```bash
cd MAPstore/webfront
npm run verify:phase4a           # PASS
npm run typecheck                # PASS
npm run build                    # PASS
npm run verify:phase4g           # PASS

cd apps/shopfront
node --experimental-strip-types src/lib/order-detail.contract.mjs       # PASS
node --experimental-strip-types src/lib/discovery.contract.mjs       # PASS
node --experimental-strip-types src/lib/compare.contract.mjs         # PASS
node --experimental-strip-types src/lib/pending-checkout.contract.mjs # PASS
node src/lib/analytics-v1.contract.mjs                                # PASS

cd ../../../..
cd backend
../.venv-test/bin/pytest -q tests/test_commerce_signals.py tests/test_outcome_correlation.py tests/test_outcome_settler.py tests/test_shop_funnel.py tests/test_analytics_events.py tests/test_search_queries.py  # PASS
../.venv-test/bin/pytest -q tests/test_data_transfer.py tests/test_connector_product_import.py  # PASS（跨平台导入契约/连接器）
../.venv-test/bin/python scripts/check_alembic_revisions.py  # PASS: head 0186, 175 revisions

cd ../MAPstore/webfront/apps/erp
node src/lib/phase4d-verify.mjs   # PASS: 46 checks
node src/lib/phase4e-verify.mjs   # PASS: 12 checks（已移除 Agent 表面）
node src/lib/phase4g-verify.mjs   # PASS: 30 checks
npm run verify:ecommerce-boundary # PASS: production bundle 无 Agent/Workflow API
npm audit                         # PASS: 0 vulnerabilities（146 dependencies）

cd ../../../..
python3 scripts/verify_phase4h.py # expected exit 1: 14 local pass, 6 production BLOCKED
```

4H 当前六项生产阻塞为：真实入口/登录 smoke、secret/provider/payment smoke、真实备份恢复、canary/rollback 观察、生产等价压测与 RTO/RPO、外部告警送达。生产发布、真实 provider/payment、真实登录 E2E、备份恢复与 Doris/retention 部署均未宣称完成。

---


## 🔧 故障排查

| 现象 | 处理 |
|------|------|
| Platform / Agent 登录 401 / 表不存在 | `python scripts/init_db.py` 或 `alembic upgrade head`（不可指向 Order/ERP） |
| 商城 Order/ERP receipt、RLS 或 owner schema 缺失 | 以外置 owner admin URL 运行 `docker compose --profile commerce-release run --rm commerce-schema-release`；只读复核可改为 `python scripts/commerce_schema_release.py verify --target order` 或 `--target erp`，不要运行 `init_db` / 全仓 Alembic |
| 发消息后无响应 | 确认 worker 运行：`docker compose ps worker` |
| 403 tenant paused | 风控页解除租户暂停 |
| 429 throttled | 见 `/v1/risk/pause/status` |
| Kafka 事件不通 | 检查 `event-relay` / `risk-consumer` 日志；容器内 `KAFKA_BOOTSTRAP=kafka:29092` |
| Doris 起不来 / 无 BE | `docker compose logs doris-fe doris-be`；FE HTTP `:8030`，查询口 `:9030` |
| 本机连不上 Postgres/Redis/MinIO | 宿主端口是 `5433` / `6380` / `29000`，不是容器内默认口 |

```bash
docker compose logs -f api worker scheduler
docker compose logs -f risk-consumer flink-jobmanager doris-fe
```

---

## 🤝 贡献

欢迎 Issue / PR。提交前请确保：

1. ✅ `cd backend && pytest tests/ -q --cov=app --cov-fail-under=40` 全绿（或 `--no-cov` 快速本地跑）
2. ✅ 重大功能附带**灰度开关**
3. ✅ 数据模型变更附 **Alembic 迁移**
4. ✅ 安全相关变更附**测试用例**
5. ✅ **目录/模块/边界/拓扑有变时，同步更新「📂 项目结构」与「🏗 架构总览」**（AI 同样强制遵守）

---

## Phase 3 本地收口日志

- 2026-09-05 · 电商发布候选收口：ERP 改用独立最小 `CommerceAuthProvider`，20 项导航与 production bundle 不含 Agent/Workflow routes 或 API；商城购买路径补齐无评分/无视频/错误与空状态、库存上限、移动端加购和购物车焦点管理。前端升级到 Vite 8.2.2 / plugin-react 6.1.1，商城与 ERP typecheck、生产 build、10 项商城契约、10 组 ERP 门禁和联网 `npm audit`（146 dependencies，0 vulnerabilities）通过。0183 持久化商品 HS Code/ISO-2 原产国与采购单 ISO-4217 币种，历史值保持 NULL；生产拆分库已用幂等 SQL 应用并核验 0182/0183 结构。云途只读沙箱探针验证 OAuth、272 行国家字典和 626 行产品字典；这不等于 272 国可配送，完整真实建单/面单/轨迹/取消仍须按 v2 provider-readback 门禁验收。
- 2026-09-05 · Stripe 资金安全：主动退款、迟到付款自动退款和孤儿 Checkout 补偿仅在 Refund `succeeded` 时推进本地资金/库存/结算，pending/失败状态保持可重试；支付与取消 CAS 双向竞态已收紧，禁止 ACK 后留下状态分叉。该项为代码与组合回归事实，不自动代表本轮真实 Stripe/YunExpress E2E 已完成。
- 2026-09-05 · 发布专项回归：provider 证据回查、支付路由/Webhook、退款资金安全、贸易事实、云途客户端/探针、承运商路由/履约 saga、物流部署契约及电商边界共 13 个测试文件、125 项测试全部通过；迁移检查为单一 head `0183`（172 个 revision）。这是代码发布门禁结果，生产外部 E2E 仍以部署后的真实 Stripe/YunExpress readback 为准。
- 2026-09-03 · 云途沙盒履约前端收口：ERP 承运商页读取脱敏连接可用性与服务产品同步结果，履约页展示云途自动下单门禁、下单/面单/轨迹回写字段；通过门禁的 `auto_book` 批次允许留空 `tracking_no`，手动承运商仍要求真实运单号，后端未确认时保持 `processing`。OAuth/HMAC-SHA256/Base64、沙盒/生产换密钥边界与只读验收见 [`docs/phase4/yunexpress-sandbox.md`](docs/phase4/yunexpress-sandbox.md)。本地 UI typecheck/build 通过；真实云途下单、面单和轨迹 E2E 尚未宣称完成。
- 2026-09-03 · ERP 跨平台商品导入 Preview/Apply：支持 Shopify、Amazon、Temu、TikTok、1688、Alibaba 与 CSV；连接器只读拉取使用 `rows=[]`，手工载荷最多 500 行；Preview 先冻结逐行标准化结果，只有显式确认并携带 `batch_id`、必填 `preview_token` 与租户幂等 `operation_key` 才能 Apply。Catalog owner 只创建/更新 inactive 草稿，来源库存与 active 状态不可信且不写可售库存；批次支持部分失败、逐行错误与审计，token 只存 hash、30 分钟过期。新增迁移 `0181`；已通过 ERP data-transfer contract/typecheck/build 与定向后端测试，但尚未用真实平台凭据完成端到端验证，不能宣称生产导入完成。详见 [`docs/phase4/cross-platform-import.md`](docs/phase4/cross-platform-import.md)。
- 2026-09-02 · 生产支付闭环与 ERP 营销分库修复：Stripe 沙盒真实完成下单、支付 Webhook、全额退款与库存回补，订单状态由 `paid` 收敛为 `refunded`；发布后日志发现 ERP 营销表未进入拆库 registry/bootstrap，现将 11 张营销权威表显式归属 ERP、补齐 split metadata import 与边界回归，生产 ERP 库按当前模型幂等 bootstrap 后重新验证支付事件。该验证仍是 Stripe test mode，不代表 live-mode 收款资质或真实资金结算已启用。
- 2026-09-02 · CRM/营销竞品能力补齐：CRM 新增租户级多销售管道、可配置有序阶段、唯一启用默认管道、动态关闭语义、跨管道 from/to 历史、重开约束、历史引用删除保护及按管道/阶段/币种聚合；营销 Flow 新增白名单 first-match split 与确定性 exit，Provider feedback 新增数据库唯一回执、精确重放、单调严重度、hard bounce/complaint 全局 suppression、频控联动以及 Campaign/Variant 退信投诉指标。新事件持久区分显式/缺省 `occurred_at`；该历史记录对应当时的迁移链 head `0177`，当前 head 已推进至 `0183`（见迁移与四期门禁章节）。按本轮用户要求未执行单元、集成或端到端测试；仅完成相关 Python `py_compile`、ERP TypeScript `tsc --noEmit` 与 diff whitespace 检查，不代表生产 PostgreSQL 迁移、真实邮件/SMS Provider 回调或生产发布已验证。
- 2026-09-01 · Shop 竞品履约对齐：新增租户级订单物流/分仓规则、优先级首命中、真实订单预览、规则 CRUD/启停与 ERP 配置页；规则决定固化到批次并进入审计。真实发货从固定默认仓改为目的地区域 + 优先级 + 整包可用库存路由，重复 SKU 聚合校验，规则仓不可用时失败关闭。新增迁移 `0176`，已通过 SQLite 空库 `0001→0177` 完整迁移链、`0177→0175→0177` 往返、101 项履约/库存/Saga/ERP 相关回归（修正 1 个测试隔离后复跑通过）、ERP TypeScript typecheck 与生产构建；不代表生产 PostgreSQL、外部渠道订单同步或真实物流商联调完成。
- 2026-09-01 · Waffo 订阅回调资金安全：移除进程内 LRU，新增与 `BillingAccount` 同属 PLATFORM 且同事务提交的 append-only delivery receipt；精确重放不再重复延长周期，失败可重试，同 ID 异 payload 冲突失败。新增单头迁移 `0174`，已通过 SQLite 空库完整迁移链及 `0174→0173→0174` 往返；该记录不代表真实 Waffo webhook 或生产 PostgreSQL 演练完成。
- 2026-08-31 · Model Routing serving authority：MODEL OptimizationJob 的批准证据与 provider 权重在同一 PLATFORM 事务落地为不可变版本，支持幂等 apply、active compare-and-set 回滚和 Router 每请求读取；Registry 只解析正权重 serving Deployment。新增单头迁移 `0173`。该记录只证明本地 authority/失败关闭，不代表真实 provider shadow/canary、线上成本/延迟窗口或生产回滚演练完成。
- 2026-08-31 · 非营销/CRM MVP 收口：资金/Webhook/订单、通知与连接器、APAC、
  B2B/订阅、Agent/Dataset 和分库所有者边界完成失败关闭与定向验证；Outcome 事件改为
  PLATFORM 事务 relay 后经幂等 RPC 进入 ERP outbox，新增单头迁移 `0172`。该记录不代表
  真实支付/provider/Secret Manager/object store/PostgreSQL 或生产发布已验。
- 2026-08-24 · 3J4 AccessPolicy runtime：已验证已提交的 `ControlPlaneRegistry`
  policy receipt 经公开 scoped readback → `RegistryAccessPolicyLoader` →
  `AccessPolicyRuntimeChecker` → `ConnectorRuntime` 的本地调用边；同一注入 runtime
  在另一 authority session 提交 revoke 后会重新读取并拒绝，不能复用 ORM stale
  active policy。该验证仅使用 SQLite/injected transport/secret resolver；真实
  PostgreSQL RLS、Secret Manager、approval authority 与生产 connector 仍未演练。
- 2026-08-24 · 3E5 Distillation → queued Training：删除原内存 evaluator/registry/gateway 伪成功路径；强模型标注经 Factory 写入真实 Dataset Registry，显式人审后冻结，再持久化精确 Config/Job 并通过既有 Submission authority 写入唯一 queued Run。跨 session 重放绑定请求、Dataset、审批与 submission lineage；descriptor 临时失败仅保留 frozen Dataset，精确重试不重跑 teacher/Factory，变异请求零新增。该状态不代表训练完成、模型准入、shadow 流量或生产部署。
- 2026-08-24 · 3E3 Model Registry admission：Registry artifact 的 canonical URI/SHA-256 经显式 byte authority 验证后才可进入既有 evaluated gate；artifact 与 EvalSuite/benchmark 身份持久绑定，跨 session 精确重放不重读对象。该闭环仅为本地 SQLite/fake object storage 验证，不代表生产 S3/IAM、部署或 serving 已完成。
- 2026-08-24 · 3E4 TrainingJob → TrainingRun：冻结 DatasetVersion 与同租户/env TrainingConfig 先持久化并回读 queued TrainingJob，再经既有 Trainer Adapter submission authority 写入并回读唯一 queued TrainingRun；重放绑定完整 job/run/descriptor 身份，失败保留 Job 且不伪造 Run。该闭环仅落本地训练元数据，不启动 trainer、GPU、provider 请求或生产部署。
- 2026-08-24 · 3E0 Factory → Dataset Registry：确定性 FactoryResult 经全量 scope、manifest、治理字段预检后原子写入 Dataset/DatasetVersion/Split/Sample；样本 payload 不落库，跨 session 重放不重复，已批准或冻结版本仅按不可变身份只读复用。该闭环仅验证本地 SQLite 元数据，不包含 Parquet/Object Storage 或生产部署。
- 2026-08-24 · 3E0 Registry Metadata：本地链路已贯通 Factory build → 四表 Registry draft → 人审冻结 → metadata read/export；read/diff/export 对 version 与全部 Split/Sample scope fail-closed，并递归脱敏凭据、拒绝导出 payload/prompt。export 仅产生带 SHA-256 的元数据 manifest，不读取 Parquet/Object Storage bytes，也不代表 HTTP 或生产授权已接入。

---

## 📄 License

[MIT](LICENSE)

---

<div align="center">

**核心理念：多商家隔离 · 微服务履约 · 三端协同 · 内置智能体自动化 · 全程可计量可审计**
</div>

### Shop 目录搜索分库修复（2026-09-08）

Catalog 分库 bootstrap 现在复用迁移 0094 的 PostgreSQL 搜索 DDL，补齐
`pg_trgm`、持久化 `search_vector` 和三个 GIN 索引；`schema-verify` 会检查这些
搜索前置条件，避免仅表集合正确就通过。DDL 只在 Catalog 管理员迁移路径执行，
请求处理不自动修改数据库。已有库需运行受控分库迁移后再次验证；当时尚未部署；当前迁移/上线结果见当日发布记录，
不能据此宣称线上搜索 500 已恢复。

回归：`backend/tests/test_catalog_search_schema.py` 可通过 `CATALOG_SEARCH_TEST_URL`
指定隔离 PostgreSQL 测试库，检查重复升级、英文全文检索、中文召回、更新后索引同步与回滚；
未配置时 PostgreSQL 项明确跳过，SQLite 测试不替代 PostgreSQL 验证。

商品列表 `sort=rating` 已改为数据库先聚合当前店铺的已发布评价，再按平均分、
评价数、创建时间与 ID 排序分页；不再只对当前页重排。分页回归覆盖高分旧商品、
同分评价数量与待审核评价排除，避免首页遗漏实际高分商品。

### Shop 商家发现（2026-09-08）

新增 `/store/shops` 营业商家目录，首页与导航提供入口；支持店名/slug 搜索和分页，
商家详情支持店内搜索、排序与服务端分页，商品跳转和加购保留店铺上下文。
公开店铺 API 使用白名单字段，不公开佣金等内部 RPC 信息；目录计数先分页再逐店
绑定租户上下文，详情计数也绑定租户，保持 Catalog 行级隔离。
当前目录从 Platform 读取营业店铺后筛选分页，最多每页 48 个计数查询；大型商家量级
仍需 Platform 分页 RPC/公开目录读模型。逛店入口已实现；统一商品排序随后由下述全商城目录补齐，商品主档/Offer 已在下述审核关联阶段实现，跨店结账尚未实现。此处为部署前记录；已随 2026-09-08 Marketplace 发布。

### Shop 全商城目录（2026-09-08）

首页、商品目录、搜索与特惠页接入 `/v1/shop/marketplace/products`，只包含 Platform
登记为 active 的商家与上架商品；响应为商品附加公开卖家身份，详情、比较和加购
保留店铺 slug。结果在数据库中统一排序后分页；价格以有效规格最低价排序，按商品
原币种筛选（默认 USD），不假装实时换汇，也不跨币种比较数字。

迁移 `0188` / Catalog 分库 bootstrap 为 products、product_variants、product_reviews
增加仅 SELECT 的公开商家范围策略。请求从 Platform 取得允许的商家 ID 后写入事务局部
上下文，不授予 service 或写权限；完成/异常后清理上下文。缺少策略时返回 503，
分库 schema-verify 同时检查策略。网关和两套 Kubernetes 入口已添加 Catalog 路由。
必须先迁移 Catalog、部署后端，再发布前端；本地代码与测试不代表线上已发布。

边界：统一目录与下述审核主档/Offer 为分开的能力，尚未开放跨店结账；同店购物车限制仍然有效。
商家注册表仍为一次读取全部营业店铺；分类沿用已有店铺分类 ID，未声称有统一平台类目映射。

购物车另增加同店跨币种阻止提示，避免把不同币种金额合计；平台店铺别名在新加购与本机恢复时统一为默认店铺身份。

全商城查询不生成当前页面未使用的分面，避免每次分页把全部命中商品拉入 Python 内存；计数、排序、分页仍在数据库中执行。

本阶段验证：后端相关回归组 46 通过/1 跳过；最终目录与搜索重跑 14 通过/1 跳过；另有 2 项真实 PostgreSQL 非超级用户/asyncpg 测试通过。前端类型、构建、卖家/购物车/本机状态契约及生产资产、4G 自动检查通过。隔离浏览器测试验证卖家链接、币种切换与跨店加购阻止，未测试真实支付或部署后的生产入口。

### 同款主档与多卖家报价（2026-09-08）

Catalog 新增平台审核的 `marketplace_products` 与 `marketplace_offers`，迁移 `0189`
或分库 bootstrap 创建表并施加平台租户隔离。管理员可在 `/store/catalog-admin` 新建
精确款式主档，加载卖家商品事实后绑定具体 SKU、选择成色，并撤销关联；后端每个管理
请求都校验平台管理员身份。此审核工作台当前为中文，买家报价文案提供英/简中/繁中，其余语言沿用英文回退。

商品详情通过 `/v1/shop/marketplace/product-offers/{product_id}` 获取审核关联的同款报价，
仅展示营业店铺、上架且有货的准确 SKU，并限制同币种、同成色。报价读取当前价格和库存；
身份信息（名称、描述、图片、类目、规格、结构化属性等）改变会使旧审核指纹失效。
价格与库存变化不使关联失效。报价链接保留商家与规格，目的地运费、税费和最终订单仍在
选定卖家处核算；没有跨店支付，也不宣称此处价格为到手价。

同款关联不按名称自动合并，不回填或编造生产数据。关联以显式平台审核为准；当前对同款
候选逐条核对身份后排序分页，大量卖家报价下仍需后续批量校验/目录读模型。现已在 Catalog 物理库迁移并部署，生产审核关联不造假填充。

报价链接中的指定规格失效时，详情页显示不可用并阻止购买，不静默切换到其他 SKU。新表发布还需执行 Catalog 分库权限授予/验证步骤，确保运行时角色具备表权限，不能只执行 DDL 就宣称可用。

管理员审核快照直接展示用于计算身份哈希的同一份事实；提交携带该哈希，商品在预览后改变会返回 409，要求重新载入并审核。

本阶段验证：Offer/全商城/分库回归 17 项、SQLite/PostgreSQL 新表迁移 2 项通过；
最终审核快照修改后 Offer 3 项复验通过。前端类型、构建、资产、购买路径、精确规格
与原卖家边界契约、4G 自动检查通过。隔离浏览器验证同款报价跳转及失效 SKU 的禁购与
主动恢复；无生产写入、下单或支付。审核记录目前保存最近审核人/时间，尚无完整不可变历史。


### Shop 重构第六批：多商家分组购物车（2026-09-08）

购物车现在可同时保存多个卖家与币种的商品。页面及抽屉分别列出每组小计和结账入口，
不把不同币种相加。结账 URL 明确携带分组，报价、支付方式和下单仅使用所选组；
分组失效不会自动切到其他商家，多组购物车直接打开无分组结账页时要求先选择。
“立即购买”定位到商品所在组，购物车商品链接保留准确 SKU。每行数量限制为 1–99，
每次结账最多 50 行以匹配现有待支付快照解析上限（后端数量校验为每行 1–99）。
存储继续兼容旧数组，迁移行 ID 并规范平台别名。

未完成订单不会因切换分组或增减数量自动丢弃；已有订单需核实、继续付款或由买家主动
开启新结账。付款成功后只扣减该订单快照中的商品数量，保留其他卖家、币种和后来追加的数量。
待支付快照新增可选币种标识（不保存价格、地址、邮箱或支付 URL），旧快照缺少币种且
匹配多行时保留购物车，不猜测要删除哪行。此为当前浏览器购物车，尚无服务端跨设备同步
或多标签页并发合并；现有单个待支付订单槽位要求逐笔处理，未实现跨店合并支付/结算。
新增分组文案覆盖英/简中/繁中，其他语言使用英文回退。本批已随 2026-09-08 Marketplace 发布。

本批验证：`npm run verify:cart-groups` 覆盖行身份、旧数组迁移、分组选择、数量边界、
币种变化不得复用订单以及付款快照扣减；类型检查、生产构建、购买路径、支付门禁、
卖家身份、生产资产及 4G 自动检查通过。卖家上下文 pytest 1 项通过。
隔离浏览器验证三组商品（Beta/USD、Alpha/USD、Euro/EUR）并存、小计不混加、
只结算选中卖家、SKU 返回链接和重新打开无分组结账页时的选择提示。未下单或支付；
付款后扣减由纯函数回归覆盖，未执行真实支付回跳验收。临时预览不含配送配置，
配送不可用时提交保持禁用；付款成功页提供返回剩余购物车入口。

### Shop 重构第七批：购物车实时商品核验（2026-09-08）

购物车与结账页按准确卖家/商品/SKU 重新读取目录事实，区分商品下架、规格失效、
币种变化、库存不足、价格变化和读取失败。价格变化需买家主动确认；确认只修改该行
价格快照，保留数量及其他分组，旧核验不能覆盖后来确认的价格。库存不足需调整数量，
失效规格或币种需返回商品页重新选择，不静默替换。新文案英/简中/繁中，其余语言英文回退。

结账按钮与提交函数均要求核验通过；提交前再次只读核验，发现变化或购物车版本改变
便停止，不创建订单。确认价格后重新请求运费/税费报价，报价失败、刷新中或币种不符时
阻止提交。核验不预占库存、不锁价，最终价格与库存仍由 Order 服务在创建订单时校验。
同店同商品的多个 SKU 合并一次读取，最多并发 6 个目录请求；当前仍使用详情接口，
大购物车后续可改为服务端批量核验。本批已部署；真实沙盒支付回跳与交易证据见当日发布记录。

本批验证：`npm run verify:cart-review` 覆盖准确 SKU、下架、币种变化、库存不足、
价格确认、旧核验保护、错误分类、同店请求合并与最多 6 并发；分组购物车/待支付契约、
类型、生产构建、支付门禁、购买路径、生产资产和 4G 自动检查通过，卖家上下文 pytest
1 项通过。隔离 SQLite + 实际 Catalog API 的浏览器检查验证旧商品失效提示、
US$20→US$25 需确认后才更新小计、库存 1/购物数量 2 的警告以及减回 1 后恢复。
核验接口直接请求真实 API，即使显式开启开发演示也不回退 mock。测试商品已从购物车
移除，临时服务已停止；没有生产写入、下单或支付。测试环境缺少配送配置，提交禁用同时
受配送门禁影响，未将其当作真实付款或完整订单链路验证。

### Shop 重构第八批：有货与评分筛选（2026-09-08）

全商城目录和搜索新增“仅看有货”和 1–5 星最低评分筛选。服务端
`GET /v1/shop/marketplace/products` 接受 `in_stock` 与 `min_rating`，在搜索、计数、
建议和分页前统一过滤。存在有效 SKU 时以有效 SKU 是否有库存为准，不用 SPU 的
遗留库存或停用 SKU 充当有货；评分只统计同租户商品的已发布评价，未评价商品不满足
最低评分，不将 3.5 四舍五入成 4。筛选仍限于所选币种和营业商家。

筛选保存在 URL 和本机保存搜索中，切换条件重置分页；搜索无结果的替代推荐保持库存、
评分、币种与分类限制，撤销关键词条件不清掉其他筛选。提供清除库存/评分条件入口。
新增文案支持英/简中/繁中，其余语言英文回退。单店分类页尚未开放这两个控件，
库存筛选不代表库存已预留，也不替代结账前核验。已部署生产域名。

验证：全商城后端回归 5 项通过（包含新增库存/评分/建议/分页用例）；前端类型、
本机搜索保存契约、生产构建、资产和 4G 自动检查通过。隔离浏览器验证
`q=Keyboard&in_stock=true&min_rating=4` 仅返回有货且评分达标的 Beta 商品，分页回到 1。
额外修正过期页码：回到有效页，不将空页误报为整次搜索无匹配；拼写建议和关键词撤销
保留硬筛选。没有生产写入或部署，未进行生产 PostgreSQL 执行计划/性能验收。

### Marketplace 生产发布准备（2026-09-08，以下为上线前历史记录）

发布前修复 Catalog 镜像缺少 `app.infra.public_catalog` 的打包问题；迁移链检查改用 AST
读取真实的普通/带类型赋值，支持单值/merge 父版本，不执行迁移文件。不可解析文件阻断
发布，不再跳过后错误报告成功。当前正确识别 178 个迁移，唯一 head 为 `0189`。
生产 VPS 的 SSH 认证已通过；公网 `/readyz` 为 200，仅为旧版本基线。本机 Docker
daemon 不可用，已改在 VPS 构建独立 Catalog 候选并完成无网络导入/路由检查。生产
备份恢复演练、迁移、版本切换和完整交易验证尚未完成。

发布相关回归 92 项、隔离 PostgreSQL 回归 7 项通过。候选镜像
`map-shop-catalog:marketplace-8e6afdfc` 已构建但未替换现网。当前发布门禁因缺少完整交易
证据阻断；Stripe 测试凭据只读检查成功。云途 sandbox 的 US 产品目录曾返回 503，
后续复查已恢复，见下述修复记录。
未绕过 gate，没有创建测试支付/运单或修改生产业务数据。发布证据、镜像哈希和剩余
切换前置见 [Marketplace 生产发布准备](docs/phase4/releases/20260908-marketplace-preflight.md)。


### 交易发布证据修复（2026-09-08，以下为联调前历史记录）

云途官方产品文档确认 GET `/v1/basic-data/products/getlist?country_code=US` 合约正确。
生产主机重新执行 OAuth、国家列表、目的国目录和完整只读探针均成功；US 目录解析出
591 个产品。该目录成功不等于真实建单、面单、轨迹或生产账号审批通过。
共享客户端改为取得 Token 后生成签名；Token 锁内重新检查有效期。GET 遇到传输错误或
502/503/504 最多额外重试一次（间隔 0.5 秒，每次重新签名）；POST 建单/取消、鉴权
失败、限流、业务失败和无效 JSON 不自动重试。持续失败仍阻断履约。

`verify_commerce_delivery_e2e.py` 现在回查订单目的国产品目录，并额外读取专属 Order、
ERP 数据库的已处理验签回执、重复回调计数、全额退款回执及对应卖家的云途回执。
仅有真实 provider ID 和文件内的成功布尔值不足以通过。只读查询使用显式
`ORDER_DATABASE_ADMIN_URL` / `ERP_DATABASE_ADMIN_URL`，数据库分别限于 `shop_order` /
`shop_erp`，不回退 Platform/Agent DSN；事务为 READ ONLY，缺表/无读取权限直接失败。

新增 `backend/scripts/collect_commerce_delivery_evidence.py --order-id <已完成联调订单ID>
--output <证据文件路径>`，从真实回执采集后重新查询 Stripe/云途，全部通过才以 0600
权限新建文件，拒绝覆盖已有文件。它不创建支付、运单、退款，也不补造签名或轨迹。
验收执行流程见 [云途联调说明](docs/phase4/yunexpress-sandbox.md)。
当时现网查询未发现已验签 Stripe 回执，完整交易证据仍缺失；需要已批准的测试收件
资料和物流产品，完成同一订单支付—回调重放—发货—退款联调后生成证据。
最终联合验证：客户端、探针、provider 回查、owner 证据与发布门禁共 119 项通过
（含真实隔离 PostgreSQL 查询）。修复客户端在生产主机独立进程的只读 probe 为 ready，
公网 `/readyz` 仍为 200。本次尚未切换生产服务或迁移数据库。


### 沙盒直接联调与面单修复（2026-09-08，过程记录，最终状态见发布记录）

用户明确授权直接使用沙盒测试数据；不再把工作人员批准测试地址作为常规前置条件。
云途官方单票寄件文档提供默认沙盒产品 `S1002`。实际调用已为独立接口测试单
`MAPSBX20260908A001` 返回沙盒运单，订单查询成功；这不是商城完整交易验收证据。
联调发现面单请求错误使用 POST：已改为官方 GET `/v1/order/label/get?order_number=...`，
解析 `label_string`，并支持从明确白名单的云途对象存储下载 PDF。下载使用独立无认证
客户端、不跟随重定向，限制 4 MiB 并校验 PDF 文件头，输出 Base64 而非带签名的存储 URL。
修复源码在 VPS 独立进程验证取得 55,641 字节 PDF；相关 47 项测试通过。

已通过公网创建 `is_test` 测试订单 `SHOP-417A34E6FFC7655D21E9`，用户完成沙盒付款。
Stripe 回查确认 USD 65.51 已支付且 `livemode=false`，Order 数据库确认真实
`checkout.session.completed` 回执验签通过且处理成功；重复投递、同单履约和退款仍待验证。
实际云途轨迹响应使用 `result[].track_Info.track_events`，现已支持该结构，优先读取
`process_utc_time`，保留 `ORDER_CREATION` 原始事件，避免把预报当作实际揽收。
本次新增代码尚未替换现网服务。

支付事件真实重投后，Order 回执确认 `delivery_count=2`、`duplicate_count=1`、
`payload_mismatch_count=0`。同单联调发现默认 ERP 待发货列表会排除测试订单：现新增
建批次参数 `sandbox=true`，只允许明确标记的测试订单、`sandbox_only=true` 云途
承运商及官方 sandbox 地址，建单时再次校验；默认列表规则保持。测试订单禁止进入
实际库存交接 `/ship`，沙盒验证记录真实运单/面单/预报，不伪造物理揽收。
恢复建单仅把官方 `02039006`（订单不存在）识别为可继续首次创建，其他异常仍阻断。

同单沙盒运单 `YT2625123500101432` 已生成 54,624 字节真实 PDF；USD 65.51 已通过
Order 退款 RPC 全额退回并回补库存。真实新版 Stripe `charge.refunded` 未内嵌退款列表，
导致现网对账拒绝不完整证据。处理器新增验签后的按 Charge 分页回查：核对付款、币种、
退款终态及累计金额，仅采用与签名事件累计额一致的历史退款序列；缺页/歧义仍拒绝记账。
原始签名负载及其哈希保持原样，不向事件补写伪造退款明细。该修复待部署与真实回调重验。
验收器同步适配实际 Refund 对象不含 `livemode` 的合约，改以其精确 Charge ID、
已验签退款事件的 `livemode` 及模式匹配的 API 密钥证明归属，拒绝跨 Charge 退款引用。
同时支持终态成功的 `refund.created` / `refund.updated`：以签名中的 Refund ID 关联
实际 Charge 和退款历史，不把 pending/failed 事件计为到账。原 `charge.refunded`
候选入口重投出现字节哈希差异，已被拒绝且保留异常计数，不能将该次 HTTP 200 当作业务成功。
证据读取使用真实 webhook 命名空间 `stripe_shop`（支付/退款账本仍为 `stripe`），
隔离 PostgreSQL 测试同步该实际写入合约。


### Marketplace 生产部署与沙盒验收（2026-09-08）

新版已部署至 [生产商城](https://shop.metaflowing.com/store/)。本次更新 Gateway、Catalog、
Order、ERP；Agent/worker/scheduler 未部署。公开目录返回现有 16 件商品及 1 家自营店，
搜索、库存/评分筛选、商品静态资源均已在公网返回 200。没有编造第三方商家或审核报价。
Catalog 目的国定价现在直接查询本域市场价格表，镜像显式包含税额展示的纯计算模块
`shop_tax.py`。买家评价使用 Order 认证购买行的卖家归属，避免审核后的评价在卖家评分
聚合中消失。跨店个人评价读取限制到 JWT 用户，临时数据库
读取权限在查询后恢复；目录/分库回归 52 项及真实 PostgreSQL 权限回归 1 项通过。

用户完成 Stripe 沙盒付款后，同一订单 USD 65.51 已通过真实验签回调、重复投递核验、
云途 S1002 沙盒运单与 PDF、实际预报轨迹及全额退款，库存已回补。供应商与 Order/ERP
数据库回查通过；不把沙盒预报写成实际揽收，不执行测试订单的物理交接。支付和物流当前
仍为 test/sandbox，未启用真实收款与真实发货。

部署使用 VPS `/opt/map/releases/compose.marketplace-20260908.yml`，并同步默认
`docker-compose.override.yml` 防止后续启动误回旧版本。保留固定镜像回滚清单；Catalog
迁移限于搜索、公开读取政策、主档/报价表及权限。已备份四个电商物理库并完成 Order
恢复演练；加密异机副本与恢复密钥保存在本机被 Git 忽略的 `.release-backups/20260908-commerce/`
（目录 0700、文件 0600），禁止提交。详细镜像、命令、验证边界及证据见
[发布记录](docs/phase4/releases/20260908-marketplace-preflight.md)和
[实际交易证据](docs/phase4/releases/commerce-e2e-postdeploy-20260908.json)。


最终公网浏览器验收：美国目的地的商品/SKU、运费 USD 19.31、分组购物车、当前价格/库存
核验及结账合计 USD 65.51 均正常，没有再创建订单；390px 手机视口无横向溢出，无页面
异常或本站 5xx。最终镜像打包/部署边界 27 项通过。截图及最终镜像 ID 已归档至当日发布记录。

### 商品语言与账户入口修复（2026-09-08，已部署并验证）

排查确认原有 16 件商品的 `names` / `descriptions` 均为空；现已通过限定商品与原文校验的 Catalog 维护流程补齐 22 个语种的名称/说明，并修复购物车语言显示。账户页改为品牌说明与完整表单双栏，增加显式标签、密码显示/隐藏、与服务端一致的注册密码要求、验证码状态、真实帮助/政策链接和登录后的账户快捷入口；继续使用原登录/邮箱验证码接口，注册成功后仍需登录，不伪造会话或不存在的第三方登录能力。

商品多语言修复使用 `MAPstore/scripts/apply_catalog_translations.py` 和受控译文清单，默认预检，应用时验证 Catalog 租户、商品身份及原文 SHA-256，并在事务提交前保存只含译文字段的私有备份。现有非空译文保留；价格、库存与 SKU 不变。新商品需要准备/审核译文清单，系统不声称自动翻译所有未来商品。搜索和购物车按当前语言显示；已知 Edition/Standard 标签同步本地化。详情见 [本次发布记录](docs/phase4/releases/20260908-product-language-account.md)。

### SKU 与上货售卖链路修复（2026-09-08，已部署并验证）

现网 16 个商品各有一个 `Edition=Standard` SKU，命名来自分类占位清单；图片清单记录的是具体物品的生成示意图，缺少真实型号/规格资料。这批资料尚不能视为已完成商业 SKU 核验。已修复前台 SKU 主图优先级、稀疏规格组合无法切换、详情把商品 UUID 标作 SKU 的问题；不存在或重复的规格组合不自动替换成其他 SKU，禁止购买。本次以验证和修复系统上货、售卖能力为重点；不会将示意资料改写为未经核验的真实商品规格。

本次验收已扩展为正式上货到售卖链路，详见 [SKU 与商业链路验收记录](docs/phase4/releases/20260908-sku-commerce-acceptance.md)。Catalog 商品详情通过 ERP 的租户限定内部接口读取完整图册；SKU 图片上传改为按准确 SKU ID 和租户定位，移除前 500 商品扫描限制。ERP 首张上传图片与实际主图同步，避免导入封面与后台主图标记不一致。

SKU 商业链路验收还修复了预留库存语义：下单减少的是可售 `stock`，同时增加 `reserved_stock`；发货只消费预留，防止重复扣可售库存。`available_stock` 与捆绑库存判断直接使用已扣预留后的 `stock`。所有 SKU 停用后商品仍保留“有规格”身份，可售为 0，不回退到遗留 SPU 库存。单行 SKU 写入与矩阵写入使用同等级别的编码/组合校验，PostgreSQL 下按租户串行化 SKU 唯一性检查。ERP 规格编辑不允许直接改库存，库存调整明确指定 SKU 并使用现有流水与 outbox。

新建 ERP 商品默认收款渠道为 Stripe，编辑时可明确选择并保留现有渠道；前台订单返回准确商品与 SKU ID。ERP 库存区分实物 `qty` 与锁定 `locked_qty`：订单事件投影 Catalog 当前权威状态，发货减少实物并释放锁定，重复/延迟事件不二次扣减；未获 Catalog 确认的库存流水阻止覆盖投影并进入重试。

整件商品删除、批量删除与 SKU 删除均检查未完成订单和已预留库存；Catalog 锁定商品后检查，避免下单预留成功而订单尚未提交时被删除。Order 不可用时禁止硬删除。

浏览器验收发现 ERP 引用另一个 workspace 的共享 UI 时打入两份 React，导致 Hooks 运行时白屏。ERP 与商城 Vite 均显式去重 React/react-dom，并以实际浏览器渲染作为构建后的发布门禁。

生产实测进一步修复 ERP 缺失对象存储环境配置：Compose 显式传入 S3_ENDPOINT/ACCESS_KEY/SECRET_KEY/BUCKET，凭据来自既有私有环境文件。生产 ERP 静态资源挂载固定到本次发布目录，防止旧宿主目录覆盖新镜像。最终门禁检查运行中容器而非只检查镜像，并包含真实 MinIO 上传、公网读回和临时对象删除。

SKU 修复已部署为 `sku-commerce-de51d019`：四个服务健康；113 项服务回归、最终 12 项针对性门禁（与前项重叠）、隔离 PostgreSQL 并发、商城/ERP 浏览器与真实 MinIO 上传读回均通过。公网 16 个商品的价格、库存、原 SKU 均保持不变。现有货品资料仍是生成示意数据，工程验收不能替代真实货品、真实收款和履约准备，详见本次验收记录。

### 多品类交易与交付扩展（2026-09-08，已部署并验证）

`product-types-b475af37` 已部署 Gateway、Catalog、Order、ERP，四个服务健康；保留 Stripe/物流沙盒模式。Agent、worker、scheduler 未部署。完整范围、镜像、迁移与验证边界见 [多品类验收记录](docs/phase4/releases/20260908-product-types-acceptance.md)。

| 类型 | 已接通的交易与交付流程 |
| --- | --- |
| 普通实物 | 商品/SKU、准确图片、实际库存预留、订单、ERP 出库与物流链路 |
| 食品、美妆、保健品、医疗器械 | 目的地、私有证明附件及有效期、平台审核、发布/结账复核；需要批次的商品按仓库与有效期分配 |
| 带电、液体 | 商品属性进入渠道选择和发货复核；云途使用商家获批的货物申报码，未配置则阻止 |
| 数字商品 | 私有文件与内容哈希绑定订单版本，支付确认后授权下载，无实物运费；退款撤权 |
| 订阅 | Stripe 周期 Checkout、真实账单同步、失败/恢复状态、到期停订、客户账单门户、退款撤权 |
| 定制 | 商家定义必填文本/选项，购物车区分不同要求，订单保存不可变生产要求与交期 |
| 预售 | 销售窗口、承诺交期、独立预售额度；并发额度控制，实际入库后履约，不虚增实物库存 |

ERP 商品销售配置、平台审核队列、批次入库、承运商设置与订单交付信息均已有实际页面。商品审核变更后按策略与证明摘要重新校验；公开接口不泄露证明和交付文件地址。数字/预售商品不会绕过停用 SKU，预售窗口外不可购买。买家新增提示覆盖 22 种语言；实际商品译文仍需商家提供/审核。

上传限制为指定交付/证明路径 10 MiB（加有限 multipart 开销），其他请求保留原限制。API 实际包目录为 `/srv/MAPstore`，其他三个服务为 `/srv/backend/MAPstore`；运行中容器的文件清单与健康检查均已验证。API 最终镜像为 `product-types-b475af37-api2`，Catalog 为 `product-types-b475af37-catalog2`。

迁移入口 `backend/scripts/product_types_schema_release.py apply-and-verify` / `verify` 仅使用三个独立电商管理连接，检查运行角色、表归属、RLS、唯一约束和权限。三个库已先备份再迁移；保留新增订阅、账单和批次台账，不能在存在新类型交易时直接回滚旧应用。

Order 必须配置同模式 `STRIPE_SHOP_PORTAL_CONFIGURATION`，验签回调订阅相应 `customer.subscription.*`、发票与退款事件。生产沙盒实测 USD 1 订阅首付、签名回调、授权下载、客户门户、到期停订和全额退款撤权；测试订阅已取消、私有文件已删除。周期调整产生一张 USD 0 账单，未将其计作付费续费；续费失败/恢复/乱序保护由服务集成测试覆盖。证据见 [真实沙盒记录](docs/phase4/releases/evidence/20260908-product-types/stripe-sandbox-acceptance.json)。

61 项主回归、后续针对性回归、真实 PostgreSQL 迁移/并发与商城/ERP 浏览器验证通过（批次存在重叠，不累加计数）。当前 16 个商品仍含生成示意资料，不能当作已核验商业货品。实际销售前仍须真实 SKU/图片/库存、目的国有效资料与渠道，以及正式收款、税务与物流配置；系统支持这些流程，不代表任意商品可在任意国家销售。

### ERP 右上角设置入口（2026-09-08）

右上角新增“设置”，内含“个人中心”（当前账号邮箱、角色和工作空间）与“更新”。更新通过禁用缓存读取 ERP HTML 并比较模块入口与样式资源，检查失败可重试，只有发现新版本才显示手动刷新按钮，不自动刷新未保存表单。菜单支持键盘、Esc 和点击外部关闭；弹层挂载到 body，避免顶部毛玻璃影响定位。

此设置入口已构建并部署至 ERP，静态资源固定挂载到 `/opt/map/releases/erp-settings-20260908/erp`，保留旧资源以兼容已打开的页面；默认 Compose 同步更新，仅重建 API 容器，不修改其他服务。类型检查、桌面/390px 浏览器验证通过：个人信息、菜单关闭、版本一致/发现新版/网络失败三种状态均正常。
公网 ERP HTML 与 5 个入口资源已逐字节核对，API 健康；[验证及回滚记录](docs/phase4/releases/evidence/20260908-erp-settings/verification.json)。

### ERP 完整设置页（2026-09-08）

设置入口升级为 `/erp/settings` 独立页面，分个人中心、工作空间、版本更新；分类写入 URL，支持刷新与浏览器前进后退。顶栏与侧栏不再重复展示邮箱/平台身份，个人资料卡统一展示，退出登录移入登录管理。资料与组织均来自实际会话，不提供无后端支持的编辑开关。版本卡显示真实入口构建标识，保留网络失败/重试与手动刷新，窄屏采用横向分类导航。

完整设置页已部署到 `/erp/settings`；默认 Compose 固定挂载 `/opt/map/releases/erp-settings-page-20260908/erp`，保留旧散列资源，仅重建 API 容器。构建与浏览器验证覆盖身份移入页面、分类深链/刷新/返回、更新三种状态、退出登录、390px 布局；[发布验证记录](docs/phase4/releases/evidence/20260908-erp-settings-page/verification.json)。

### SKU 基础设施补齐（2026-09-08，已部署）

新增 ERP/Catalog 原子规格重建接口：提交全部现存 SKU 的真实维度映射，核对旧版本防止覆盖并发编辑；保留 SKU ID、编码、库存、价格与图片。重复组合、漏映射、跨租户、未完成订单和预留库存均拒绝。成功后商品转草稿重新核对上架，历史订单不改写。旧 Luna 生成商品脚本禁止 apply，不再把生成规格/库存当作上货来源。

SKU 新增独立可选条码（64 字符），通过 Catalog 归属迁移补列，ERP 单 SKU 编辑和矩阵 API 支持保存。规格编辑提供品类维度模板（不预填虚构选项），矩阵扩展跳过已有组合。买家规格选项显示首维度对应缩略图，以及缺货/不存在组合提示；仍允许切换以走出稀疏组合，不自动替换成其他 SKU。

按用户授权，生产原有 16 个测试商品及其 16 个 SKU 已删除，关联的 2 条测试库存记录已清理；历史订单、退款和库存流水保留。当前公网商品目录为空，等待真实上货，不再自动补造占位商品。清理前三库备份位于 VPS `/opt/map/backups/20260908-sku-infrastructure/`。

发布 `sku-infrastructure-20260908`：Catalog/ERP 新镜像，ERP 静态文件挂载在 API，商城静态文件由 Catalog 实际提供并固定挂载；Order/Agent/worker/scheduler 不部署。生产真实 ERP→Catalog RPC 创建 6 个私有草稿 SKU 并重建为三维规格，身份、价格、条码与库存保持一致，验收草稿随后删除。详见 [SKU 基础设施验收记录](docs/phase4/releases/20260908-sku-infrastructure.md)。单次矩阵最多 100 行、最多 5 个维度，可分批扩展；品类模板只提供维度名称，不替代真实货品资料。

### Admin / ERP 商城运营边界（2026-09-08）

Admin 保留平台总览、用户、商家审核、支付通道、结算提现监管及日志/健康/审计。
六个商城运营页面（平台自营商品、分类、商城订单、平台优惠券、商城内容、品牌内容）迁至 ERP 的“商城运营”分组，对应 `/erp/commerce/{products,categories,orders,coupons,content,blog}`。
这些页面继续调用原 `/v1/platform/*` API，服务端 `require_platform_admin` 权限保持不变；ERP 菜单、命令搜索和直接路由均限制为平台管理员，商家原有租户内工作流继续使用原页面。
Admin `/admin/commerce/*` 旧地址跳至 ERP；可用 `VITE_ERP_URL` 配置 ERP 基址（含路径，开发示例 `http://localhost:5175/`）。默认同源 `/erp/`，`admin.*` 域名自动映射至 `erp.*`。不跨应用传递令牌，ERP 重新登录后保留目标页面。
商城 API 独立于完整 Admin API，以免 ERP 加载 Agent 等无关能力。此变更需构建 Admin 与 ERP 两个前端；本地构建不代表生产部署。
验证已通过：`cd webfront && npm run build --workspace @map/console`、`cd MAPstore/webfront && npm run build --workspace @map/erp`、`node MAPstore/webfront/apps/erp/src/lib/platform-commerce.contract.mjs`、`npm run verify:ecommerce-boundary --workspace @map/erp --prefix MAPstore/webfront` 及 `git diff --check`。尚未部署或完成线上浏览器验收。

### ERP 工作区去重与商城能力合并（2026-09-08）

撤销独立“商城运营”分组。商品中心保留统一 SPU/SKU/库存流程并纳入平台公共分类；删除旧自营商品简化编辑器，旧链接提示先选择自营店工作空间，不能把平台商品隐式映射到当前商家。订单中心统一店铺订单、售后、拆单补发及平台只读订单。营销运营统一活动/自动化和优惠券，店铺/平台自营券复用同一编辑器但分别调用授权接口，缓存与表单按范围隔离；平台自营券不是跨商家通用券。店铺与渠道保留入驻资料、渠道和结算，将公共公告/CMS/文章纳入平台管理员限定面板，取消独立品牌运营入口。删除独立站建站/SEO 配置页面，保留实际店铺资料能力；未删除历史业务数据、内容或后端兼容接口。

六个 `/erp/commerce/*`、旧订单/优惠券/网站路径及原 Store 页签重定向至统一工作区。平台页签对普通商家隐藏，直接访问时拒绝挂载和请求；后端授权不变。设置页增加已有工作空间切换，使用现有 switch-tenant 接口；成功后清空查询缓存并整页进入商品中心，失败保持原工作空间。Admin/ERP 以桌面端为目标。本轮类型检查、生产构建、`platform-commerce.contract.mjs` 和 `verify:ecommerce-boundary` 通过；隔离 Chrome 桌面验证六个旧入口、Store 旧订单页签跳转、优惠券范围隔离、工作空间切换失败保留会话，以及五个平台页签对商家零平台请求。复现：启动 ERP preview 于 4181，设置 `PLAYWRIGHT_MODULE` 为可用 Playwright 模块路径后运行 `npm --prefix MAPstore/webfront/apps/erp run verify:consolidation`。本轮合并变更尚未部署，将与正在进行的 ERP 客服改造协调，避免后续构建覆盖。

Admin/ERP 边界调整现已发布：`admin-erp-commerce-20260908`，默认 Compose 固定挂载两个前端，只重建 API 容器，其他服务 ID 未变。40 个非 HTML 资源逐文件 SHA-256、公网两个 HTML（扣除已确认的 Cloudflare analytics 注入）、12 个深链接、4 个健康入口和 12 个匿名鉴权检查通过。旧文件与 `compose-before.yml` 保存在 VPS 发布目录，可恢复 override 后仅重建 API 回滚。当前浏览器工具不可用，未宣称登录后的交互验收通过。证据见 `docs/phase4/releases/evidence/20260908-admin-erp-commerce/`。

### 客服会话工作台（已发布，2026-09-08）

ERP 客服从列表/弹窗改为桌面三栏接待台：会话搜索、状态/未读/我的接待/待认领队列，聊天气泡与历史分页、草稿、快捷话术、内部备注、认领/释放、优先级和关闭/重开；右侧消费真实客户与订单 DTO。前台可见期间每 5 秒轮询，不声称 WebSocket、买家在线或买家已读；已读表示当前客服已查看，并按账号持久化。发送使用请求 ID 去重，内部备注不进入买家消息或邮件；不同客服并发接待会返回冲突而不覆盖。

新增 `/v1/support/desk/tickets` 及详情/messages/read/claim/release/priority/status 接口。本店范围依订单域验证的卖家归属；平台范围需 `padm`，普通租户 owner 处理自己的买家会话不因此成为商家客服。Order brief 增加卖家、币种/总金额 DTO；仅为上下文，不执行退款或物流动作。旧买家/访客接口继续可用且过滤内部备注。

Support 专属增量迁移 `0190` 添加会话店铺/订单号/客户称呼、发送幂等键、客服已读游标，RLS 允许经过应用权限校验的买家和卖家访问对应会话，平台客服走验证后的 service context。生产只执行 `support_schema_release.py`，不执行全仓迁移链。本轮已发布至 `support-desk-20260908`：Support/Order 补丁镜像及最终 ERP 静态挂载，数据库备份恢复演练和专属增量迁移通过。38 项后端测试、2 项真实 PostgreSQL RLS/并发测试、实际 React DOM 交互、TypeScript/生产构建通过；公网 25 文件、7 深链接、4 健康与8匿名拒绝检查通过。客服生产登录双端聊天未验收，不将 DOM fixture 当作该项证据。详见 [客服生产发布记录](docs/phase4/releases/20260908-support-desk.md)。


### ERP 桌面工作区深入整理（2026-09-08）

主导航从 19 项收敛为 11 个入口，按日常经营、业务工作区、管理与分析分组。商品导入、货源采集、上架、库存校验和平台商品审核归入商品中心；采购保留供应商、采购单和批发。发货与物流统一打单、跟踪、贸易单据及低频仓配配置；报表归入经营分析，API/Webhook、数据迁移和数据资产归入系统工具。旧路径保留兼容跳转及查询参数；平台与租户范围独立，父工作区和具体页签均按权限判断。普通只读角色进入系统工具时只加载数据资产。

统一工作区页签（方向键/Home/End）、二级功能选择、页面位置、当前工作空间和可折叠桌面侧栏；搜索支持直达具体业务功能、焦点约束与关闭后返回。商品列表不再自动加载审核队列，首页优先展示真实待发货、库存、上架与运输指标，缺失/失败显示未知；渠道和数据状态收进可展开详情，首页不执行渠道同步。只针对桌面布局，不新增 Admin/ERP 手机端。

本轮类型检查、生产构建、导航/权限及边界合同、完整隔离 Chrome 交互回归通过；另检查七日图表数据表、接口失败显示未知和 1280 桌面布局。验收记录与同视口前后截图见 `docs/phase4/erp-design/README.md`。本轮已随 `support-desk-20260908` 联合发布至云端，主入口 `index-BD0hc0AS.js`，发布清单见 `docs/phase4/releases/evidence/20260908-support-desk/manifest.json`；浏览器交互为隔离环境验收，公网资源与健康检查由联合发布验证。

最终联合发布 `support-desk-20260908` 同时包含上述 ERP 去重和 11 入口桌面整理；其“尚未部署”描述为此前开发阶段记录，当前生产已更新。客服草稿按账号/工作空间/会话保存于 sessionStorage，24 小时过期；已读游标同样按当前工作空间隔离。

### Shop 买家会话（已发布，2026-09-09）

新增平台客服浮动入口、消息中心、商品与订单商家咨询，专属 `/v1/support/buyer/*` API 始终按买家本人过滤，平台权限不会扩大买家视图。店铺归属由 Catalog/Order RPC 校验；会话上下文增量存入 Support `buyer_context`。消息幂等、已读游标、历史与增量分页；买家续聊会重开已关闭会话。桌面弹窗、手机全屏，原生 dialog 焦点约束、草稿保留、失败重试、登录后返回咨询对象；不声称实时在线或买家已读。本轮已发布 `shop-support-20260909`，Support 增加 Catalog RPC 连接，Shop 静态文件同时更新于 Catalog/API。44 个后端业务场景、3 项 PostgreSQL 测试、实际 React DOM 交互与本地浏览器桌面/手机布局验证通过；公网 53 文件、5 页面、2 健康、4 匿名鉴权及真实 Support→Catalog 调用通过。数据库备份恢复演练和专属迁移通过；生产登录后双端聊天未验收。详见 [Shop 客服发布记录](docs/phase4/releases/20260909-shop-support.md)。

### ERP 营销白屏修复（2026-09-09）

营销总览的 `campaigns`/`flows`/`segments` 是数值统计，与列表接口同名。前端只将实际数组解包为列表，避免隐藏弹窗初始化时对数字调用 `.find()` 导致整个 React 树崩溃。路由内容新增错误边界，保留外层导航，异常时提供重新加载和返回首页。回归脚本 `MAPstore/webfront/scripts/verify-marketing-render.cjs` 使用真实总览字段形状检查计数、页签切换和接口失败；已发布至 `erp-marketing-fix-20260909`，只更新 ERP 静态挂载并重建 API；回归、TypeScript/生产构建及公网 25 文件、3 营销深链接、2 健康和2鉴权检查通过。详见 [营销白屏修复记录](docs/phase4/releases/20260909-erp-marketing-fix.md)。

### Admin 日志可视化（2026-09-09）

平台日志页增加时间分布、级别占比、来源排名和匹配指标；统一按时间、级别、来源和关键词筛选最近最多 1,000 条进程内样本。统计不声称覆盖持久化日志、整个时间窗口或各商城服务；进程重启仍清空。日志列表分页、长消息详情与 JSONL 导出使用同一筛选范围；打开详情或翻页暂停定时刷新，详情支持键盘关闭和焦点恢复。请求失败显示错误并将指标标为未知，保留旧快照供阅读。仅修改 Admin 桌面前端，接口和生产数据不变。

验证命令：`npm --prefix webfront run build --workspace @map/console`、`node webfront/apps/console/src/lib/logs.contract.mjs`。隔离 Chrome 组合筛选、分页、JSONL 导出、长日志键盘详情、503 与空状态及 1280 桌面验收通过。浏览器证据和发布结果见 `docs/phase4/admin-logs/README.md`；用户直接确认上线后，Admin 日志已随 `admin-logs-20260909` 发布，公网资源、日志入口、健康与匿名鉴权通过；ERP/Shop 挂载版本保持不变。

Admin 日志页发布准备（2026-09-09）：已上传 `/opt/map/releases/admin-logs-20260909` 并保存 manifest、发布/验证脚本；`logs.contract` 与 `git diff --check` 通过。用户随后直接确认“上线”，已完成生产 Admin 挂载切换和 API 重建。3 个 Admin 文件（JS/CSS SHA-256 + HTML 对照）、`/admin/logs` 深链接、2 个健康入口与匿名 `/v1/platform/logs` 拒绝检查通过；ERP/Shop 挂载保持原版本，其他服务容器 ID 未变。旧版本及 `compose-before.yml` 保留在 VPS 发布目录，证据见 `docs/phase4/releases/evidence/20260909-admin-logs/`。

### ERP account separation (2026-09-09, deployed and verified)

Deployed to the existing production server `45.207.195.102` at `/opt/map/releases/erp-accounts-20260909`. The assigned accounts are:

| Account | Scope | Login |
| --- | --- | --- |
| `3422878391@qq.com` | Self-operated store only; no platform management | ERP, existing password or email code |
| `zhaoqisheng2021@outlook.com` | Platform governance only; no store operations | Admin or ERP, email code |
| Ordinary merchant accounts | Their own merchant memberships only | ERP |

ERP verifies current identity through `/v1/auth/erp-session` before mounting operational pages. Account kinds (`platform_manager`, `self_operated`, `merchant`) are mutually exclusive. Managers have a dedicated home and fixed platform support scope; tenant ERP operations are denied except GET-only compliance evidence used for product review. Self-store accounts cannot switch to ordinary merchant stores. The reserved `platform` tenant slug cannot be claimed through public registration or tenant creation.

The authenticated internal Platform identity RPC rechecks current membership, role and disabled state, respects immediate platform-denial markers, and fails closed on outages. Legacy support retains buyer access without granting self-store operators seller access in another tenant. Legacy platform self-product/coupon/fulfillment write paths reject managers. Account/store changes clear frontend query caches; same-identity token refresh preserves the current work area. Admin supports both password and email-code login; the new manager has no generated/distributed password. Self users should refresh and sign in again to clear their old management UI session.

Production acceptance passed **69 checks** against real public entry points, covering the assigned self/manager accounts plus an existing ordinary merchant, forbidden scopes, frontend hashes/deep links, and six JSON health/readiness responses. Verification used Platform-issued short-lived sessions and revoked them afterward; no business records or customer messages were created by the checks. No verification email was sent; mailbox delivery itself was not claimed as tested.

Local acceptance: **49 backend tests**, three React DOM checks (account/bootstrap/cache isolation, support desk interaction, Admin code/password login), and ERP/Admin builds. A real rollout gate exposed `/readyz` being redirected into the ERP/Admin SPA; the prior release was restored, a minimal host-routing fix was added with four regression tests, and the full rollout passed on retry. The Support schema helper was moved to `MAPstore/services/shop_support/schema.py` with unchanged schema behavior and updated migration callers. No schema migration was required by account separation.

Production images: API `map-api:erp-accounts-20260909-r2`; ERP, Support and Catalog `map-{erp,support,catalog}:erp-accounts-20260909`. Only these four containers changed; Agent, workers, scheduler, Order and other services were verified unchanged. Prior compose/images/assets and account handover records remain available for rollback. See [delivery record](docs/phase4/releases/erp-account-separation-20260909.md) and [production evidence](docs/phase4/releases/evidence/20260909-erp-accounts/production-verification.json).
# ERP 商品中心数据一致性修复（2026-09-10，已上线）

本轮修复盘点实存数量语义、占用库存保护与快照冲突检查；手工库存及调拨支持操作号去重、不同内容复用操作号拒绝。商品基本信息与销售规则通过编辑版本检测旧表单覆盖，翻译空值明确删除。SKU 图片可暂存到保存时绑定；列表筛选清空批量选择，供应商分页遵循 100 条上限并展示错误。价格范围、SKU 有货数、低库存统计与资料完整度分别展示，复制商品入口按真实行为命名。默认列表收敛为 7 列，经营明细可展开；长 SKU 不再撑出库存表单。ERP/Catalog 镜像为 `map-{erp,catalog}:integrity-20260910`，最终 ERP 前端挂载为 `/opt/map/releases/erp-integrity-ui3-20260910/erp`；API 镜像仍为 `map-api:screens-phase1-20260909`。73 项回归与追加的 1 项调拨/SKU 选择回归、前端构建、SKU 契约、隔离浏览器测试均通过；生产真实账号核对 3 个商品/12 个 SKU、库存快照、资源哈希、图片及交互通过，验收无业务写入，临时会话已撤销。旧网页需刷新以使用操作号和盘点快照。详见[交付与回滚记录](docs/phase4/releases/erp-integrity-20260910.md)。

### 2026-09-10 商城并行实施：本地集成状态

本轮按 `docs/shop-development-plan-with-codex-prompts.md` 推进真实实现，不代表完整规划已全部验收或已上线。

- 装修：新增真实站点/页面创建、修订号草稿保存、短期预览、不可变发布历史、恢复与草稿冻结排期；ERP 为发布数据 owner，平台装修入口由 Catalog 转发授权。
- 商品治理：价格范围使用 `min_price_cents` / `max_price_cents` 服务端查询；Offer 审核增加历史、撤销原因与批量治理。
- 内容购物：Catalog 接入 `shop_blog_product_links`，内容商品关联管理路由先于内部平台通配路由注册，公开关联商品从真实目录读取。
- 订单：目的国参与待支付恢复身份，DDU/DAP 展示实际费用事实，部分退款后的收货、退货与累计数量边界纳入实现。
- 视觉：首页已使用实际生成的装饰图，来源与限制见 `docs/shop-visual-assets.md`；不将生成图冒充商品实拍。
- 验收：并行分支正在做本地整体验证，已有局部测试结果不等同于全量通过。未部署生产，未发起真实支付或退款。

本轮新增验收事实：Curie 运行 `python -m pytest backend/tests/test_storefront_publishing.py backend/tests/test_storefront_theme.py backend/tests/test_erp_storefront_client.py backend/tests/test_commerce_schema_release.py -q` 得到 `31 passed`，覆盖创建、草稿冻结/排期、条件恢复、时区、HTML frame/token、RPC 与 schema。随后在独立本地临时 PostgreSQL 库执行 `commerce_schema_release apply-and-verify --target erp`，`86` 个 owned tables 与 `86` 个 tenant-RLS tables 均通过；低权限 `erp_runtime` 为 non-super/non-bypass，draft 表的 `FORCE RLS`、policy、CRUD grants 均存在，无 context 为 `0` 行、tenant A/B 各 `1` 行、A 写 B 被拒绝、service context 为 `2` 行。该结果不是生产数据库验证。主线程的本地构建 Shopfront 对公网只读目录的浏览器验收通过 generated asset、真实目录 API、桌面/移动/RTL overflow 与 runtime 检查，证据为 `/tmp/map-shop-real-discovery`。人工审看截图确认移动/RTL 无主题错误条遮挡，但公网 theme 仍 `404`，且桌面有一张商品图降级为占位；因此该只读 QA 不代表全链路正常、本地新后端已经部署或生产验收完成。

内容商品关联补验收：文章关联替换会锁定文章行，并在删除旧关联后 flush，避免同一关联连续保存时 ORM 先 INSERT 导致唯一键冲突。关联了精确 SKU 的公开导购卡按该 SKU 的价格、库存和可售状态展示，不借用同商品其他 SKU 的最低价或库存；跨商家商品、SKU、评分和区域价/汇率定价均在 Catalog `public_catalog_scope` 内读取。本地 `shop-catalog` ASGI 入口与平台转发契约测试使用 `/tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_shop_content.py::test_blog_product_links_validate_exact_sku_and_reflect_live_stock backend/tests/test_platform_commerce_contract.py` 通过（`5 passed in 25.66s`）。该证据不替代生产 PostgreSQL RLS、生产迁移、生产目录数据或部署后验收。

Fermat 的 Offer 迁移补验收已在 loopback 隔离的用户态嵌入式 PostgreSQL 实例执行 `test_marketplace_offers_migration.py` 并得到 `4 passed`，其中包含此前跳过的 curator isolation 与 governance audit `FORCE RLS` 两项 PostgreSQL RLS 覆盖；该结果不使用生产数据库，也不代表生产 ERP RLS 已完成验证。

主线程合并回归使用 `PYTHONPATH=backend:. envpython -m pytest -q --no-cov` 覆盖 `seo_service_boundary`、storefront publishing/theme、ERP storefront client、commerce schema release、shop marketplace、marketplace offers/迁移、内容精确 SKU case 和 platform commerce contract，退出码为 `0` 且无失败。本次未传 PostgreSQL URL，保留 `2 skip`；其两项 RLS 覆盖已由 Fermat 上述独立 loopback PostgreSQL `4 passed` 完成。该合并回归是指定商城测试集合，不是全仓测试通过或生产验收声明。

Lovelace 退款安全验收：`test_refund_money_safety.py` 为 `29/29 passed`，RMA/确认收货与买家退款余额新增回归为 `2/2 passed`，shopfront typecheck 通过。测试 fixture 的 scoped ERP `get_db` override 已修复；旧 Platform 写路径明确返回 `403`，合法退款仍经 internal token 和卖家 tenant scope 的 ERP RPC 验证，未弱化门禁。退款工程范围无已知阻塞，但这不代表生产退款、真实扣款或生产余额已验收。

装修预览配置与本地浏览器收口：ERP `vite.config.ts` 为真实预览 frame 的资源请求新增窄范围 `/store/assets/` 代理，目标为 `VITE_API_TARGET`；该代理不接管 ERP、`/store/` 或设计路由。预览路由 basename 对 `/v1/frame` 使用根路径，公开 `/store/` 保持不变；schedule 顶层响应遵循契约。Galileo 已修复真实浏览器发现 registry 对象/数组崩溃、路由直达、`release_revision` 映射和自动保存并发丢失输入。真实 merchant 登录/首次创建/直达、两次保存 `PUT` 竞态后 reload 保留最终输入、两次 publish `200`、restore `200`、双页 `PUT 200/409` 后服务端恢复、iframe 实际 hero 文本 `Acceptance iframe hero`、schedule `200` 含 `restore_schedule_id` 均通过。排期仅验证保存 `2030` 时间，不表示真实时间 worker 触发；worker 发布/条件恢复仍以此前 `31 passed` 后端回归为证。

Curie 的预览 frame 安全收紧：`backend/app/security/hardening.py` 仅对成功的 `200 text/html` 预览 frame 允许嵌入，错误响应或无效 token 继续为 `DENY`；`config.py` 新增严格 origin 校验的 `STOREFRONT_PREVIEW_FRAME_ANCESTORS`，默认 `self`，跨域必须显式进入 allowlist。发布历史同时兼容 `revision` 与 `release_revision`。最后运行 `test_storefront_theme.py` 和 `test_storefront_publishing.py` 得到 `13 passed`。本轮本地临时 PostgreSQL 已安全停止，只清理本轮临时目录，验收证据保留；以上仍非生产部署或生产浏览器验收声明。

装修商品网格绑定已通过最终浏览器复验：`storefront_api.py` 原先从 Catalog DB 直接查询 PLATFORM-owned `SellerShop`，因此丢失 `shop_slug`。现通过 Platform RPC `seller_shop_by_tenant`，使用 token snapshot 的 `tenant_id`，只接受本租户 active 的 slug；tenant 不匹配返回 `502`，missing/pending 返回空结果，不作全局回退。最终 preview 的 `shop_slug=local-storefront`；iframe 实际 `GET /v1/shop/products?shop=local-storefront&limit=8&lang=zh-CN` 返回 `200`、`products: []`、`fallback: false`，没有他商家请求或 `no public shop binding`，且仅使用 Platform seed、没有 Catalog mirror。`test_storefront_theme.py` 为 `11 passed`，包括隔离库三组绑定行为；截图为 `/private/tmp/map-storefront-grid-bound.png`。ERP 与 shopfront 最终 typecheck、build 均通过。所有临时 harness、ERP dev 与临时 PostgreSQL 已停止/清理。本轮开发范围完成本地闭环，不代表 T00-T17 全部完成、生产上线或生产验收；后台隔离登录 analytics 因 SQLite 未建 `metric_specs` 有日志，这是验收环境限制，不属于已验证 storefront 路径，未被隐藏。

### 2026-09-10 第二批：商城发现发布门槛

`backend/scripts/shop_release_gate.sh` 在既有支付、物流和邮件配置门槛之外，强制执行 `backend/scripts/verify_shop_discovery_contract.py`，检查装修主题、统一商城目录和无效预览令牌的拒绝响应。检查器只发送无认证的 GET，不创建订单、不发起支付，不自动跟随重定向；空目录、显式 mock/fallback、缺失卖家身份、错误金额/币种或接口错误均不放行。

可单独执行只读检查（必须显式给出目标 origin）：

```sh
python backend/scripts/verify_shop_discovery_contract.py \
  --base-url http://127.0.0.1:8000 \
  --output /tmp/shop-discovery-gate.json
```

证据只保存状态、统计和响应摘要，不保存接口原文或认证信息。合法未配置主题可通过主题协议检查，但不意味着店铺已发布；检查器整体通过也不代替真实库存、完整交易、生产迁移及部署验收。T17 本批 `backend/tests/test_shop_discovery_contract.py` 为 `22 passed`，完整 `backend/tests/test_shop_release_gate.py` 为 `15 passed`，覆盖目录、theme、无效预览令牌的只读 fail-closed 检查及既有 release gate 集成。

### T14 决定理由完整性与审计重试收口（2026-09-11）

T14 内部售后 RPC 已补齐调用主体绑定：沿用现有 `INTERNAL_TOKEN`，ERP order client 对退款/退货决策请求生成带 `shop-erp` 服务身份、可信 ERP `tenant_id/user_id`、签发时间、随机 nonce 和 HMAC 签名的短期上下文；Order 验证 token、服务身份、请求路径、时效、签名和一次性 nonce，并拒绝 body/query 中与 claim 不一致的操作者或租户。审计主体只取可信签名 claim，body `actor_id` 仅作一致性校验；正常调用、伪造 actor/tenant、重放、过期签名、错误 service identity、跨租户均有聚焦回归。无新增 secret、字段或 migration，未部署、未真实退款。

退款/退货 Order 内部 RPC 与 ERP 桥接要求非空 `decision_reason`（去空白后
1-1000 字符），并持久化决定理由及 operation/idempotency key。ERP 使用同一稳定
操作键写入 `ErpAuditEvent`；相同决定的重试不重复退款或审计，不同理由 fail-closed。
审计写入失败返回结构化 `503`，Order 已提交的真实决定可用同一键安全重试，重试只补
缺失审计；审计不记录支付载荷。

本轮真实测试夹具返回当前 T04 严格契约的 Stripe Checkout Session：`id` 映射为
`provider_ref`、`status=open`、`payment_status=unpaid`、`mode=payment`，并使用
`https://checkout.stripe.com/c/pay/cs_test_...` URL；没有放宽 Stripe 校验，也没有
用假成功状态替代 provider 响应。T14 聚焦组最终为 `44 passed`；完整
`test_refund_money_safety.py` 最后一轮为 `29 passed, 1 failed`，唯一失败是旧错误体
断言，修正后审计故障专项单独复验 `1 passed`。未部署、未真实扣款/退款、未修改业务
实现或 migration。

### 2026-09-10 第二批：T08/T10 本地验收收口

T08 装修撤销/重做由 Galileo 完成：历史行为单测 `6/6` 通过；Playwright 实际验证增删、复制、属性、隐藏、排序和模板的 undo/redo、保存进行中的 undo 后继续输入，以及 `409` 加载服务端版本后清空历史。历史操作不倒退服务端 revision。证据为 `/tmp/map-editor-history.png`、`/tmp/map-editor-history-evidence.json`。含 T08 和排期面板的 ERP `npm run typecheck && npm run build` 退出码为 `0`。

T10 在既有发布链上增加 `GET {prefix}/pages/{pageId}/schedules` 和 `POST {prefix}/pages/{pageId}/schedules/{scheduleId}/cancel`；`prefix` 为 `/v1/erp/storefront` 或 `/v1/platform/storefront`，复用当前租户与身份权限。列表按 `status` 筛选，使用 `offset/limit` 分页（默认 50、最多 100），返回 `scheduled/executed/conflict/cancelled`、条件版本、关联恢复任务和审计说明。只有 `scheduled` 可取消；父任务与明确关联的待执行恢复任务同事务取消，已执行任务返回 `409`。主任务执行后仍可单独取消待执行恢复，取消不会回滚当前发布。旧无关联记录显示 `unlinked`，不按 revision 猜测关联。

`0196`（down revision `0195`）只为 ERP-owned `erp_storefront_publication_schedules` 增加 nullable `parent_schedule_id/cancelled_by/cancelled_at` 和 parent 索引；沿用同表的 owner/RLS/runtime grant。取消人和取消时间持久化，worker 与取消采用页面优先锁序及条件状态检查。迁移重复升级和保留旧数据已测试；downgrade 明确拒绝删除关联与审计，应用回滚须保留新增列和历史。Schema runner 在 SQLite 下使用 `ADD COLUMN`，PostgreSQL 保持 `ADD COLUMN IF NOT EXISTS`，外层继续检查缺列。

T10 后端分批验证了新排期测试 `11` 项、既有发布测试 `5` 项和 schema release `13` 项。新增覆盖真实 SQLite/ASGI 登录与租户授权、分页、父子取消事务回滚、独立会话取消/worker 竞争、真实墙钟到期发布与恢复、人工发布后的恢复冲突保护，以及旧 0193 表经 owner bootstrap 补列。最后修复 SQLite DDL 兼容后的旧表升级测试加完整 schema suite 共 `14 passed`。这批没有 PostgreSQL 并发实证，SQLite 结果不作为 PG RLS 或行锁证明。

独立 `StorefrontSchedulesPanel.tsx` 已接入编辑器，支持刷新、状态筛选、分页、取消及审计显示。Galileo 的 Playwright 实测列表 `200`（`total=10`），取消历史单项恢复任务 `200`，响应含 `cancelled_by/cancelled_at`、`published_unchanged=true`；截图 `/private/tmp/map-history-schedules-panel.png`。浏览器未覆盖新父子连带取消与已执行 `409`，对应行为由后端真实数据库测试覆盖。

本批 T08/T10/T17 为上述范围内的本地验收，未部署生产，也不代表完整 T00–T17 完成。T14 仍在正式路由挂载和售后真实契约修复中，暂不标记完成。详细范围、命令与证据见 `docs/shop-development-batch-02-20260910.md`。

### 2026-09-10 T14 商家开店准备清单（本地验收范围）

- ERP `GET /v1/erp/opening-readiness` 已正式挂载，经平台 gateway 访问；当前商家/自营租户只读聚合，不创建店铺、不计算完成率、不修改业务配置默认值。平台管理账号和无经营角色会话拒绝访问。
- 店铺身份使用 Platform RPC，商品统计使用 Catalog RPC，未配置 Catalog 服务时明确 `error`，不使用本地 fallback。`exists:false` 店铺快照无需携带 tenant_id；仅存在的店铺强制校验租户匹配。ERP 自有承运配置、发布指针及销售规则复用现有实现；缺少目的地/SKU 输入为 `unknown`，来源读取异常为 `error`，实际已查询但缺配置为 `pending`。
- “已发布售后政策”读取 ERP-owned `erp_website_sites`、`erp_website_pages` 和 `erp_storefront_page_releases`：仅当前已发布站点的 `returns` 页、有效发布指针和当前范围可见的非空富文本正文计为已核对。无政策、仅草稿、无有效正文为 `pending`；正文限定国家且未选择目的地为 `unknown`；读取故障为 `error`。
- 店铺资料页新增政策配置入口，复用正式 `/v1/erp/storefront/sites`、`/pages` 及现有装修编辑器的草稿/发布 API。用户显式创建空白草稿并填写真实政策，不生成业务条款，不增加镜像或数据库表。政策配置操作与只读清单分开，写入仍由现有 owner/admin 门禁保护。
- 边界：Shop `/policy/returns` 当前是前端 i18n 静态文案，不是租户政策数据库；Order-owned `return_requests.return_address` 是单笔 RMA 地址，不是商家默认退货地址。上述 CMS 发布检查不代表这两者已同步，不覆盖退货地址、SLA、法律审核、完整结账或生产上线；不将整项 T14 或 T00–T17 全部标为完成。
- 正式入口回归：`PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest backend/tests/test_opening_readiness.py -q --no-cov -o addopts=''`：**6 passed**。测试经平台 gateway → 正式 ERP router → owner RPC，使用隔离 SQLite 分库，覆盖商家/自营、平台管理/成员拒绝、租户隔离、空店快照、缺失上游、统计契约异常、政策真实创建/保存/发布、国家范围和读取故障。未临时 append 路由。
- ERP `npm run typecheck --workspace=@map/erp` 通过。`backend/tests/opening_readiness_playwright.cjs` 使用本地 ERP Vite → 平台 gateway → 正式服务挂载通过真实登录、指定范围读取、刷新失败隐藏旧事实、配置深链，以及政策创建/正文保存/发布 200/清单读回 ready。仅测试网络失败场景使用浏览器请求中断，无伪造 API 数据。截图：`/tmp/map-opening-readiness-mobile.png`、`/tmp/map-opening-policy-published.png`。
- 本批临时 harness、ERP dev 服务已停止，临时 SQLite 数据库已清理；无生产写入。本批未新增 PostgreSQL 专项验收，不替代此前其他范围的本地 PostgreSQL 证据。
- 验收环境限制：隔离浏览器 harness 登录后主页 analytics 请求记录了 SQLite `metric_specs` 缺表错误；该错误不属于所验清单/CMS 路径，未据此宣称整站无错误。清单与政策创建/保存/发布/读回请求由 Playwright 单独断言通过。
- T14 最终政策改动后的补验收：在 `MAPstore/webfront` 运行 `npm run typecheck --workspace=@map/erp && npm run build --workspace=@map/erp`，两项均退出 0；仅生成本地 `MAPstore/static/erp/` 构建产物，无部署。最终文件、入口和分项证据见 `docs/shop-development-batch-02-20260910.md` 的 T14 章节。
- T14 范围纠正：ERP 只有网页版，按桌面浏览器开发与验收。此前追加的手机导航、手机专用布局属于越界工作，其移动适配交付结论撤销；既有桌面业务能力和装修器中的买家商城移动预览保留。
- 历史 390px ERP 截图和移动操作检查不作为受支持产品能力或本轮完成度依据；ERP 验收以桌面浏览器为准。商城买家端仍保留移动浏览器适配。范围回撤的实际文件与桌面验证结果另行记录，不代表已部署。

### 2026-09-10 ERP 网页版边界回撤完成（本地）

已精准撤去本轮误加的 ERP 手机导航、顶栏及手机专用布局，恢复 1024px 最小宽度的桌面网页外壳；修改涉及 `Layout.tsx`、`index.css`、`ShopProfilePage.tsx` 和 `backend/tests/opening_readiness_playwright.cjs`。保留撤销重做、发布排期、开店清单、政策配置等桌面业务功能，以及装修器内的买家商城移动预览。ERP typecheck、build 和 1440px 桌面 Playwright 均退出 0；浏览器覆盖清单及政策创建、保存、发布、读回。临时服务已停止、临时数据库已清理。本轮尚未提交、推送或部署；历史 ERP 手机验收不代表支持手机版。开发规则与带提示词规划已同步此边界。

### 2026-09-10 第三批开发：店铺售后政策买家入口

新增 `/shop/:slug/policy/returns`，从店铺页进入，使用真实 `/v1/shop/storefront/pages/returns?shop=...&country=...` 读取该商家不可变发布正文，按店铺、目的地和语言隔离查询缓存。仅展示有效发布版本中的可见 rich_text 正文，不回退到平台静态政策或旧 CMS 实验内容；未发布/不可见、加载失败分别提示，失败不显示缓存旧正文，正文按文本转义。保留 `/policy/*` 平台条款的独立含义，不宣称商家政策已获法律审核。ERP 仍只有桌面网页版。第三批其余开发并行进行，验证结果在执行记录中单独登记。

第三批报价链路增量：详情、购物车和结账共用真实运费报价 hook；请求身份包含目的国、商家、准确 SKU、数量及价格复核版本，并传递取消信号。重报价期间不把旧金额当作当前报价，购物车按商家/币种组展示；结账国家同步到共享目的地，订单金额仍由服务端计算。报价身份契约测试及 Shopfront build 已通过，尚不将其称为真实浏览器乱序响应验收。

第三批政策验收状态纠正：真实浏览器运行退出 1，发现新政策正文 helper 使用 `config.body`，而实际 ERP 快照返回 `config.text`，因此当前买家正文展示尚未验收通过；已向用户报告并请求修正。6 项 helper 测试不代表真实发布链路通过。店铺入口、跨店响应隔离、未发布 404 与网络错误/重试已通过，临时服务和数据库已清理。

第三批报价最终类型检查未通过：`components/shopping.tsx:56` 新增报价展示有 3 个 `quote.data` 可能为 undefined 的类型错误。此前 Vite build 通过不替代类型检查；报价功能本批尚未完整验收。

第三批 ERP 发布差异与日志已接入真实内部 RPC、商家/平台 API 和桌面装修器：从不可变快照计算模板及模块差异，日志展示发布、恢复、排期和取消等事实，人工操作者使用真实 ID，定时执行标为系统排程。无新增迁移。ERP API 合约、类型检查和构建通过；主线程用既有 Python 3.12 虚拟环境运行 `backend/tests/test_storefront_release_diff.py`，1 项测试通过。尚未完成新日志面板的真实浏览器验收，不宣称整个 T10 完成。

第三批政策字段修复（2026-09-10）：已按真实 ERP 快照优先读取 `config.text`，兼容旧 `body`；显式空正文不会回退到旧正文。新增当前字段优先级及空值回归测试，真实浏览器复验进行中，原失败记录保留作为历史。

第三批报价修正复验：`quote.data` 类型收窄已修复，Shopfront typecheck、报价生命周期 contract 和 build 均通过。生产 hook 复用中止响应丢弃函数，结账复用重报价/币种不匹配禁提交门禁；专属测试覆盖旧请求中止后完成、新请求返回和这些门禁。此为受控响应夹具的单元契约测试，不冒充真实浏览器或承运商 API 竞态验收。

第三批政策真实浏览器复验通过：14 项全部通过、退出 0，覆盖 ERP 发布后两店准确正文与隔离、未发布、网络错误及重试显示实际正文，买家 390px 展示/整页宽度；ERP 始终按 1440px 桌面验收。23 项发布差异、排期、发布与开店清单相关后端回归均通过。政策字段失败已关闭；证据见 `docs/shop-development-batch-03-20260910.md`。均为本地隔离环境，不代表生产部署。

第三批最终验收边界：两个已报告代码错误已修复；政策 14 项真实浏览器检查、8 项 helper 测试、23 项相关后端回归，以及 Shopfront 类型检查/报价契约/构建通过。ERP 新日志面板完整浏览器旅程仍未验收，最后一次本地 harness 未在有界等待内就绪；日志接口 200 不代替两版对比/操作者/恢复的 UI 断言。临时 ERP 服务已停止并清理，本批未提交、推送或部署。

持续开发目标已启动：优先补第三批 ERP 日志真实浏览器旅程。验收脚本支持显式本地账号/Playwright 路径，等待真实保存响应后发布，并对照差异接口中的持久化操作者核验 UI；使用已经通过政策验收的隔离服务环境，不新增 ERP 手机要求。当前尚未记录此次日志验收通过。

持续目标新增真实验收结果：ERP 两版发布及内容差异展示已通过浏览器断言；日志操作者断言失败，根因是发布后只刷新工作区/版本列表，未刷新首次读取为空的 publication-log 缓存。已报告并请求修复，不能将日志功能视为完整验收。报价新增 DOM 测试尚因 Node 24 navigator 夹具兼容问题未进入 hook，未冒充通过。

持续目标 T09 集合绑定增量：装修 collection 先通过当前商家的真实分类接口验证 category_id，再将其映射为商品查询 category。类目缺失/不属于当前店铺时不再退回全店商品；数量限制 1..48，分类/商品请求失败与空目录分别显示。使用无 mock 回退的 storefront 专属 hooks，普通 grid 仍可展示全店商品。绑定契约、Shopfront 类型检查和生产构建通过；未做该集合新增行为的真实浏览器验收，不以构建通过替代 UI 证据。

持续目标 T16 商家内容橱窗：新增 `/shop/:slug/journal` 及文章详情路由，从店铺进入真实已发布文章列表，支持服务端分页。列表、正文和关联商品请求均显式携带商家作用域；同名文章依商家隔离，不回退平台默认文章。文章正文按文本呈现，关联商品沿用准确卖家/SKU 链接。平台 `/journal` 路径保持不变；新能力的类型/行为及真实浏览器验收结果另行记录，不宣称整项 T16 完成。

T16 内容橱窗本地验证：4 项路由/分页 helper 测试、Shopfront typecheck 和 build 均通过，构建生成独立 ShopJournalPage chunk；真实服务浏览器验证仍在执行，详见 `docs/shop-development-batch-04-20260910.md`。

T16 真实浏览器验收：17 项通过、1 项失败。两店同名文章隔离、12+2 分页、准确商家/SKU 链接、draft 404、列表/详情断网重试通过；关联商品货架断网时静默消失，无错误提示和重试，该缺陷尚未修复，因此未宣称完整验收。临时服务及数据库已清理，证据见第四批记录。

T09 集合真实浏览器首项断言未通过，后续场景未执行。失败分析发现脚本假定限量 1 时一定显示 Product One，而真实 API 默认为创建时间倒序及 ID 次序；请求虽携带准确 shop/category/limit 且返回 200，但未捕获正文，不能据此断言产品正确或错误。验收仍未通过，临时服务已清理。

恢复持续目标后的日志修复：发布和恢复完成时同步失效当前页面 publication-log 查询，创建及取消排期也刷新同一页面的日志缓存；避免已发布成功却继续显示初次加载时的空日志。正在重跑真实桌面 ERP 旅程，结果另行记录。

恢复目标后验收收口：ERP 发布日志缓存问题已修复，真实桌面 Playwright 10 项断言通过（两次发布、持久化差异、真实操作者、恢复日志和真实 API），ERP typecheck/build 通过。商家关联商品货架新增加载、错误、重试及请求隔离，商家内容真实浏览器 18 项全部通过，Shopfront typecheck 通过。相关临时服务/数据库均已清理；证据详见第三、四批记录，不代表生产部署或全部规划已完成。

报价 DOM 生命周期补验通过：Node 24 测试夹具已修正，实际 React Query hook/DOM 探针下 12 项断言通过，覆盖目的国/SKU/数量变化、取消及旧响应晚到、重报价隐藏旧金额与禁提交、币种不匹配禁提交。使用受控异步报价夹具，不宣称真实承运商 API 或完整结账页浏览器验收。

T09 集合真实验收已收口：修正测试对固定商品排序的假设后，真实响应与 DOM 一致，准确店铺/类目、limit=1、空/失效类目、第二商家和断网无旧商品均通过。继续对齐实际模块字段：主视觉渲染 image_url/subtitle/cta_url，富文本使用 text，网格尊重 columns；买家布局查询携带目的地/语言并对非 404 失败提供重试，不静默展示旧布局。图片仅使用已配置的真实资源，不伪造商品图片。新渲染增量正在验收。

T08 属性编辑增量：已注册字段显示中文名和帮助说明，正文改用多行 textarea，字数与数量范围说明同步真实 schema，图片/跳转输入保留 http(s) 与站内相对路径支持；不改变提交 payload、自动保存、撤销重做或 ERP 桌面边界。字段元数据契约、6 项历史测试、ERP typecheck/build 通过。对应的已有浏览器脚本正同步 textarea 定位，不将字段契约冒充浏览器交互证据。

模块真实浏览器已通过 25 项：已发布图片真正加载、subtitle/text、CTA 内部导航、US/CN 可见性和买家 1440px/390px 页面宽度，截图已查看。当前空商品环境未覆盖非空三列网格，已安排真实隔离商品补验，不把配置保存当作列布局通过。证据见第五批记录。

T15 事件数据最小化增量：现有 legacy sender 不再发送网址查询串/片段或 referrer 凭据，meta 使用现有允许列表并排除自由搜索文本，归因扩展不能覆盖 event/session/path/meta。保留既有事件与服务端事实边界，不启用缺少同意来源的可选 v1 分析，不将此称为完整法律合规或完整 T15 交付。

装修模块补验收口：31 项真实浏览器检查全部通过，包含真实 API 的 4 张隔离 TEST 商品卡、桌面 computed 三列/第四张换行、手机两列无溢出、US/CN 可见性、图片/CTA与独立空商家。临时服务和数据库已清理。T15 数据最小化 4 项载荷测试与 Shopfront typecheck 通过，不代表完整经营指标上线。

T03/T08 生图素材接入：通过内置 imagegen 实际生成“匠心包装”装饰插画，保留 PNG 原稿并优化为 JPEG；与现有“环球探索”一起接入 ERP 主视觉素材选择。缩略图随 ERP bundle 提供，买家素材随 Shopfront 提供，不依赖 Codex 本机路径。点击只更新当前草稿，复用自动保存/撤销重做，不自动发布；明确标注 AI 插画、非商品实拍。来源、提示词和验收记录见素材台账。

2026-09-11 T08 草稿可靠性纵切：装修器保留既有历史/自动保存/409 冲突保护，并新增按页面隔离的本地脏草稿恢复。刷新后明确提供“保留本地编辑”或“加载服务端版本”，未知模块在预设应用及右侧操作中保留原配置并禁止修改/删除。ERP typecheck 与专属状态夹具测试通过（2/2）；自包含真实 harness 启动隔离 SQLite、真实 ERP API `18208` 与 Vite `15208`，Chrome Playwright 最终 `9` 项通过并清理服务，覆盖真实 GET/PUT、恢复选择、409 不覆盖、未知模块 fail-closed/保留、桌面 ERP 与买家移动预览；预期 `404/422/409` 单独记录，无未预期 runtime/console 错误。证据 `/private/tmp/map-t08-draft-reliability-final-20260911.json`，详见 `MAPstore/webfront/apps/erp/src/storefront/T08-DRAFT-RELIABILITY-STAGE-REPORT-20260911.md`。

T17 本地前端回归统一入口：在 `MAPstore/webfront` 执行 `npm run verify:shop-development`，依次运行已交付的 10 组单元/契约检查、两应用类型检查与构建，失败即停止；要求 Node 22.6+。可显式使用 `-- --scope unit|typecheck|build --output /absolute/new-report.json`，报告保留所选范围、退出码和未执行项目，输出文件必须不存在。该入口明确不包含真实服务浏览器、后端回归或生产验收，不替代发布门禁。

素材库真实验收通过 12 项：两张 ERP 缩略图、实际保存、撤销/重做/重载、无自动发布、手动发布及买家 1440px/390px 新图加载无溢出。临时服务和数据库已清理。经营漏斗新代码当前测试失败（erp_internal_api 缺少 platform_client 导入），已报告，未宣称交付完成。

统一前端回归入口已实际执行：14/14 组通过（10 组单元/契约、两应用 typecheck 和 build），报告 `/tmp/map-shop-frontend-regression-20260910-b07.json`。这不覆盖后端，不能替代或掩盖当前经营漏斗接口缺导入的失败。

T15 漏斗导入缺陷已修复，2 项原定向测试、前端契约和 ERP typecheck 通过。新增基于真实隔离 Order/退款回执模型的 UTC 半开窗口、币种、测试订单排除、商家作为其他店买家时的隔离和客户端伪支付事件不计 GMV 回归；这些是测试数据，不代表真实付款。真实浏览器经营面板仍在验收。

T15 导入修复后的合并后端回归 6 项通过，覆盖 1/7/30/90 天 UTC 起含止不含、多币种、测试订单/跨店排除、退款确认窗口及客户端事件不参与 GMV。接口由认证租户限定；浏览/加购等旧平台事件缺少商家归属时返回 count:null，不伪装零或平台总数。完整商家流量漏斗仍未交付；真实浏览器面板验收进行中。

T15 真实浏览器 13 项通过、1 项失败：商家隔离、多币种、订单/退款事实与窗口正确；断网刷新后仍显示旧金额，且与“未显示缓存”提示矛盾，尚未修复，不能宣称面板完整验收。证据和环境边界已记录在第七批文档。

T15 漏斗失败状态修复：仅在当前请求成功且不处于刷新中时显示金额、阶段和来源；失败或刷新期间不继续展示旧缓存，并提供显式刷新/重试。该修复仅针对新增商家经营漏斗区，不宣称已修复统计页所有旧接口。真实浏览器复验进行中。

统一前端回归新增商家漏斗 UI 契约组，默认共 15 组；真实漏斗浏览器与后端测试仍是独立证据。商家浏览/加购采集规则已向业务方征询，未确定前不启用可选分析，也不使用平台总量冒充商家数据。

### 2026-09-10 商家漏斗复验与分析同意决策

商家经营漏斗在刷新和请求失败时隐藏旧数据，并提供重试。隔离真实服务 Playwright 复验 16 项通过，涵盖商家隔离、多币种、失败态及重试恢复；本地统一前端回归 15/15 组通过。这些结果不代表生产环境验收。

买家分析采用明确主动同意、可随时撤回的规则，不影响浏览、购物车和下单。正在实现服务端持久化同意凭据与 Shopfront 偏好入口；在端到端验收完成前，不将浏览/加购漏斗标记为已交付，也不使用平台总量替代商家数据。ERP 仍仅支持桌面浏览器。

第八批进度补充：Shopfront 已写入分析偏好入口、服务端状态桥接和采集门控；新增真实服务验收 harness 与 Playwright 脚本。前端 consent 契约断言已通过，但 Node 环境创建 BroadcastChannel 导致测试进程不退出，后续检查尚未完成，已报告并等待修复确认。真实服务同意闭环尚未验收，不能视为可选分析已交付。

分析同意凭据表 `shop_analytics_consent_receipts` 已登记为 Order 数据库归属，新增迁移 `0197` 依赖 `0196`。凭据迁移不支持删除数据式降级，以保留撤回记录；这不代表迁移已部署或端到端验收完成。

分析同意初轮浏览器结果：当前 Shopfront 源码构建通过；默认不采集相关 3 项检查通过，同源授权 POST 返回 200。完整验收因脚本读取 Origin 的方式错误中止，需要改用 Playwright `request.allHeaders()` 后复验；该修正已向用户报告请求确认，不能据初轮结果宣称撤回和跨标签闭环通过。

同意边界测试新增 `backend/tests/test_shop_analytics_consent_boundaries.py`，覆盖缺失/伪造 Origin、伪造转发头不授予同意、未知 Cookie 不允许 legacy 或客户端 consent 绕过，以及拒绝时 Secure/HttpOnly/SameSite 属性；测试结果以执行记录为准。

用户已明确批准修复并继续验收：恢复 Node 浏览器环境守卫修正，以及 Origin 验收脚本修正和真实服务复验。此前新增的服务端同意与安全边界测试共 11 项通过；完整浏览器闭环仍以本轮实际结果为准。

分析同意 Node 环境守卫已修复，consent/v1 契约、最小化 4 项、Shopfront 类型检查及构建均以退出码 0 完成。真实浏览器确认授权 Cookie 实际送达且 HttpOnly/SameSite=Strict；验收脚本的请求 Origin 与响应 Set-Cookie 均使用 Playwright allHeaders 读取，避免安全头被简化接口省略造成误报。完整闭环正在复验。

完整浏览器复验仍未通过：同意 Cookie 和 receipt 相关前 6 项通过，但已同意买家整页导航的 page_view 在异步同意状态加载前被门控丢弃，状态确认后未重发，第 7 项失败。已报告并请求仅补记确认同意后的当前页面一次，不追溯历史；撤回及跨标签完整验收尚未完成。

用户已批准修复同意状态异步加载导致的当前页浏览漏记：仅在服务端确认 granted 后记录当前页面一次，不补采同意前历史，不因重渲染重复计数。正在修复并准备重跑真实服务闭环。

当前页同意加载修复后，真实隔离服务经 Vite → Platform gateway 的 Playwright 同意闭环 16/16 项通过，覆盖真实事件落库、跨标签撤回、旧凭据拒绝、跨源拒绝和失败关闭。新增商城手机浏览器专项 `backend/tests/shop_analytics_consent_mobile_playwright.cjs`，不扩展 ERP 手机支持；完整结果见第八批记录。

第八批买家分析同意闭环已完成本地验收：桌面真实服务 Playwright 16/16、商城手机视口 7/7、后端同意与边界 11 项通过，相关前端契约、类型检查和构建通过。记录见 `docs/shop-development-batch-08-20260910.md`。这不表示生产上线或 T15 全部完成，商家浏览/加购数据归属与聚合仍需独立交付。

### 第九批商家行为归属（开发中）

继续实现 product_view/add_to_cart 从买家主动同意、真实商品行为到服务端商家归属及 ERP 聚合的闭环。客户端不具备商家归属权威；历史无归属事件不猜测回填，浏览器事件不参与 GMV/退款。实施、分工、验收标准见 `docs/shop-development-batch-09-20260910.md`，当前尚未验收。

第九批前端已接入版本化商品浏览/加购事件、顶层商品与 SKU、独立动作幂等键，以及异步确认同意后的当前商品门控；相关前端契约、类型检查和构建通过。服务端归属及真实商家聚合仍在实施，不将前端通过标为整个 T15 完成。

第九批后端实施后定向验收发现商家漏斗缺少 `set_tenant_context` 导入：1 项通过、7 项因 NameError 失败。已请求修复确认；商家归属统计与 PostgreSQL 隔离尚未验收通过，不可据已写代码标记完成。

用户已批准补齐第九批缺失导入并继续验收。复验脚本预读发现 API 地址前缀、商品事件等待条件、撤回前打开偏好面板三处问题，已请求一并修正，尚未作为通过证据。

新增 `test_merchant_attribution_migration.py`，在隔离 PostgreSQL 直接执行 0198 升级并检查重复执行、归属索引和历史未归属事件保持 NULL。测试不连接生产；结果见第九批执行记录。

第九批缺失导入修复后，定向后端测试 9 项通过、无失败/跳过，包含真实 PostgreSQL 普通角色强制 RLS；额外 0198 迁移测试 1 项通过，确认历史未归属事件不回填。浏览器商家闭环仍待脚本修正及实际复验，未上线。

用户已确认第九批三处验收脚本修复：行为 API 使用商城 origin 下的 /v1 路径、准确等待 product_view 而非 page_view、撤回前重开分析偏好面板。保留断言，恢复真实服务浏览器验收。

第九批三处已批准脚本问题修复后，真实浏览器前 17 项通过：商品浏览/加购落库与商家计数、跨店隔离、伪造归属无效、幂等与无效商品排除均通过。第 18 项将缺失商品字段错误构造成 null，而接口 product_id 为默认空字符串的非空类型，完整脚本因此未通过；已请求区分缺失字段与非法类型后复验。撤回及 ERP 页面末尾验收尚未执行。

用户已批准修正缺失字段用例：不提供 product_id 时验证 204 且无事件；另以独立用例验证 null 返回 422 且无事件。重新运行完整真实浏览器验收，不改变产品校验。

真实商家行为验收按实际 UI 流程关闭加购后打开的购物车抽屉，再操作分析偏好；不使用 force 点击穿透模态遮罩。缺失字段与 null 两项边界已通过，完整脚本继续复验。

第九批商家浏览/加购真实归属与 ERP 聚合闭环已本地验收：真实服务 Playwright 21/21 项通过，后端 9 项（含 PostgreSQL RLS）及迁移 1 项通过，前端契约/类型检查/构建通过。详见 `docs/shop-development-batch-09-20260910.md`。商家行为以服务端 Catalog/Platform 权威确认，不接受客户端归属覆盖，旧无归属事件不猜测回填。此结果不等于全部 T15 完成或生产上线。

### 第十批结账行为归属（开发中）

正在补齐 begin_checkout 的真实商品集合归属，以及 payment_redirect 的订单服务专用短期凭据校验。浏览器事件只用于行为计数，不作为付款/退款或 GMV 事实；实现及验收边界见 `docs/shop-development-batch-10-20260910.md`，当前尚未验收。

第十批前端子任务已实现并通过相关契约、类型检查和构建：当前真实结账分组+同意就绪后发送开始结账；跳转行为使用实际 Order id 与专用短期令牌，缺凭据不采集、不阻断支付导航。后端与真实浏览器验证尚未完成。

第十批后端非 RLS 定向 9 项通过；临时 PostgreSQL 恢复后，新阶段 RLS 专项 1 项通过。跳转凭据绑定订单、商家、用途和服务端幂等键，TTL 300 秒，前端正在补齐最终绑定键对接。真实浏览器及外部支付边界尚未完成验收，服务层测试不冒充真实下单或付款。

第十批前端已完成后端专用凭据与绑定幂等键的最终对接，相关契约、类型检查、构建通过。仍等待真实服务浏览器证据，不能以此宣称已完成外部支付验收。

第十批验收暂未通过：统一前端回归在报价 DOM 生命周期测试因 Node/JSDOM BroadcastChannel 残留句柄超时，仅 6/15 组完成；真实结账脚本跳到 /cart 后找不到原购物车抽屉的分组链接，止于首项。已请求修正 window 自身 BroadcastChannel 来源与脚本实际链接流程，未将超时视作通过。

用户批准后已修复第十批两处验收问题：分析同步只使用浏览器 window.BroadcastChannel，避免 Node/JSDOM 句柄；真实结账验收直接点击已打开购物车抽屉中的分组链接。该阶段的“重新执行中”记录已被 2026-09-12 最终收口证据取代：统一前端 v10 `67/67`、后端 v5 `298/298`，T00-T17 本地 C/S 已全部收口。

统一前端回归修复后 15/15 组通过。真实 DOM 定位进一步确认抽屉“结算这一组”为 button 而非 a 链接；同一已授权脚本定位修正改为点击实际按钮，并从真实跳转 URL 校验 group，不猜测分组键。

第十批本轮统一前端回归 15/15 组通过。开始结账真实浏览器前 7 项通过，但幂等校验尚未通过：同键变更合法商品集合仍返回 204，未按约定返回 409；已向用户请求修复商品/变体集合的幂等绑定，未放宽验收断言。

用户已批准继续修复上述幂等问题。后端绑定准确商品/变体集合，真实服务验收分别检查同店合法变更返回 409、混店请求不采集；修复和复验进行中，尚不计为本批完成。ERP 验收仅覆盖桌面网页版。

第十批幂等修复已落盘：经校验并规范化的 product_ids 与 checkout_items 商品/变体集合参与事件指纹；同键合法集合变化返回 409。后端定向 9 项通过，前端相关契约、类型检查及构建通过。真实服务 Playwright 前 9 项通过，包括合法商品集合冲突和订单凭据仅计一次；第 10 项脚本误用登录响应不存在的顶层 tenant_id，与事件 seller 比较后失败。数据库定向检查确认该事件归属、版本、同意字段符合预期，meta 不含 analytics_redirect_token 字段；这不代替整套隐私验收。等待修正脚本使用已认证漏斗返回的 tenant_id 后继续检查，当前本批仍未完成，未宣称真实支付提供方验收通过。

用户确认后已修正第十批脚本：使用认证漏斗 afterRedirectA.tenant_id 校验事件归属，保留版本、同意及令牌不落库断言。正在重新签发隔离测试凭据并复验。

商家 tenant_id 来源修正后的真实 Playwright 复验前 12 项通过，包括事件归属、令牌字段不落库、伪造和订单不匹配请求排除。第 13 项过期凭据检查失败：隔离过期 proof 与之前已成功记录的有效 proof 共用订单及幂等键，脚本却要求该键无事件行，属于用例前置条件冲突。尚未修改该新增问题；建议过期用例在有效 proof 首次提交前执行，保留 204、无事件行及漏斗计数不变全部断言。日志 `/tmp/map-merchant-checkout-tenant-fix.log`。后续撤回及 ERP 页面检查尚未完成。

继续开发时已修正过期凭据验收顺序：先断言幂等键不存在，再提交过期凭据并检查204、无事件行及漏斗计数不变，最后才提交有效凭据。保留全部验收门槛，等待本轮真实复验结果。

过期凭据顺序修正后真实验收前15项通过（含撤回同意）；ERP末项发现同一已授权tenant_id来源错误的第二处引用，已同步使用afterRedirectA.tenant_id，继续复验。

### 第十批本轮本地验收结果

结账分析真实服务 Playwright 完整脚本退出 0，16/16 项通过：同意门控、商家归属、幂等冲突、过期/伪造/订单不匹配/缺失凭据拒绝、撤回不采集及桌面 ERP 聚合展示。修正了过期用例前置顺序和两处认证商家 ID 来源，未降低断言。证据 `/tmp/map-merchant-checkout-acceptance/evidence.json`，日志 `/tmp/map-merchant-checkout-final.log`，截图 `/tmp/map-merchant-checkout-acceptance/merchant-a-checkout-stages.png` 已查看。支付 proof 来自隔离测试订单，不代表真实创建支付会话、外部支付跳转或支付成功；本结果不表示整个 T15 或开发规划完成。

统一前端回归新增 analytics-v1、analytics-consent、track、page-view-tracker、pending-checkout 五个已有契约，保留原 15 组，现 `npm run verify:shop-development` 为 20/20 组通过、退出 0。该命令只证明本地契约、类型检查和构建，不替代真实服务或生产验证。剩余计划证据矩阵见 `docs/shop-development-remaining-20260910.md`；该矩阵仅基于明确列出的执行记录，不以批次数推算完成百分比。本轮未提交、推送或部署。

### 第十一批开发进行中

按计划推进 T04 生产演示数据隔离与 T10 PostgreSQL 排期并发验收，Terra 两条独立写集并行实施；细节见 docs/shop-development-batch-11-20260910.md。剩余能力矩阵补入此前未纳入的第01批证据，避免重复建设。当前尚未宣称本批验证通过。

第十一批阶段记录：现有Shopfront生产mock守卫无需重复实现，Terra正在补生产误配置契约；首轮被既有临时SSR bundle的React解析失败阻断，尚不计通过。主代理首页基线截图尝试等待networkidle超时，未取得截图，未据此判定页面失败或基线完成。

T04 定向契约已实际通过：修正既有临时SSR构建的依赖解析后，验证生产态即使VITE_USE_MOCK=1，商品网络失败仍抛错且mockState不激活；HTTP拒绝、空目录、购物车核验、订单及主题错误边界保持真实。该证据使用隔离fetch故障注入，只证明前端契约，不冒充真实服务验收。统一runner正在接入此项。

第十一批统一前端回归已完成：`npm run verify:shop-development -- --output /tmp/map-shop-frontend-regression-b11.json` 退出0、21/21组通过，新增data-boundary-contract。PostgreSQL排期并发尚在进行，不由前端结果代替。

2026-09-11 PostgreSQL已通过主代理本机路径恢复，排期测试实际运行2项失败：新增fixture在退出会话时rollback使ORM实体过期，随后会话外读取引发DetachedInstanceError。不是连接阻塞，也不能宣称并发验收通过；修复建议为会话内提取标量快照，保留rollback和断言。其他Shopfront/ERP状态开发仍并行推进。

第十一批状态UI已落盘：Shopfront商家目录禁用隐式重试并标注aria-busy；桌面ERP开店准备清单新增具名重试、请求中操作禁用和失败后旧事实标记。现有源码契约分别3项及ERP契约通过，但只验证源码结构，实际渲染/交互行为测试正在补充，不据此宣称真实浏览器验收通过。

本轮新增状态UI后，ERP与Shopfront均运行typecheck退出0。新增真实组件交互测试由两条Terra工作线分别负责，源码契约通过不替代交互测试；PostgreSQL测试生命周期缺陷仍保留失败记录，未降低断言。

第十一批界面交互补验完成：`node --test src/pages/MerchantsPage.behavior.test.mjs` 3个行为子测试通过，验证拒绝后手动重试、无结果清除查询与页码、请求状态及链接/焦点；`OpeningReadinessChecklist.behavior.test.mjs` 1项通过，真实组件请求序列1→2→2→3→3，挂起期间重复操作新增请求0，并覆盖失败旧事实与重试恢复。两端typecheck退出0。上述为真实ReactQuery/Router/JSDOM组件配合隔离API故障注入，不是实际后端或Playwright整旅程；运行有Vite WebSocket EPERM警告，测试断言仍实际执行通过。PostgreSQL排期2项仍因测试会话生命周期问题失败，本批未整体验收完成。没有新提交、推送或部署。

### 第十二批四线并行开发

用户授权商城视觉页面、发现与供给治理、交易售后、ERP装修运营四条Terra工作线同步推进，主代理负责共享文件/接口协调及分层验收。分工和证据规则见 docs/shop-development-batch-12-20260911.md；当前正在实施，不能按已启动任务数计算完成率。无新增提交、推送、部署、真实扣款或外发消息授权。

第十二批续派：完成阶段工作的Terra已继续进入类目持久化映射、视觉Playwright验收、ERP排期待办真实旅程、订单API级集成测试、统一回归接入及Offer费用口径组件，分别限定写集避免覆盖。主代理接管交易页面与既有/orders路由整合；当前新增TransactionPages未接线且有TS兼容错误，不计作买家交易交付。新增Offer价格口径后端4项通过、履约读模型3项通过、ERP排期PG与待办定向测试通过均为各自范围证据，不替代本批整体验收。

用户已明确允许修复并复验三处阶段阻塞：TransactionPages的replaceAll兼容性、订单API测试的登录邮箱夹具、ERP排期待办脚本漏await断言。分别交由原Terra实施者集中修正，保持原有安全与隔离断言；视觉服务恢复及Offer组件实际接入并行，不由这些测试问题阻塞。当前尚未收到本轮通过结果。

主代理正在把Order新增fulfillment_summary接入既有订单详情包裹区，保留原支付、退款、退货、确认收货与追踪功能，不用孤立TransactionPages替换现有路由。共享类型与本地化由Dirac单一写者同步；最终集成类型检查尚未运行。

退款摘要前端已接入既有 Shopfront OrderDetailPage：共享类型对应 `refund_summary` 的 currency、request（status/requested_cents/full_order_request）和 provider_verified（receipt_count/cumulative_refunded_cents）；展示层不把申请金额当已退金额，无成功回执不显示 provider 成功，币种不一致时 fail-closed。原退款、支付、退货动作及路由保留，TransactionPages 未替代原页。实现文件为 `src/api/types.ts`、中英文 i18n、`src/pages/shop.tsx`、`src/components/RefundSummaryPanel.tsx` 及其行为测试。

授权修复阶段：交易页replaceAll兼容问题已修复，Shopfront typecheck通过；订单API测试越过邮箱验证后，暴露新增夹具误读User.tenant_id（模型无此字段），当前3失败未到API断言，保留待修状态。履约汇总共享类型与中英文文案已补齐；Offer实际展示组件写集已明确给Dirac继续接线，不把类型声明算页面完成。

Offer费用口径已接入实际ProductOffers组件：商品价单列，shipping/tax未知保持null并显示待报价，旧响应不推断到手价。实际ProductOffers新旧响应渲染在内5个组件子测试通过，Shopfront typecheck通过；保留Router SSR警告，仍非真实服务浏览器证据。平台类目0199已登记Catalog ownership，API与SQLite迁移2项通过，真实PG RLS专项继续补验。

本轮全量前端回归保留失败：26组中前12组通过，第13组quotation-dom-lifecycle断言当前报价应为333但读到undefined；退出1，后13组未执行。证据/tmp/map-shop-frontend-regression-b12.json，不把定向typecheck或Offer渲染通过冒充本轮全量通过。已安排独立诊断，未放松或跳过失败断言。

视觉脚本首轮20项通过，证据/tmp/map-shopfront-visual-acceptance/evidence.json；来源为真实隔离SQLite服务而非商业库存，全局目录无Offer故只能证明空态。加购首轮只验证实际点击后控件可用，尚不足证明购物车写入，已要求加强实际商品/数量断言，不扩大通过结论。ERP漏await已修，但证据目录缺失导致ENOENT，未得完整通过证据。报价DOM独立原断言复现通过，整轮失败仍保留；已安排修复既有有界等待时序，不改金额或按钮禁用门槛。

用户确认允许继续修复订单API夹具租户来源和ERP验收证据目录创建。原实施者已续跑各自修复与验收，保持身份隔离和真实排期取消断言；本项批准不涉及提交、部署或真实支付。

本轮前端全量复验已26/26组通过、退出0，证据/tmp/map-shop-frontend-regression-b12-retry.json；原b12失败报告保留。报价测试改有界act等待，不放松金额/ready/禁用断言。0199真实PG RLS专项1失败1通过，发现其他租户可插入自身tenant_id的伪映射；该迁移不予放行，不能以API403或FORCE RLS已启用替代完整写隔离。订单夹具与ERP证据目录已获用户批准继续修复复验。

订单API夹具租户来源已改为真实TenantMember关系，3项认证API测试通过：列表/详情履约汇总、部分与全部送达、其他买家404；退款金额仅订单本地字段，不声称providerreceipt已投影。ERP证据补丁冲突已定位为环境变量输出路径与默认路径不同，不是外部改动；继续同一获授权的目录创建修复。

主代理已查看手机商品详情及桌面店铺截图，首轮截图中分析偏好浮层遮挡商品信息，已要求通过真实UI拒绝后补全貌截图并保留原图；首次20项不能等同视觉定稿。订单API3项通过后，交易线继续补只读provider退款回执摘要，不能以订单本地退款字段冒充provider确认。

商城第二轮真实Playwright强化验收退出0、24/24通过：真实拒绝分析写入成功后浏览/加购可用，抽屉商品身份与数量1及mapshop_cart持久化一致。证据/tmp/map-shopfront-visual-acceptance-declined-20260911/evidence.json，首轮保留/tmp/map-shopfront-visual-acceptance-first-pass-20260911。主代理已查看拒绝后手机商品详情截图；测试商品无真实图属于明确缺图状态，不能替代商业图片和全站视觉定稿。

用户已确认允许修复0199平台类目映射的数据库写隔离。Catalog工作线扩展至独立RLS写策略及身份校验后的受控API写上下文，并重跑真实PostgreSQL和API边界；通过前迁移继续禁止放行，无生产部署授权。

ERP独立验收已越过证据目录问题并生成结果，A租户前5项事实断言记录成功，但B隔离/取消刷新/截图未到达，尚未通过；真实harness8297与Vite5297保持运行以定位失败，禁止以5项部分结果报完整验收。退款回执新测试夹具错误插入pending receipt被数据库约束拒绝，实际模型只允许succeeded，当前未通过且未放松约束。

0199写权限修复本地复验通过：主代理执行真实loopback PostgreSQL及API定向命令，test_platform_category_mappings_postgres.py + test_platform_category_mappings.py 共4 passed，退出0（197条依赖/弃用警告）。新增映射表专用角色读写策略，普通Catalog角色无DML，平台接口验证后使用专用写角色；拆库bootstrap/角色配置同步。该结果仅本地安全回归，不等于已部署；新runtime角色配置需随迁移准备一起审查。

ERP失败已精确定位：脚本未展开卡片的“来源事实”details就等待其中ISO时间可见，Playwright超时；真实API时间正确，不能归因于服务错误。修法为先通过真实summary控件展开再保留时间断言，B隔离和取消刷新仍待执行。退款摘要新增测试仍因pending receipt夹具违反succeeded-only约束待修，必须用pending RefundRequest表达未确认，不改变回执约束。

用户已批准修正ERP折叠来源事实的真实UI操作，以及退款测试使用合法pending RefundRequest替代非法pending receipt。两条原工作线已续派复验，保持隔离、取消刷新、provider确认与币种过滤断言，不修改业务约束。

主代理补跑schema发布边界与Offer回归：test_commerce_schema_release.py + test_marketplace_offers.py，17 passed，退出0，459条依赖/弃用警告。该结果不替代ERP真实旅程或退款摘要API复验，两条已授权修复仍在进行。

退款摘要API3项通过，数据库回执约束为succeeded且provider_verified_at非空；实际provider验证仍依赖Order受控写路径，不把时间戳本身当外部验证。现有API按order_id过滤/分组保证摘要只接收本单回执。ERP脚本已修折叠操作，但复用非空测试数据无法从创建流程重放；主代理已明确允许只重建该线自有临时验收环境，保留失败证据并从头复验，不触碰其他服务或生产数据。

退款摘要前端接线工作线返回模型使用额度上限，未交付接线结果，不能计为完成；未购买额度或切换模型。已启动的ERP真实验收与主代理退款安全回归继续，最终分别按实际结果记录。

主代理退款金额安全与履约聚合回归完成：test_refund_money_safety.py + test_transaction_status.py 共32 passed，退出0，2943条既有依赖/弃用/pytest标记警告，耗时111.75秒。它是本地隔离回归，不表示真实provider扣退款或退款摘要前端接线通过。

用户已指定切换Luna并行，四条工作线已建立：首页、平台类目维护界面、订单退款摘要接线、ERP真实验收。已关闭完成/额度耗尽的旧代理释放名额，保留代码与证据；具体写集与交接见docs/shop-development-luna-handoff-20260911.md。当前是工作交接与实施状态，不是新增交付通过声明。

Luna交接阶段结果：ERP排期待办真实Playwright使用全新隔离数据11项通过，证据/private/tmp/map-scheduled-readiness-handoff/evidence.json，主代理已查看evidence.png；本线8297/5297已清理。退款摘要原订单页接线已落盘，组件4项通过；此前typecheck缺home模块发生在首页并行写入期间，主代理重新执行集成检查，不把旧失败误判为已恢复。首页已实现但截图未完成，已提供现有绝对Playwright运行时继续验收。平台类目编辑缺少商家选择回填，仍未完整交付。

用户已允许继续修复平台类目映射编辑时商家选择未回填问题。Luna原工作线按真实tenant/shop关系修正并复验；首页Playwright验收并行继续。上一轮主代理ERP和Shopfront集成typecheck均退出0，原首页模块缺失不再复现。

主代理将首页与退款摘要组件测试接入统一前端runner，新增home-page-behavior与refund-summary-behavior，保留原有26组与失败停止规则。本轮总数预计28组，尚未执行完整回归，不把接入动作算通过。退款摘要已派登录态真实Order页面验收，组件静态渲染不替代真实服务旅程。

统一runner的unit范围实际执行24/24组通过、退出0，证据/tmp/map-shop-luna-unit-20260911.json；此轮未执行类型/构建组。首页名为behavior的测试实为源码正则，不能证明搜索/导航交互，已要求真实Playwright校验/store部署基路径及查询。退款摘要为真实React静态渲染证据，两者均不替代真实服务旅程。

类目映射编辑回填修复已落盘，按merchant_tenant_id关联真实商家并对未知/停用状态拒绝编辑；Shopfront typecheck通过。新增映射契约2项通过，但组件测试因缺I18nProvider夹具失败，创建/更新/删除交互尚未验收；另正在核对代理报告中的重复MAPstore路径是否仅链接错误，未据此下结论。

首页真实Playwright已取得1440/390截图，API读取、空错态、无溢出及无runtime error有证据；但搜索提交到根/search而非/store/search，返回404，首页核心发现路径未通过。另fetchPriority有React console warning。证据/tmp/map-homepage-real-playwright-20260911/evidence.json，尚未修复新问题，不能报首页整体验收通过。

用户允许继续修复首页搜索基路径/React警告及映射组件测试I18nProvider。两条Luna已续派修复并分别跑真实页面和组件验收，保留原失败证据。映射API报告中的重复MAPstore路径已确认仅链接拼写错误，实际未写重复目录。

主代理将平台类目映射源码契约与组件行为测试加入统一runner，保留已有首页/退款及其他检查。预期完整入口30组；当前映射fixture正在修复，尚未执行此次完整入口，不宣称30组通过。

### 2026-09-11 Luna 并行验收进展

- 首页搜索已修复为遵循 Router basename 的 `/store/search`，并消除首屏图片 React 属性警告；专属源码契约与 Shopfront typecheck 通过。Luna 报告真实 Playwright 17/17 通过，证据 `/tmp/map-homepage-real-playwright-20260911-fixed2/evidence.json`；原失败证据保留。
- 平台类目映射行为夹具补入真实 I18nProvider，组件行为与源码契约共 3 项通过，typecheck 通过。该结果不是实际平台管理员浏览器 CRUD 验收；后者由独立 Luna 继续执行。
- 包含新增类目映射测试的统一回归已启动，输出目标 `/tmp/map-shop-luna-full-20260911.json`；最终结果待命令完成，不能提前记为通过。
- 退款真实买家页面验收仍未通过：隔离脚本英文登录定位与默认中文页面不符，且隔离 harness 缺少 storefront_internal_api._raw_get_db 绑定。此为验收脚本/夹具问题，不能推断为生产业务缺陷，也不能用退款组件测试通过替代端到端验收。

- 本轮统一回归最终结果：`npm run verify:shop-development -- --output /tmp/map-shop-luna-full-20260911.json` 退出 0，30/30 组通过，包含单元/组件/源码契约、类型检查和构建。保留 Vite 配置兼容、WebSocket EPERM 及 React act 环境警告；这些测试结果不等同于真实服务浏览器或生产验收。新增首页真实组件行为覆盖与类目映射真实浏览器验收仍在并行进行。

### 2026-09-11 四线并行开发

本轮按规划继续开发，不以单项验收修复替代整体交付。Luna 四线分别负责 T07 受控店铺模板、T11 Offer 审核治理、T13 订单退款闭环、T14 ERP 桌面运营待办；共享文件与集成验收由主代理负责。任务下发不是能力完成，具体范围见 `docs/shop-development-parallel-20260911.md`。

新增真实 React 挂载首页行为测试已接入统一 runner（`home-component-behavior`）。该测试此前单独执行通过，覆盖加载、空态、错误重试及 basename 搜索；测试夹具与真实 API Playwright 证据分开记录。T07 新增三套受控店铺预设及两项专属测试，预设仅由现有 `hero/grid` 模块和已有素材组成，并已接入现有编辑、保存、预览、发布链路；ERP typecheck 与专属测试通过，主代理另行执行 `node --test src/storefront/storefront-presets.test.cjs` 复验为 2/2，通过。专属真实 Playwright 最终 22/22 通过，覆盖三套预设选择、保存、预览、发布、买家 1440/390 渲染、平台导航、购物车、真实空商品态、无伪商业数据、无溢出及无运行时/控制台错误；证据目录 `/private/tmp/map-t07-real-playwright-1789097413783/`。预设测试现已接入统一 runner（`storefront-presets`），此次 runner 预计 32 组；上一轮实际通过仍为 30/30，32 组尚未整体执行，不预先声明通过。

T13 退款状态展示已继续扩展：现有 `refund_summary.request.status` 的 `pending`、`approved`、`rejected` 状态通过可访问的 `role="status"` 节点展示，失败请求保留错误提示并恢复操作按钮。申请金额与 provider 累计确认金额继续分离，异币回执继续 fail-closed。退款组件行为测试增至 5 项并通过；专属真实买家 Playwright 在独立 Order API `8817` 与 Shopfront `5817` 上退出 0，390px 下状态、金额、退款/退货入口可见且无横向溢出。provider 回执只来自隔离数据库，未执行真实扣款或外发。

平台类目映射真实验收发现 DELETE 返回成功后随后的真实 GET 仍返回映射。根因是 PUT 更新类目时新增重复行，DELETE 只删除其中一条，而非页面空态、事务、缓存或夹具重复种子。Catalog API 已改为按“平台类目 + 商家租户”定位并原地更新，保持 mapping ID 不变；后端回归 2 项通过，真实 Playwright 覆盖 PUT→GET→DELETE→GET 空、重复 DELETE、另一商家隔离、权限拒绝及页面空态并全部通过，最终 DB trace 的 `db_mapping_count` 为 0。证据 `/private/tmp/map-platform-category-mapping-fixed/evidence-final-current.json` 与 `/private/tmp/map-platform-category-mapping-fixed/mapping-request-trace-reaccepted.json`。本地修复尚未部署。

主代理随后在并行 T09 写入期间执行完整 `backend/tests/test_platform_category_mappings.py`，当前结果为 1 passed / 1 failed：失败位于 Catalog 搜索复合 `(tenant_id, category_id) IN (...)` 的 SQLite 参数展开，不是 DELETE 后空态断言。该失败已交由 T09 工作线修复，要求同时保持 SQLite 测试与 PostgreSQL 查询语义、服务端过滤先于分页；修复前不把该测试文件记为整体通过。

T09 已完成真实品牌筛选闭环：品牌来自 Catalog 商品属性，平台与店铺商品 API 均支持服务端先过滤、计数再分页；URL 保留既有类目、价格、库存、评分条件，品牌变化回第一页，空结果可清除品牌恢复。并修复缺失价格参数误解析为 `0` 及 SQLite 复合类目条件绑定失败。后端 3 项及搜索/分类、1440/390 真实 Playwright 48/48 通过，无 mock、无 `route.fulfill`、浏览器运行时错误为 0；证据 `/private/tmp/map-t09-buyer-discovery/evidence.json`。品牌契约测试已接入统一 runner。

T12 进一步明确货币与未知费用边界：商品详情展示目录原币种，购物车与结账展示实际支付币种；没有真实汇率来源时不生成参考换算。`shipping/tax=not_quoted` 不显示为 0 或免费，报价刷新失败时隐藏旧报价并禁用下单。最新真实 Playwright 观察 7 次报价请求，1440/390 均通过；证据 `/tmp/map-t12-shipping-quote-real-browser-1789104786700/evidence.json`。

T14 已增加 shop_order 商家租户范围的只读售后摘要 RPC，只统计真实 `RefundRequest` 与 `ReturnRequest`，不把退款回执或订单状态冒充申请；RPC 失败保持 error，真实无数据才返回 0/ready。后端 27 项测试及 ERP 桌面真实 Playwright 23 项断言通过，覆盖两商家隔离和 pending/approved/rejected 口径；证据 `/private/tmp/map-after-sales-readiness-real/evidence-rerun.json`。

T05/T08 未知模块兼容已完成：编辑器保留未知/下线模块原配置并显示不可编辑原因，保存不静默删除；买家端 fail-closed 显示安全占位，不读取或执行未知配置，已知模块继续渲染。ERP 2 项、Shopfront 1 项行为测试，双方 typecheck 及真实 Playwright 5/5 通过，覆盖真实保存/发布、ERP 桌面与 Shopfront 390px；未知模块两组测试已接入统一 runner。统一前端门禁由 33 组扩为 36 组，尚待整体执行。

本轮集成复验结果：`backend/tests/test_platform_category_mappings.py` 与 `backend/tests/test_after_sales_readiness.py` 合并执行退出 0，5/5 通过，证明先前 SQLite 复合条件失败已修复；统一前端命令 `npm run verify:shop-development -- --output /tmp/map-shop-luna-full-36-20260911.json` 退出 0，36/36 组通过，包含新增品牌筛选、未知模块、键盘排序、模板测试、两端 typecheck 和构建。仍观察到 Vite 原生配置、HMR WebSocket、React act/useLayoutEffect 测试环境警告，以及共享图片组件 `fetchPriority` DOM 属性警告；后者进入下一轮修复。该门禁是本地集成证据，不代表生产部署。

T02/T06 共享图片组件已改为兼容当前 React 的原生 `fetchpriority="high"`，仅优先图片输出，普通图片继续 lazy loading；Img/ProductImage 增加宽高声明，无图或无名称商品提供可访问占位和非空 alt。专属挂载测试 1/1 与 Shopfront typecheck 通过且不再产生 `fetchPriority` 警告。首页真实脚本因分析同意 POST 返回 403 提前超时，未计为通过，证据 `/tmp/map-t02-t06-image-playwright-20260911/evidence.json`，正在单独修复验收前置。

T09 类目属性筛选从真实 `ShopAttributeDef/ProductAttribute` 动态聚合键和值，并在搜索、计数、分页前由服务端过滤；URL 可分享、变更回第一页、空结果可清除恢复。SQLite 类目映射回归 3 项、前端契约及 1440/390 真实 Playwright 均通过，无 mock；证据 `/private/tmp/map-t09-buyer-discovery-attribute/evidence.json`。

T12 不可配送与 RTL 闭环通过真实服务验证：DE 报价 422 时明确显示不可配送、隐藏运费税费时效并禁用结账；切回 CA 后重新报价且不复用旧值。Arabic RTL 详情/购物车/结账 390px、英文 1440/390 均通过，共 11 次真实报价请求；证据 `/tmp/map-t12-shipping-quote-real-browser-1789105676682/evidence.json`。共享英文、简中、阿拉伯文不可配送文案已补入。

T14 ERP 售后待办已生成真实退款/退货深链：退款进入 pending 筛选并保留现有处理动作，退货保留 `kind=return&status=requested` 上下文且不误显示退款；无待办不显示无效链接，URL 不携带 tenant_id。两商家真实 Playwright 34 项及 ERP typecheck 通过，证据 `/private/tmp/map-after-sales-readiness-real/evidence-deep-link-final.json`。当前尚无商家范围退货列表/审批 API，因此未伪造退货审批动作。

类目属性、图片组件与售后深链三组测试已接入统一 runner，预计 39 组；39 组尚未整体执行。

集成补充：地址字段已改用共享英文、简中、阿拉伯文翻译，目的地列表的字面量联合类型比较已修正，Shopfront typecheck 退出 0；商品卡布局测试也已接入，runner 扩为 40 组。首次 40 组执行在 `catalog-brand-filter-contract` 停止，原因是源码契约错误依赖清除键的数组相邻顺序，新增合法属性键后产生假失败；契约现改为验证同一清除列表包含 `brand` 与 `page`，不依赖键顺序，待完整复验。

40 组统一门禁复验已完成：`npm run verify:shop-development -- --output /tmp/map-shop-luna-full-40-retry-20260911.json` 退出 0，40/40 组通过，ERP 与 Shopfront typecheck/build 均通过。Vite 原生配置、HMR WebSocket、React act/useLayoutEffect 仍作为测试环境警告保留；图片组件挂载测试确认不再产生 `fetchPriority` 警告。本结果仍不是生产验收。

T09 PostgreSQL 规模与查询计划终验补充为 `backend/tests/test_t09_pg_scale_final.py`：在 55439 随机 schema 使用明确标注的性能 fixture，目标租户 12,000 条、普通租户 3,000 条商品及 30,000 条动态属性，联合验证品牌、动态属性、库存、评分、价格、类目、`zone_id` 目的地硬条件，过滤/排序先于分页且前两页稳定无重复漏项；同时验证 saved-search 的 PostgreSQL 租户 RLS 与 Catalog `tenant_id + user_id` 账号范围。记录 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`、索引名和本机耗时，不外推生产 SLA。执行后的证据为 `/private/tmp/map-t09-pg-final/catalog-scale.json` 与 `/private/tmp/map-t09-pg-final/saved-search-rls.json`；动态属性索引仍使用唯一 revision `0200`，未新增迁移。独立报告见 [T09 PostgreSQL 终验报告](docs/shop-development-t09-pg-final-20260911.md)。

T14 商家退货闭环已实现真实分页列表、详情、`requested → approved/rejected`、非法或重复操作 409、跨商家 404，以及操作者、决定时间和状态审计事实。ERP AfterSalePage 已接入真实代理 API、分页、处理动作、错误重试和空态；批准时复用已有退货地址，缺失时要求输入。后端 4 项、ERP typecheck、两商家真实 Playwright 37 项通过，证据 `/private/tmp/map-after-sales-readiness-real/return-closure-final.json`。

T02 核心控件可访问性已统一：输入、筛选和商品卡按钮最小触控尺寸 44px，搜索输入恢复可见焦点环，长文本/RTL 安全断行，`prefers-reduced-motion` 下禁用非必要过渡与动画。专属行为测试 1/1、真实 Chrome 1440/390 与 RTL 键盘验收 16/16 通过，无横向溢出、运行时或控制台错误；证据 `/tmp/map-shopfront-a11y-20260911-v6/`。测试接入统一 runner 后预计 41 组。

T02 runner 基础设施限定修复与真实复验（2026-09-11）：仅修改 `MAPstore/webfront/apps/shopfront/acceptance/t02-key-journeys-a11y.playwright.mjs` 与本记录。导航现在等待真实 URL、浏览器 `load` 完成及唯一 `h1`/明确空错态，失败证据补充 `readyState`、main/h1 数量和 loading marker；所有 Playwright 不支持的 `:visible` 已替换为合法 locator API；每个 case 独立收集，ERP 1440 登录必须确认离开 `/login`，失败后装修器、活动、售后只记录 blocked，不误跑。限定一次真实隔离验收覆盖 Shopfront 1440/390 与 ERP 1440：`54` 项检查中 `50` 通过、`4` 失败，`11` 个 route failures，ERP 后续 `3` 个 blocked。剩余真实失败为页面 `useCart must be used within CartProvider` 运行时错误、搜索/列表/PDP/checkout 的 main/heading ready 失败、购物车关闭焦点恢复失败、ERP 登录未离开 `/login` 和真实 404/401 控制台错误；按范围未修改业务组件/CSS/后端。最终证据 `/tmp/map-t02-runner-fix-real-v4-20260911/evidence.json`；未 mock、未 `route.fulfill`、未部署、未使用 Git。

T02 CartProvider 与购物车抽屉焦点修复（2026-09-11）：Shopfront 将 `I18nProvider`、`CartProvider`、`UIProvider` 统一放在同一个稳定的 `BrowserRouter` 子树中，首页、搜索、PDP、购物车、checkout 及店铺路由共享同一 CartProvider；没有通过捕获异常掩盖 `useCart` 错误。`CartDrawer` 的关闭按钮、Escape、遮罩、分组结账和购物车复核均使用统一关闭状态，关闭后优先返回原触发元素，触发元素卸载则聚焦 `main#shop-main` 安全目标。新增真实 React 组件行为测试与独立真实服务 Playwright：命令为 `node acceptance/t02-cart-provider-focus.runner.mjs`，覆盖 1440/390 首页、搜索、PDP、checkout 的页面 ready、`useCart` provider 崩溃和抽屉关闭焦点恢复；未修改既有 T02 acceptance runner、搜索语义、PDP 视觉、consent、ERP 或后端。证据目录固定为 `/tmp/map-t02-cart-provider-focus-20260911/`；未使用 mock、`route.fulfill`、部署或 Git。
T02 CartProvider 与购物车抽屉焦点真实复验结果（2026-09-11）：组件行为测试 `1/1`、Shopfront `typecheck` 通过；独立真实服务 Playwright `57/57` 通过，覆盖首页/搜索/PDP/checkout 的 1440/390 共 8 个路由视口组合，页面 `readyState=complete`、`main#shop-main` 存在且无 loading，`useCart must be used within CartProvider` runtime error 为 0、console error 为 0；关闭按钮、遮罩、Escape 均恢复真实 Cart 触发器焦点。组件测试另覆盖触发器卸载后聚焦 `main#shop-main`。证据仍为 `/tmp/map-t02-cart-provider-focus-20260911/evidence.json`；该专项未修改既有 T02 acceptance runner、搜索/PDP/consent/ERP/后端，未部署、未扣款、未使用 mock 或 Git。

T11 Offer 审核历史已要求批准原因并记录操作者、原因和完整快照；PostgreSQL 迁移 0201 增加触发器拒绝历史 UPDATE/DELETE，保留 FORCE RLS，普通商家不可写，批量校验仍为只读。API 4 项、随机 PG schema 1 项及平台管理员真实 Playwright 10/10 通过，覆盖稳定分页、快照冲突 409 与迁移回滚；报告 `docs/t11-marketplace-offer-governance-pg-20260911.md`。迁移尚未部署。

T13 支付返回核验已实现 checking、pending、unknown、no_access、confirmed 五态，5 秒超时进入未知态并允许重试；pending、失败和超时均不显示成功或消费购物车，只有 Order API 返回确认支付状态才完成。契约测试通过；真实 Playwright 尚因浏览器启动问题未进入页面，已改用项目验证过的绝对 Playwright runtime 与系统 Chrome 方式继续验收，未完成前不计作端到端通过。

T03 复用已有 `global-discovery-v1` 与 `crafted-parcel-v1`，生成 640/1280/1920 或源图宽度的 AVIF 响应式派生；首页 hero 使用 AVIF source、JPEG fallback、srcset/sizes 并保留 eager/high priority，ERP 预览使用 640px AVIF。机器台账 `MAPstore/webfront/apps/shopfront/public/images/marketplace/asset-ledger.json` 记录来源、提示词文档引用、尺寸、焦点、RTL、alt、页面与审核状态。本轮未生成或伪造商品图。专属测试 3/3、真实 Chrome 14/14 通过，证据 `/tmp/map-visual-assets-20260911/evidence.json`；两组资产测试已接入 runner，预计 43 组。

T04 修复内容 API 异常被静默转换为空数组的问题：严格校验 `{ items: [...] }`，公告、Banner 与 CMS 内容失败显示错误和重试，真实 `items: []` 才显示空态。`withMock` 保持仅在 `DEV + VITE_USE_MOCK=1` 生效。真实服务停机/恢复验收观察 `200 → 502 → 200`，错误页和重试恢复空态均通过，未出现 demo/fixture 数据；截图 `/private/tmp/map-t04-shopfront-content-boundary/`。

T14 平台售后审核已允许平台管理员跨商家读取真实退款、退货申请，并通过真实状态机拒绝退货，写入 reviewed_by、updated_at 与 ERP 审计；普通商家 ERP 页面被拦截，真实 JWT 调平台 API 返回 403。后端 2 项、ERP typecheck、真实 Playwright 14 项通过，证据 `/private/tmp/map-platform-after-sales-real/evidence-final.json`。系统当前无持久化争议实体，未虚构争议数据。

T13 五态代码与契约保持通过，但原代理使用系统 Chrome 的多种启动方式仍 SIGABRT，未获得页面上下文，故真实 1440/390 验收仍未完成。失败证据 `/tmp/map-t13-pending-checkout-real-browser-run14/playwright-launch-error.txt`；现交由同机已成功运行 Chrome 的 T03/T06 工作线接管浏览器启动与复验。

T04 商品评价边界已修复：评价接口缺少 `reviews` 不再静默视为空，商品页仅使用已发布评价摘要且 `count=0` 不显示评分，pending 评价不公开也不计分，全站评价错误显示重试。UGC 后端 6 项通过，真实服务覆盖已发布评价、pending 空列表及 `502 → 200` 重试恢复，无 demo 数据或 `route.fulfill`；证据 `/private/tmp/map-t04-reviews-boundary/`。

主代理复验 `backend/tests/test_review_ugc.py`：6/6 通过，保留 18 条依赖、`datetime.utcnow()` 及两个同步测试误标 asyncio 的警告；这些警告未被隐藏，也不影响本次评价数据边界断言。

T04 店铺商品与集合数据边界已修复：店铺商品列表改用真实店铺 API，不再误用通用 Demo fallback；畸形响应及 `fallback=true` fail-closed，集合模块提供错误重试，真实空集合提供“浏览全部店铺商品”入口。真实验收覆盖两商家隔离、active=false 下架隐藏、空集合、390px 和服务故障恢复，未使用 `route.fulfill`；证据 `/private/tmp/map-t04-storefront-collection-boundary/evidence.json`。

T14 平台售后动作已补齐：平台退货 approve 和退款 reject 均走真实状态机，记录审核人、备注/原因、时间并写 ERP 审计；重复或非法动作返回 409 且不写成功审计。新增平台专属审计查询，普通商家页面拒绝访问且真实 JWT 调接口返回 403。后端 3 项、ERP typecheck、真实 Chrome 20 项通过，证据 `/private/tmp/map-platform-after-sales-real/evidence-t14-actions-final.json`。

T14 平台评价审核已接入真实 `ProductReview`：平台跨商家列表/详情与稳定分页，`pending → published/rejected` 合法动作，非法或重复操作 409，审核原因、操作者和时间写入 ERP 审计；商家入口隐藏且 API 实测 403。后端 2 项、ERP typecheck、真实 Chrome 14 项通过，证据 `/private/tmp/map-platform-review-governance/evidence-final.json`。未新增虚构内容或 ERP 移动端。

T14 商品评价已购来源由服务端通过 `order_item_id` 调用 Order RPC 校验 JWT 买家、订单行、商品及支付事实，不信任客户端 `verified_purchase`。已支付/已妥投可标记 true，未支付、他人订单、跨租户为 false，RPC 异常为 unavailable 并 fail-closed。ERP 明确展示 ProductReview 为商品评价而非商家服务评价，未验证评价仍可审核内容但没有“标记已购”动作；系统未发现 SellerServiceReview 模型，未混用或伪造服务评分。专属 pytest 3 项、ERP typecheck、真实 Chrome 18 项通过，证据 `/private/tmp/map-platform-review-governance/evidence-verification-final.json`。

T16 商家内容治理复用真实 `ShopBlogPost` journal 与商品/SKU 关联，完成商家草稿→提交、平台发布/拒绝/撤下、重复或非法状态 409、两商家跨租户 403/404、来源追溯和平台审计；商品下架后买家端显示不可购买。后端 pytest 4 项、真实系统 Chrome 16/16 通过，证据 `/private/tmp/map-t16-content-governance/evidence-final.json`。未建设视频转码、直播或虚构内容模型，未部署。

T15 服务端交易事实指标已按市场、商家、`[since, until)` 时间窗口聚合；支付仅接受 `Order.status + paid_at + payment_ref`，退款仅接受 succeeded 且有 `provider_verified_at` 的回执。GMV、退款、净额按币种分开，净额只做同币种相减，重复 provider 收据由唯一约束去重。随机 PostgreSQL 1 项通过，覆盖跨市场/商家、时间边界、重复及失败退款、缺 payment reference。ERP Playwright 首次因 5197 无服务连接拒绝，证据 `/tmp/map-t15-transaction-facts/evidence.json`，正在补自包含服务，尚不计页面验收通过。

主代理复验 `backend/tests/test_platform_review_governance.py`：3/3 通过，保留 4 条依赖与 `datetime.utcnow()` 弃用警告。

T13 五态真实 React 挂载测试 4/4 通过，覆盖 checking→pending、超时 unknown→retry→pending、no_access、confirmed，且只有 confirmed 消费 CartProvider 购物车；测试使用真实 Provider 组合和显式隔离响应。该测试已接入 runner，预计 44 组。真实浏览器已不再 SIGABRT，但 guest lookup 请求未发出而超时，页面五态仍不能据此声称通过；失败日志 `/tmp/map-t13-pending-checkout-real-browser-20260911-v4/` 至 `v6/` 保留。

T13 真实 HTTP 验收继续推进后，guest lookup 已实际发出并返回 200，pending、真实 404 unknown、no_access、retry checking、390px 无溢出均通过；fixture 也支持真实延迟/502，无 `route.fulfill`。但真实 paid 响应 `order_status: "paid"` 未使页面进入 `payment-confirmed`，购物车未消费，timeout/502 后 unknown DOM 也不稳定，因此本链路仍失败。证据 `/tmp/map-t13-pending-checkout-real-browser-20260911-v25/` 至 `v27/`；问题已转为 shop.tsx 真实响应字段/状态竞态修复，不能用组件夹具 4/4 替代。

T13 已修复真实响应映射：guest lookup 优先读取 `order_status`，同时兼容会员接口 `status`，页面确认、取消和消费 effect 均使用规范化状态；仅 paid/confirmed 等确认状态消费购物车，pending/unknown/no_access 不消费，502/超时重试可从 unknown 回到 checking。五态 React 测试 4/4 与契约通过。新业务修复后的真实 Chrome 尚待自包含 runner 重启服务复验，故 v27 的旧失败不能升级为通过。

T13 自包含真实浏览器验收最终通过：runner 自动启动 API 8897 与 Shopfront 5598 并清理，真实 lookup 覆盖 pending 200、非法 token 404、上游不可用 gateway 503、retry 200、paid 200；五态 pending/unknown/no_access/checking/confirmed 均出现。仅 confirmed 消费购物车，paid 后由 1 条变为 0 并清除 pending，其余状态保留。1440/390、runtime 空数组均通过，控制台只有预期 404/503；无 `route.fulfill`、mock 或扣款。证据 `/private/tmp/map-t13-pending-checkout-real-browser-1789121694468/evidence.json`。

T13 结账前快照一致性已补齐：真实商品快照校验价格、币种、精确 SKU、库存和商品有效性；价格/币种变化展示旧值与服务端新值，用户确认后更新购物车、重建精确 line ID、清除未创建订单的旧幂等意图并重新报价，币种变化切换到新分组。缺货、失效商品/SKU和读取错误不可接受继续，重复提交仍受幂等与 pending-order 门禁保护。cart review 与 pending checkout 契约通过，真实 8897/5598 Chrome 五态回归通过，证据 `/private/tmp/map-t13-pending-checkout-real-browser-1789121971994/evidence.json`。ShopPage 并行写入当前仍有一个类型错误，待 T07 稳定后统一复验。

T06 商品详情与 Offer 决策信息已完成真实浏览器验收：隔离环境包含两家真实商家、商品、精确 SKU、Offer，并使用真实 Catalog、Shopfront、Order/Quote API。1440/390 下验证商品页卖家身份和店铺跳转、Offer 精确商品/SKU 与店铺链接、失效 SKU 阻止购买并可重置、DE 报价失败不显示 0/免费、无店铺上下文不虚构卖家；无 mock、`route.fulfill` 或扣款。证据目录 `/tmp/map-t06-product-offer-1789117463514`，本地服务已清理。
T06 完整真实买家纵切已补充专属自包含 runner：真实 Catalog/Order/Shopfront 覆盖首页、搜索、类目到 PDP、规格选择、精确 SKU 购物车、长标题、缺图、空目录、报价失败、失效 SKU、两商家及 1440/390 无横向溢出；脚本与证据见 `docs/shop-development-batch-13-20260911.md`。本地隔离验收不代表生产部署。

T07 店铺页新增真实店内分类筛选并始终携带 shop slug；空店、停业店及分类接口失败不生成假内容，CMS 关于、政策、联系仅在真实发布数据存在时展示，同时保留平台导航与购物车。专属行为测试 3/3 通过并接入统一 runner；ShopPage 查询适配已通过 Shopfront typecheck。隔离真实 Chrome 验收 v17 为 14/14，通过 A CMS/slug/商品、类别 502→retry 200、B 真实空店、C 停业 404、1440/390、导航购物车、无溢出及无非预期 runtime/console 错误；证据目录 `/tmp/map-t07-shop-real-browser-final-v17/`，旧失败版本分目录保留。

T10 storefront 公开读取已改为单条 SQL 快照同时读取发布指针与对应 release；指针存在但 release 缺失时返回 503，不回落 legacy 内容。公开响应增加 `Cache-Control: no-store, private`、`X-Storefront-Revision` 与 `Vary: Accept-Language`；当前路径未使用 simple_cache，因此未引入无意义缓存键，无 release 指针时保留旧版兼容。随机 PostgreSQL 测试验证两商家隔离、并发读取仅见完整旧/新版、发布立即可见、restore 新 revision 读取旧快照及断指针 fail-closed；真实浏览器恢复内容通过，证据 `/private/tmp/map-t10-storefront-read-consistency/evidence.json`。未部署。

T10 预览安全已完成：token 绑定租户、页面与草稿 revision，预览快照不随后续草稿变化；篡改 shop/version、跨商家和匿名猜测均 404，过期或撤销立即失效，JSON/frame 均 `no-store, private`，公共预览接口拒绝 POST，iframe 使用真实 Shopfront 渲染器。随机 PostgreSQL 1 项与 1440/390 Playwright 14 项通过，无 mock 或 `route.fulfill`；证据 `/private/tmp/map-t10-storefront-preview-security/evidence.json`。未部署。

T10 发布前门禁已统一覆盖 publish/schedule，并在创建 release 前验证未知模块、Schema、资源 URL、跨租户集合绑定与市场配置；schedule 已有 release 和 restore release 同样重新验证。失败结构化返回 `code/reason/message/path`，不会创建 release、schedule、成功审计或切换指针，并发 revision 继续返回 409。随机 PostgreSQL 1 项与真实服务 Playwright 7 项通过，证据 `/private/tmp/map-t10-storefront-publish-gate/evidence.json`。未部署。

主代理在本机隔离 PostgreSQL 55439 合并复验 T10 预览安全与发布门禁：2/2 通过，保留 66 条依赖及 `datetime.utcnow()` 弃用警告。

T14 opening readiness 后端由主代理复验：`PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_opening_readiness.py` 退出 0，`8 passed`。运行产生 636 条既有依赖与 `datetime.utcnow()` 弃用警告；本结果是本地测试证据，不代表生产服务部署。

T08 装修器补齐键盘排序与辅助技术反馈：模块支持 `Alt+ArrowUp/Down`，首尾移动按钮禁用，列表项提供 `aria-setsize`/`aria-posinset`，排序结果通过 `aria-live` 播报。专属行为测试 2/2、ERP typecheck、真实 ERP Playwright 8/8 通过，真实草稿保存 `PUT /draft` 返回 200，无 mock、无 `route.fulfill`、无浏览器运行时或控制台错误；截图 `/private/tmp/map-t08-sort-erp-1440-1789103414855.png`。测试已接入统一 runner（`storefront-sort-behavior`），统一门禁预计 33 组，尚未整体执行。

T12 目的地与费用一致性已完成一轮真实服务 Playwright：共观察 6 次真实报价请求，覆盖目的地、SKU、数量、购物车变更、结账和移动端刷新；US 运费为 `1499/1703/0` cents、CA 为 `2607` cents，其中 0 运费有明确真实免邮门槛。桌面内容宽度 `1440/1440`、移动 `390/390`，未使用 mock、`route.fulfill`、假报价或扣款。报告 `MAPstore/webfront/apps/shopfront/acceptance/shipping-quote-real-browser.report.md`，证据 `/tmp/map-t12-shipping-quote-real-browser-1789103810561/evidence.json`；本地通过不代表生产物流或支付服务上线。

T11 Offer 治理首次浏览器执行因专属 `5898` 服务未启动而失败，原失败记录保留；补建真实隔离 API 与 Shopfront 自动启动后，最终 Playwright 9/9 通过，覆盖审核历史分页、服务端 `source_quality`、批量校验、批准、撤销、非法撤销恢复和普通商家越权，浏览器运行时错误为 0，且未使用 `route.fulfill` 或 mock。最终证据 `/private/tmp/map-t11-catalog-admin-offer/evidence.json` 与 `/private/tmp/map-t11-catalog-admin-offer/evidence.png`。该结果仍是隔离本地证据，不代表生产部署。

T13 订单详情已按真实 shipment 展示多包裹履约事实：每包状态、承运商、商品及数量、追踪号或明确缺失状态、真实事件时间/地点/描述，以及异常、延迟、失败或退回原因；不再由订单总状态推测包裹状态。真实 API/Chrome 覆盖部分发货、部分签收、异常、无追踪、全部签收、未发货、跨买家 404 和 1440/390，证据 `/private/tmp/map-order-fulfillment-1789122258238/evidence.json`。本地通过不代表承运商生产集成已上线。

T16 买家内容橱窗仅渲染真实已发布 journal，并按目的地解析关联精确 SKU 的当前价格、库存、商家 slug 和配送可售性；下架、缺货、SKU 失效或不可配送时仍允许阅读正文，但不显示旧价格、库存或购买入口。两商家同 slug 隔离、1440/390、后端 5 项及真实系统 Chrome 22/22 通过，证据 `/private/tmp/map-t16-buyer-content/evidence-final.json`；未使用 mock、`route.fulfill`，未部署。

T03 新增由内置 imagegen 实际生成的 `global-marketplace-v2` 多品类商城主视觉，并接入 Shopfront 首页与 ERP 桌面装修素材选择器；原图、JPEG 及 640/1280/1672 AVIF 响应式派生均纳入仓库，提示词、用途、裁切和非商品事实边界记录在 `docs/shop-visual-assets.md` 与机器台账。图像不包含品牌、文字、价格、折扣或库存声明，也不绑定任何 catalog SKU。资产台账与 ERP 素材库契约各 1/1、真实页面 Chrome 1440/390 共 14/14 通过，证据 `/tmp/map-visual-assets-v2-20260911/evidence.json`；该次浏览器执行后端 API 未启动，仅证明资源加载、AVIF 选择、响应式布局和可访问边界，不冒充业务接口联调或生产验收。

T17 将 Shopfront 与 ERP 的 Vite 配置路径解析从 CommonJS `__dirname` 改为 Node 22.6+ 原生 ESM `import.meta.dirname`，不改变输出目录、代理或业务行为。两端均已通过 Vite 8 原生配置加载器实际启动，原 `__dirname` 警告不再出现；完整 typecheck/build 仍随统一门禁执行。

T15 交易事实指标的 ERP 桌面验收已改为自包含启动 Platform、Order、ERP API 与 ERP 前端，不再依赖预先存在的 `5197` 服务；真实系统 Chrome Playwright 11/11 与随机 PostgreSQL 回归 1/1 通过。验收覆盖市场/商家/`[since, until)`、USD/EUR 分币种 GMV/退款/净额、商家隔离，以及重复或失败退款回执不计入；示例隔离事实中 US 商家 A 为 GMV 1000、已验证退款 200、净额 800。证据 `/tmp/map-t15-transaction-facts/evidence.json`，无 `route.fulfill`、业务 mock、扣款或部署。runner 暂时为另一路并行代码的 `promo_rules_api.py` 缺失 `Query` 导入使用进程级兼容垫片；正式模块缺陷已交由 T15 活动编排线修复，未将垫片视作生产完成。

T04 连接器生产边界复核确认 `Ali1688SupplyConnector` 仅在显式 test/dev 模式允许确定性 fixture，production 缺凭据返回未配置并 fail-closed；配置注释已修正，不再把生产缺凭据描述为自动 mock。外部销售平台同样返回未配置失败，不把安全失败称为成功“桩”。本项只澄清现有守卫事实，未启用真实供应商凭据或外部下单。

T04 外部 provider 边界补丁：供货连接器的 `offer_fetcher` 依赖注入现在只有显式 test/dev 模式可运行，production 即使调用方传入 `test_mode=True` 也会在执行注入函数前 fail-closed；Stripe 收银台和退款适配层对 2xx 畸形响应强制校验非空 provider ID、Stripe 官方托管 Checkout URL 和合法退款状态，缺失或非法响应不包装为成功。Checkout URL 使用严格解析，仅允许 `https://checkout.stripe.com/c/pay/cs_...` 的官方托管形状，拒绝空值、非 HTTPS、userinfo、端口、query、相似后缀域名和非法 path；Stripe 官方返回可能带 fragment，因此 fragment 保留，当前未建模的自定义域名继续 fail-closed。聚焦回归覆盖生产注入禁用、显式测试注入、官方测试 URL、恶意/畸形 checkout URL 与畸形退款响应；测试使用隔离注入/fake transport 仅验证错误边界，未调用真实供应商、未扣款、未部署。详见 [T04 Stripe Checkout URL 边界记录](docs/shop-development-t04-stripe-checkout-url-20260911.md)。

主代理复验连接器 hardening 回归 7/7 通过，覆盖生产 fixture 门禁、注入提供商边界及外部平台标识要求；保留 Pydantic、python-multipart 与 `datetime.utcnow()` 三类弃用警告。本结果不代表任何真实供应商凭据已配置或外部订单已创建。

统一前端门禁适配真实演进后的接口形状：首页资产契约现检查 imagegen 生成的 `global-marketplace-v2` JPEG/AVIF；ERP 商家漏斗契约接受已实现的 `days + market` 客户端签名，并继续验证 market 被编码进真实 `/v1/erp/analytics/merchant-funnel` 请求。两处均为旧源码断言修正，不删减新能力或放宽真实数据边界。

当前共享工作树的统一前端 unit 门禁已通过 `42/42` 组，报告 `/tmp/map-shop-luna-unit-v4-20260911.json`。此前 T07 参数对象与首页 v2 资产导致的旧源码正则假失败、商家漏斗新增 market 参数导致的旧签名假失败均已按真实契约修正；类目映射挂载的 React `act(...)` 提示和 Offer SSR 的 `useLayoutEffect` 提示仍如实保留。本结果不包含 typecheck/build、真实服务浏览器旅程或生产发布。

主代理在当前共享工作树复验 Shopfront typecheck 与 production build 均退出 0：Vite 8 转换 1736 个模块，最大 JS chunk 为 `react-vendor` 171.66 kB、业务 `ui` 100.39 kB、`shop` 96.58 kB，CSS 82.05 kB；新主视觉与安全头配置均进入构建产物。ERP typecheck 当时仍处于 T08 并行编辑中间态，三个未使用符号已回传原代理，不计最终门禁结论。

T08 草稿可靠性状态测试已接入统一前端 runner（`editor-draft-reliability`），统一 unit 组数由 42 增至 43；该状态测试覆盖按页面隔离的恢复选择、未知模块配置保留及预设应用边界，不替代仍在执行的真实 ERP API/Playwright 验收。

主代理复验 T08 状态测试 2/2、ERP typecheck 与 production build 均退出 0；构建包含新 `global-marketplace-v2-640` 装修素材，最大 JS chunk 为 `react-vendor` 172.10 kB、`StockPage` 132.30 kB、`CustomerPage` 107.92 kB，主 CSS 37.51 kB。ERP 仍仅按桌面网页版交付，买家移动预览不构成 ERP 移动产品。

当前共享工作树完整统一前端门禁 `47/47` 组通过：43 组 unit、ERP/Shopfront 两端 typecheck、两端 production build，报告 `/tmp/map-shop-luna-full-47-20260911.json`。类目映射挂载的 React `act(...)` 与 Offer SSR 的 `useLayoutEffect` 测试环境警告仍保留；本报告严格标记为本地前端回归，不替代真实服务 Playwright、后端/PostgreSQL 门禁或生产验证。

主视觉、缺图状态和测试 Router 修复后的统一 unit 门禁再次通过 43/43，报告 `/tmp/map-shop-luna-unit-clean-v5-20260911.json`；此前类目映射 `act(...)` 与 Offer SSR `useLayoutEffect` 警告均不再出现。上一个 47/47 完整报告中的历史警告记录保留，下一次完整 typecheck/build 将在并行前端写入稳定后生成。

T05 的 `storefront-module-matrix` 机器契约已接入 `MAPstore/webfront/scripts/verify-shop-development.mjs`，统一门禁因此由 43 个 unit / 47 个总组扩为 44 个 unit / 48 个总组。该接入尚未执行完整回归；待并行前端写入稳定后统一运行，不能提前记录为通过。

T03 ERP buyer preview 的 `storefront-preview-contract` 已接入统一前端 runner，门禁扩为 45 个 unit / 49 个总组。ERP 仍只验收桌面网页版；该契约约束的是装修器内 buyer Shopfront 移动画布的真实快照、错误与重试生命周期。完整 49 组尚待并行前端改动稳定后执行，当前不记录为通过。

T03 的 `pdp-visual-hierarchy` 与 `analytics-consent-ui` 契约已接入统一前端 runner，门禁扩为 47 个 unit / 51 个总组。前者约束真实缺图、有图、长标题与触控层级，后者约束分析提示不遮挡且未明确同意不采集；完整 51 组仍待并行前端稳定后执行，当前不记录为通过。

T02 的 `cart-drawer-behavior` 已接入统一前端 runner，约束所有路由共享同一 `CartProvider`、关闭/遮罩/Escape 后恢复触发器焦点以及触发器卸载后的安全焦点回退。统一门禁扩为 48 个 unit / 52 个总组；完整回归仍待并行前端写入稳定后执行，当前不记录为通过。

T02 最终完整真实验收 runner 现允许通过 `T02_ERP_ONLY=0` 收集 Shopfront 1440/390 与 ERP 桌面 1440；此前仅用于 ERP 阻断复核的 `T02_ERP_ONLY=1` 仍可显式保留。wrapper 继续使用动态 gateway/Shopfront/ERP 端口、真实注册登录和系统 Chrome Playwright，不使用 mock 或 `route.fulfill`。

最终验收前的 runner-only 收集修正：Shopfront ready 判定接受真实可见的 `h1` 或 `h2`，购物车触发器使用明确的 `[aria-controls="cart-drawer"]`，Shopfront favicon 404 仅登记为 expected console error，不计入业务 console error；全部 case 仍继续收集，未修改业务代码。

T02 最终验收 runner 的第二轮 runner-only 修正：heading 断言先等待真实可见 `main h1/main h2`，checkout RTL 直接读取页面 `dir` 属性；真实 Shopfront storefront 页面 404 console error 仍保留为未预期错误，不做静默过滤。

T02 隔离数据准备已补齐：`t06-complete-vertical-harness.py` 在 ERP 隔离 SQLite 中为 `t06v-merchant-a` 建立默认已发布站点、slug 为 `t06v-alpha` 的已发布页面和经 `validate_layout` 校验的 hero/collection release；最终完整验收使用真实 Shopfront storefront GET，不过滤该接口 console error。

最终 T02 完整重跑已完成：Shopfront 1440/390 与 ERP 桌面 1440 共 `124/124` 通过，失败 `0`、blocked `0`、runtime error `0`；两种 Shopfront 视口的真实 storefront GET 均为 `200`，`consoleErrors` 为空。新 evidence 为 `/tmp/map-t02-key-journeys-a11y-final4-20260911/evidence.json`，历史 `/tmp/map-t02-key-journeys-a11y-final3-20260911/evidence.json`（`123/124`）保留。

T03 的 `support-floating-layout` 契约已接入统一前端 runner，约束普通页 44px 客服入口及 cart、checkout、购物车抽屉中的文档流安全栏。统一门禁扩为 49 个 unit / 53 个总组；完整回归仍待购物车抽屉与 ERP 桌面收口后执行，当前不记录为通过。随后接入的 T02 ERP 两个直接执行契约将门禁扩为 51 个 unit / 55 个总组；完整回归尚未执行，当前不记录为通过。

统一门禁噪声治理：类目映射真实挂载测试现显式设置并在结束后恢复 `IS_REACT_ACT_ENVIRONMENT`，让 React 能正确识别所有既有 `act(...)` 包裹；业务断言、失败恢复与映射行为未改变。Offer SSR 的 React Router `useLayoutEffect` 提示仍保留，未通过静默过滤隐藏。

Offer SSR 契约测试不再用客户端 `MemoryRouter` 做服务端渲染，改用 React Router 的 `StaticRouter` 并保留真实 `ProductOffers`、精确商品链接和店铺链接断言；用于消除测试方式造成的 `useLayoutEffect` SSR 警告，不修改买家页面行为或报价边界。

T00 新增滚动事实矩阵 `docs/shop-development-status-20260911.md`，按 T00-T17 区分代码契约、隔离真实服务和生产验证，并列出当前迁移链、T08 浏览器、T11 同款治理、T16 归因四条关键路径；所有本地证据均未标记为生产完成，ERP 边界保持桌面网页版。

T01 视觉选型已记录于 `docs/shop-visual-direction-20260911.md`：核对商品密集型目录、纸艺全球路线和编辑型多品类陈列三种方向，选择“v2 编辑型多品类陈列 + 商品密集型目录”的组合；旧瓷器精品主题明确退役。桌面使用右图左文渐隐，390px 使用图文上下分区，生成图不绑定 catalog SKU 或承载价格、库存、折扣与物流承诺。

T03 首页主视觉经 Playwright 截图人工复核后修正真实视觉缺陷：桌面文案区增加浅色渐隐底并收紧标题宽度，防止深色商品背景吞掉尾字；390px 改为顶部 150px 完整素材与下方实体文案区，不再用 42% 透明图叠字。修复后资源与布局 Playwright 14/14 再次通过，桌面标题完整、移动素材清晰且无横向溢出，证据 `/tmp/map-visual-assets-v2-layout-fix-20260911/`。截图中的分析同意错误弹窗来自本次后端未启动，不能作为业务 API 联调证据。

### 2026-09-11 T03 Shopfront consent 非遮挡面板

Shopfront 首次分析同意提示已从 fixed 覆盖式对话框改为文档流内的非模态面板：1440/390 均不覆盖商品卡、购物车操作或 checkout 表单；保留 `role=dialog`、`aria-modal=false`、标题/说明关联、错误播报、键盘 Escape、焦点进入与恢复、可见焦点和 44px 操作区。首次面板按 Escape 等价于本地“继续且不采集”，不写入同意回执；不默认勾选，不把继续浏览当成同意。既有 consent 状态机仍保持“明确同意后才采集、可随时撤回、未同意或 403/故障 fail-closed”。

独立契约为 `node MAPstore/webfront/apps/shopfront/src/components/analytics-consent-ui.contract.mjs`，真实隔离服务验收为 `node MAPstore/webfront/apps/shopfront/acceptance/t03-consent-ui.runner.mjs`，覆盖 1440/390 的故障→继续浏览→同意→撤回；runner 自动申请独立 API/Vite/浏览器入口端口并清理自启动进程，透明测试代理只转发真实请求，不使用 `route.fulfill`、业务 mock、真实扣款或部署。证据输出 `/tmp/map-t03-consent-ui-<timestamp>/evidence.json`。本项未修改搜索、列表、分页、PDP、T02 runner、ERP 或后端。

本次独立契约与 Shopfront typecheck 通过；真实 Chrome 已确认 1440px consent 面板为文档流、商品卡不相交、无 viewport overlay、无横向溢出且故障时 analytics 保持关闭，证据 `/tmp/map-t03-consent-ui-debug-20260911/evidence.json`。最终完整 runner 因隔离 harness 可信端口 `8837` 被占用而未启动，证据 `/tmp/map-t03-consent-ui-final-attempt-20260911/harness.log`；恢复后的真实 POST 同意/撤回本次未宣称通过，未使用 mock 或 `route.fulfill`。

动态端口 runner 已修正为每次自动申请独立 gateway、Order、Vite 和浏览器入口，并清理自启动进程；每个视口/流程独立收集失败后继续执行全部 1440/390 case。consent 面板关闭时优先恢复实际触发元素；触发元素失效或不可见时回退到可见的“分析偏好”入口，不落到 body。完整证据输出 `/tmp/map-t03-consent-ui-<timestamp>/evidence.json`。

最终动态端口真实隔离验收退出码 `0`：gateway `49631`、Order `49632`、Vite `49633`、浏览器入口 `49634` 均由 OS 自动申请并在 runner 结束时清理。1440/390 商家店铺、购物车 1440、checkout 390 共 `42/42` checks passed：首次故障/未同意保持 analytics 关闭且不遮挡，继续浏览不伪同意；恢复后真实 consent POST `200` 才开始采集，撤回后真实 POST `200` 停止采集并同步第二标签；Escape 关闭和入口焦点恢复通过。UI 契约通过；typecheck 被范围外既有 `src/components/layout.tsx:362` 的 `HTMLElement.disabled` 错误阻断，本次未修改该文件。最终证据 `/tmp/map-t03-consent-ui-focus-final-20260911/evidence.json`。

T02/T06 PDP 截图人工复核后改进共享缺图状态：不生成或伪造商品图片，缺图/加载失败容器改为受控纹理、内框和圆形商品首字母标记，并保持父级 `role=img` 只以真实商品名称作为可访问标签；有图加载路径不变。组件测试 1/1、Shopfront typecheck 和 T06 自包含真实旅程 38 checks 均通过，新证据 `/tmp/map-t06-complete-vertical-1789126777957/`；桌面/390px 截图人工确认缺图层级清晰且无横向溢出。

Alembic 并行迁移标识冲突已结构化解除：marketplace identity 保持 `0203`，尚未部署的 order content attribution 使用 `0203b`，无 schema 操作的 `0204` merge 同时依赖两者；`alembic heads` 当前唯一输出 `0204`，history 明确显示两个分支均从 `0202` 汇入。全新空库、旧状态、适用降级与备份恢复均已在随机本地 PostgreSQL schema 通过，机器证据见 `/private/tmp/map-t17-migration-release-20260911/release-manifest.json`；不据此声称生产备份、部署或生产放行。

### T15 店铺活动编排纵切（2026-09-11）

T15 将已有订单促销规则与 Catalog 真实集合、市场范围、活动起止时间和资格条件连成一条 fail-closed 链路。ERP 的“店铺活动编排”是桌面入口，Shopfront 仅展示 Order/Catalog 服务端确认的当前可用活动；过期、未开始、无集合成员、市场不符、登录/会员资格不足的活动不会展示，也不会在结账求值时产生折扣。活动规则带 `version`，过期编辑器提交返回 `409`，不覆盖新版本。Shopfront 买家端继续支持桌面和移动浏览，ERP 不提供手机产品或手机验收。

真实验收入口：`node backend/tests/t15_storefront_activity_runner.mjs`。该 runner 启动隔离真实 ASGI 服务、Shopfront/ERP Vite、Chrome Playwright，覆盖 1440px、390px、ERP 桌面、租户隔离、活动时间/市场过滤和版本冲突；不使用 `mock`、`route.fulfill`、部署或真实扣款。

### T06 完整真实纵切验收更新（2026-09-11）

- T06 专属隔离 runner 已覆盖真实 Catalog marketplace、Shopfront 与 Order/quote 服务链路，使用两商家临时 SQLite 数据和真实 ASGI 服务网格；未使用 `route.fulfill`、业务 mock、扣款、部署或提交。
- 买家类目页已修复为调用真实 `/v1/shop/marketplace/products?category=...`，由 Catalog 服务端执行跨商家类目过滤、计数与分页；此前错误调用单店 `/v1/shop/products` 导致类目页空列表。
- 真实 Playwright 使用系统 Chrome 验收 1440px 与 390px：首页、精确 SKU 搜索、类目、长标题/缺图 PDP、规格选择、精确 SKU 加入真实本地购物车、报价失败、失效 SKU、空目录、第二商家卖家上下文和无横向溢出；38 项断言通过。
- 最终证据：`/tmp/map-t06-complete-vertical-1789124537937/evidence.json`；服务启动和浏览器进程由 runner 自动清理。

### T15 活动编排最终验收补充（2026-09-11）

- 正式修复 `MAPstore/services/shop_erp/promo_rules_api.py` 的 FastAPI `Query` 导入，模块导入与活动规则聚焦测试通过；未使用 runner monkeypatch。
- 补齐活动集合查询及 Order 客户端正式导入，Shopfront 使用真实 `grid` 活动绑定，ERP 使用正式 `/v1/erp/shop/promo-rules/activities` 路由；过期、未开始、无市场资格和集合失配均 fail-closed。
- 自包含真实验收命令：`node backend/tests/t15_storefront_activity_runner.mjs`。本轮通过 API/Shopfront/ERP 自动启动、真实隔离数据、Shopfront 1440/390、CA→US 市场切换、两商家隔离、ERP 桌面活动列表及 stale version 409；无 mock、`route.fulfill`、部署或真实扣款。

### T17 迁移链最终发布门禁（2026-09-11）

### T17 head 0208 历史 Support RLS 规范化修复（2026-09-12）
- 已定位历史 `support_messages` 阻断：PostgreSQL `pg_policies` 的 deparse 会给 `current_setting(...)` 等函数表达式补充 `::text`，并可能补充 Support 表的 schema qualification；旧比较器只处理简单列 cast，导致语义等价的历史策略被误判为 definition mismatch。
- Support policy fingerprint 现在只规范化已知无害的 PostgreSQL display cast、大小写/空白及原子比较括号，并仅接受已知外层 `support_messages.ticket_id` 的限定名；其他表名或列限定不会被抹除。`AND`/`OR`/`EXISTS`、租户字段、字面量和未知策略仍逐项参与比较，真实租户隔离语义不同继续 fail-closed。
- 新增真实 PostgreSQL 用例覆盖：等价旧 `support_messages` 定义会被识别并替换为买家/卖家双租户策略；`OR true` 与攻击者租户定义会被拒绝。针对性 PG 测试先行，随后只执行一次完整 T17 `0208` gate；目标 manifest 为 `/private/tmp/map-t17-migration-release-0208-final3-20260912/release-manifest.json`。

- 修复真实 PostgreSQL 从历史 `0191` 到 head `0208` 时，Support 会话 schema 重复创建 `support_tickets.tenant_isolation` 的阻断。Support upgrade 现在只在发现已知旧版通用租户策略且定义完全匹配时替换为买家/卖家双租户策略；已存在的目标策略必须逐项匹配 `USING`/`WITH CHECK`，未知策略、重复策略或定义不符均 fail-closed。
- `0208` 的 `erp_t15_signal_outbox` RLS 同样采用策略定义指纹校验与 ownership marker；upgrade 可安全复用定义匹配的策略，downgrade 只删除本迁移创建且当前定义仍匹配的策略，不删除复用或外部修改的对象。
- 新增 `test_0208_policy_guard_is_definition_checked_and_ownership_aware` 针对性迁移测试；Support RLS 针对性 PG 用例为 `4 passed`，覆盖 PostgreSQL deparse cast 的等价旧定义、`OR true`/固定攻击者租户定义、重复校验以及错误外层表限定的 fail-closed。唯一一次 final4 完整 gate 已运行到 `0208`，并在最终 head 断言处保持 `gate_passed=false`：`marketplace_offers` 缺少 `match_basis`、`match_evidence`、`version` 三列。证据为 `/private/tmp/map-t17-migration-release-0208-final4-20260912/release-manifest.json`，不代表生产部署或生产备份。

- 复验发现并修复了未部署保存搜索 migration 与 release merge 共用 `0204` 的 revision 冲突：保存搜索迁移改为唯一 `0204s`，父级为 `0203`、`0203b`；无 schema 的 `0204` merge 同时合并三条分支。保存搜索 DDL 与业务行为未改动，Alembic 现在保持单一 head `0204`。
- 同轮 fresh PostgreSQL 复验还暴露共享 RLS SQL 的中文行注释会被非 UTF-8 psycopg2 client 拒绝，导致空库在初始迁移链中止；迁移模板注释已改为 ASCII，`0001` 仍在执行前去除 SQL 行注释作为防线，RLS 操作本身不变，并由迁移测试覆盖。
- 本轮最终同步记录：保存搜索迁移使用唯一 revision `0204s`，由无 schema 操作的 `0204` merge 合并为单一 head；195 个 migration revision 无重复，`backend/tests/test_alembic_revision_scan.py` 为 `6 passed`。本机 PostgreSQL 隔离 schema 已验证 fresh base→`0204`、历史 `0191`→`0204`、`0203`/`0203b`/`0204s` 两分支合并、适用 downgrade、不可安全 downgrade 的 fail-closed、custom `pg_dump`→`pg_restore` 及恢复后版本/关键对象一致；临时 `t17_*` schema 已清理。证据见 `/private/tmp/map-t17-migration-reverify-pass-20260911/release-manifest.json` 与 `/private/tmp/map-t17-migration-reverify-pass-20260911/restore-schema-check.json`。本次仅为 `127.0.0.1:55439/postgres` 的本地演练，未完成生产备份、未部署、未删除真实环境数据。

- 为保持已部署语义，marketplace identity migration 保留 revision `0203`；尚未部署的 order content attribution migration 文件改名为 `20260911_0203b_order_content_attribution.py`，仅将 revision 标识改为 `0203b`，schema 与业务 SQL 不变；新增无 schema 操作的 `0204` merge-only revision，`down_revision=("0203", "0203b")`。
- `0192` 的向前迁移对已存在的 `tenants.commerce_kind`、约束和索引做条件检查，避免全新空库在历史路径重复加列；不改历史 revision 标识或已部署业务语义。
- 真实本地门禁命令：`T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. ./.venv-test/bin/python backend/scripts/t17_migration_release_gate.py --output /private/tmp/map-t17-migration-release-20260911`。结果：通过；`heads` 唯一为 `0204`；fresh base→0204、旧 0191 状态→head、两分支对象、适用 downgrade、pg_dump/restore 和恢复后对象复验全部通过。
- 机器可读证据：`/private/tmp/map-t17-migration-release-20260911/release-manifest.json`；其中 `production_backup_completed=false`、`deployed=false`、`real_environment_data_deleted=false`。本地随机 schema 已清理，结果不代表生产备份或生产部署完成。

### T17 head 0210 Marketplace Offer identity schema repair (2026-09-12)

- 新增独立迁移 `0210`，父版本为 `0209`，修复 `marketplace_offers.match_basis`、`match_evidence`、`version` 缺失导致的当前 head schema 阻断。字段严格对齐 ORM 与历史 `0203`：`VARCHAR(24)`、`JSON`、`INTEGER`，全部 `NOT NULL`；旧数据分别按 legacy evidence `''`、`{}`、并发初始值 `1` 回填，迁移完成后清除数据库 server default，应用层默认值仍由 ORM 提供。
- `0210` 对已存在字段逐项校验数据库类型/长度、非空和默认值，只有完全一致才复用；类型、长度、可空性或默认值不一致会 fail-closed。新增字段和 marker 使用 ownership 记录，downgrade 仅删除本迁移创建且定义未被修改的列；预存同名列或 marker 所有权不明时拒绝回滚。
- revision 断言、SQLite 语义回填/负向测试，以及真实隔离 PostgreSQL upgrade/downgrade/预存错误定义负向测试已补齐；T17 gate 当前唯一 head 更新为 `0210`、父版本 `0209`，并增加三列的 PostgreSQL schema assertions。本轮只执行针对性测试，未运行完整回归、未改 T15 文件、未改状态/evidence、未执行 Git、部署或支付。
- T17 gate 的尾部回滚专项不再复用随 head 变化的通用父版本变量；contract 固定断言 `0206/0207`、`0207/0208`、`0208/0209`、`0209/0210` 四组版本对，并分别验证回到各自父版本后再升到 head。最终 head 的 `0210 ownership is ambiguous; refusing downgrade` 仅作为预期 fail-closed，不被归类为旧父版本错误。

### T16 内容导购到真实订单归因与 consent 故障恢复（2026-09-11）

- 内容来源由服务端签发并校验，绑定内容租户、商家租户、商品和精确变体；Shopfront 只传不透明 token，原始 token、客户端金额和支付状态不落库。
- `content → product → add_to_cart → begin_checkout → confirmed order` 已形成真实最小归因闭环；同 slug 两商家、精确 SKU、下架/失效 SKU 均保持租户与商品边界。
- 支付成功只来自服务端确认的 paid Order/provider reference，稳定幂等键避免重复回执放大；失败支付不产生成功事实，退款与 GMV/净额沿用分开口径。
- consent GET/POST 失败保持 analytics off/fail-closed；买家可明确选择“继续且不采集”关闭遮罩，本地 dismiss 不伪装服务器 consent、不补采历史；恢复后可重新明确同意或撤回，撤回后停止后续可选采集。
- Shopfront 真实验收覆盖 1440/390，ERP 仅覆盖桌面 1440；使用隔离真实 API、系统 Chrome 和绝对 Playwright runtime，无 `route.fulfill`、业务 mock、扣款、部署或 git 提交。最终证据：`/tmp/map-t16-content-order-1789126668205/evidence.json`；后端专项 `2 passed`。

### T02 全关键旅程可访问性补充（2026-09-11）

- 新增专属真实 Playwright runner，覆盖 Shopfront 首页、搜索、列表、PDP、店铺、购物车、checkout、订单与售后边界（1440/390），以及 ERP 装修器、活动、售后（桌面 1440）。检查真实键盘焦点、dialog focus trap/关闭恢复、可访问名称、heading/landmark、aria-live、RTL、长文案、reduced-motion、触控区和 checkout 滚动遮挡。
- 实际修复：checkout 将分析偏好与客服入口放入文档流安全栏，避免覆盖地址输入和错误文案；筛选 checkbox 使用 44px 标签触控区；PDP 规格按钮、购物车数量按钮和目的地选择器补齐 44px 触控尺寸。
- 本轮按最小范围补齐 buyer Shopfront PDP 数量步进器、规格选项、报价分页和商家分页的 44px 触控盒模型，让真实商品点击等待 URL/详情 API，并为未登录订单空态补充实际 `h1`。同时系统性修正 T02 runner：每个导航路由等待真实 URL、`networkidle`/真实 loading 状态结束及唯一 `h1` 或明确空/错态，再执行标题、可访问性、触控、焦点和交互断言；失败记录实际 URL、title、heading 和截图，单一路由失败不跳过后续路由或视口。
- 最新一次完整真实 runner 已走完 Shopfront 1440、Shopfront 390 和 ERP 1440，共 `102` 项，`89` 通过、`13` 失败，证据 `/tmp/map-t02-key-journeys-a11y-1789131778653/evidence.json`。剩余失败已如实保留在 `failures`：Shopfront 首页 URL ready 超时、搜索/列表/商家分页按钮仍为 `40x44`、PDP 标题断言、checkout runner 的非法 `:visible` 选择器，以及 ERP 登录 URL 未完成导致的桌面页面连带失败；各项均有实际 URL/title/heading/截图。两次此前失败证据仍保留：`/tmp/map-t02-key-journeys-a11y-1789127662374/evidence.json`、`/tmp/map-t02-key-journeys-a11y-1789131085870/evidence.json`。此次未 mock、未使用 `route.fulfill`、未部署、未提交 Git；ERP 仍严格为桌面网页，Shopfront 才覆盖 1440/390。
- runner：`MAPstore/webfront/apps/shopfront/acceptance/t02-key-journeys-a11y.runner.mjs`；真实服务使用 T06 精确 SKU 隔离 harness，系统 Chrome/绝对 Playwright runtime，无 `route.fulfill`、业务 mock、部署或 git 提交。
### T10 发布历史与恢复 UI 最终验收（2026-09-11）

- ERP 桌面装修器已接入真实发布历史、当前线上与目标版本比较、旧快照恢复和并发冲突恢复提示；恢复沿用既有服务端事务与状态机，成功恢复生成新 revision，失败不会切换发布指针或写成功审计。
- 真实验收范围：ERP 1440px；Shopfront 1440px 与 390px。Shopfront 在恢复后立即读取完整旧快照，正文和商品绑定均来自恢复版本。
- PostgreSQL 回归命令：`COMMERCE_RECEIPT_TEST_URL='postgresql://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. ./.venv-test/bin/python -m pytest -q -o addopts='' backend/tests/test_t10_storefront_read_consistency_postgres.py`，结果 `2 passed`。
- Playwright 真实命令：`T10_RELEASE_HISTORY_EVIDENCE=/private/tmp/map-t10-release-history-20260911 node backend/tests/t10_storefront_release_history_acceptance.mjs`，结果 9 项通过，且 `routeFulfillUsed: false`。
- 证据目录：`/private/tmp/map-t10-release-history-20260911`，包含机器可读 `evidence.json`、ERP 比较截图、Shopfront 390px 恢复截图和服务进程日志。
- 本纵切未使用 mock/`route.fulfill`，未部署、未提交 Git；生产 CDN、生产发布和生产回滚仍未宣称已验证。
### T05 module protocol consistency (2026-09-11)

The single support matrix at `docs/storefront-module-support-matrix.json` is checked against the backend publish registry, ERP editor fields, and Shopfront renderer branches. The four authorable modules are `hero`, `grid`, `collection`, and `rich_text` at schema version `1`; legacy renderer aliases are compatibility-only. Unknown or higher-version modules remain preserved and read-only in ERP, are rejected at publish, and fail closed for buyers. Backend security contract `1 passed`, ERP matrix contract `4/4`, ERP and Shopfront typechecks exit `0`, and real Chrome Playwright passed `6/6` at ERP 1440 and Shopfront 1440/390 with no overflow or runtime/console errors. Evidence and limitations are recorded in `MAPstore/webfront/apps/erp/src/storefront/T05-MODULE-PROTOCOL-STAGE-REPORT-20260911.md`.
### T12 税费/到岸费用一致性最终纵切（2026-09-11）

本轮 T12 P1 收口将公开 `/v1/shop/orders` 的 quote 门禁改为强制：缺失、null、空值和非法 quote 在库存/支付副作用前返回结构化 `422`，旧 quote 或目的地、SKU、数量、币种、费率、税则、费用状态变化返回结构化 `409`；quote 身份还绑定税率、关税率、计税基数、含税标记和免征规则输入。`tax`、`duty` 或 `brokerage` 不是 `confirmed` 且没有有来源金额时返回 `fee_quote_incomplete`，禁止继续收款；当前 brokerage 未接入真实 provider，因此实体订单保守不可结账，不以 DDU 文案替代正式政策与买家确认。Shopfront checkout 保存并提交 `quote_id`，unknown/not_quoted 禁用提交，订单详情逐项显示 `status/source/currency`，不再使用旧 `dduDisclosure` 语义。T12 真实 runner 现覆盖 Shopfront 1440/390 checkout，使用 Playwright headless 浏览器和隔离服务；测试明确记录浏览器启动或服务阻断，不将未进入页面的运行记为通过。

- 真实 quote 现在返回服务端 `quote_id` 和逐项费用事实：item、shipping、tax、duty、brokerage 均携带 `status/source/currency`。未配置税规或未接入 brokerage provider 时保持 `not_quoted/null`，不会显示 0、免费或已含税金额。配送分区的 `brokerage_fee_cents` 为 nullable：缺失表示未报价，显式 `0` 或正整数才是可确认的费用规则；平台配送分区 API 已可读取、写入、更新和撤销该规则并拒绝负数/非整数，对应 quote/order 集成由同一 T12 改动统一接入。
- Shopfront 商品页、购物车、结账和订单详情统一消费服务端确认金额；结账提交携带当前 quote_id，Order 在库存/支付副作用前重算，目的地、精确 SKU、数量或币种变化会拒绝过期 quote 并阻止提交。
- 真实隔离验收覆盖两商家、US/CA 两市场、DE 不可配送、1440px 与 390px Shopfront；结果为 12 checks、6 次真实 quote 请求，`routeFulfillUsed:false`。
- `test_shop_tax_api.py` 的五个下单旧用例现先调用真实 `/v1/shop/quote`，把相同商品、国家、数量和币种的服务端 `quote_id` 带回订单请求；由于当前真实 brokerage 仍为 `not_quoted`，五个订单场景均明确断言 `fee_quote_incomplete`，并验证无订单、库存或 Stripe 调用副作用。未放宽 `quote_required`/`not_quoted` 门禁。保留修复前 `264 passed, 5 failed` 历史；同一完整 SQLite/API 组合修复后为 `269 passed, 0 failed, 0 skipped, 8111 warnings`，日志见 `/private/tmp/map-shop-backend-release-final-20260911-rerun-sqlite.log`，最终证据见 `/private/tmp/map-shop-backend-release-final-20260911/evidence.json`。
- 真实浏览器命令：`T12_LANDED_COST_EVIDENCE=/private/tmp/map-t12-landed-cost-20260911 node backend/tests/t12_landed_cost_real_playwright.mjs`；证据目录为 `/private/tmp/map-t12-landed-cost-20260911`。
- 本项无 mock/`route.fulfill`、不扣款、未部署、未提交 Git；生产物流/税务 provider、生产 SLA 和生产回滚仍未验证。
### 后端整合回归旧测试契约同步（2026-09-11）

后端整合回归中发现的 3 个旧测试契约问题已仅在测试侧同步当前真实契约：两个 `test_fulfillment_saga.py` 的 Order client fixture 现在提供真实履约路径要求的 `order_detail` 订单明细、目的地和实物销售快照；`test_refund_money_safety.py` 保留原有退款成功、状态、provider refund id、幂等调用、订单状态及持久审核人断言，并补充当前 `_refund_snapshot` 返回的审核时间和 `audit` 摘要断言。未修改业务实现、未删除行为断言。该同步随后使用上一轮完全相同的 SQLite/API pytest 组合复跑；本地结果仅代表测试环境，不代表生产部署、第三方支付或退款。

履约 fixture 的后续运行环境同步同样仅在测试侧完成：两个 saga 用例接入现有 `conftest.py` 的真实 in-process service mesh，在隔离 Catalog owner 库创建 Product/ProductVariant 记录；`validate_fulfillment_goods` 随后通过真实 `/internal/catalog/products-brief` RPC 读取对应商品，未 stub/monkeypatch Catalog 响应，未改变履约状态机。

### T13 后端交易、履约与售后一致性收口（2026-09-11）

T13 后端本轮完成一致性收口记录，详见 `docs/shop-development-t13-backend-consistency-20260911.md`。现有 Order/Catalog owner 实现已通过支付 webhook 持久幂等与 payload mismatch、provider 金额/币种逐分核验、未知支付 fail-closed、SKU 并发库存预占/释放、`ShipmentItem` 部分发货、累计部分退款/退货状态机、金额守恒及多商家隔离回归；事件和客户端金额不作为钱款权威。后端契约回归 `47 passed`，T16 归因后端回归 `2 passed`；隔离本机 PostgreSQL 并发库存、交易事实/退款回执唯一性与商家隔离、跨库回执读取分别 `1 passed`。本轮未发现需要额外改写的后端缺陷，因此未改后端源码或测试。真实支付提供商、承运商生产回调、部署和真实扣款仍未验证；ERP 仍仅桌面网页版，Shopfront 才支持移动浏览器。

### T15 后端异常可定位性纵切（2026-09-11）

新增 `backend/app/observability/shop_t15_signals.py` 作为商城异常结构化日志、审计
和指标适配层，使用版本化 `shop.t15.exception.v1` 契约覆盖搜索错误、运费/税费报价
失败、店铺发布失败/冲突和付款状态未知。事件只允许安全错误码、`request_id`、
`correlation_id` 及可用的租户/商家/市场标识；不记录凭据、PII、完整请求或支付载荷。稳定
`dedupe_key`（未提供时为请求与异常种类）让同一重试不重复放大日志、审计或内部计数。
去重使用线程安全的进程内有界 TTL 缓存：默认最多保留 10,000 条、TTL 300 秒，
可通过 `T15_DEDUPE_MAX_ENTRIES`、`T15_DEDUPE_TTL_SECONDS` 或 emitter 构造参数调整；
TTL 内稳定键只发一次，过期后允许再次发出，容量达到上限按最早进入顺序确定性淘汰，
并提供显式过期清理。时钟可注入测试，不会因重试无限增长内存。该缓存只做单进程降噪，
不声称跨 worker exactly-once；生产共享 outbox/Redis 去重仍是外部后续依赖。指标只使用
低基数 operation/error_code 标签，默认实现为无外部依赖的进程内适配器。

聚焦测试：
`PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_exception_observability.py`，结果 `8 passed, 2 warnings`；警告为既有 Pydantic/Starlette 依赖弃用提示，无业务失败。
已实际接入四个业务出口：Catalog `GET /v1/shop/products` 的数据库/服务异常、Order `/v1/shop/quote` 的运费/税费失败、ERP-owned
`/internal/erp/storefront/pages/{page_id}/publish` 的发布失败与 `409` 冲突、Shopfront
`/v1/shop/orders/{order_id}/pay` 的付款状态未知。真实业务路径聚焦测试结果为
`4 passed, 249 warnings`，适配器契约测试为 `8 passed, 2 warnings`；正常成功路径不
发异常信号，同一请求/稳定去重键重试不重复放大。Catalog 搜索空结果、输入边界 4xx、
店铺/分类未找到不发异常信号；搜索原文与异常详情不进入日志、审计或指标。仍不宣称
生产已接入日志采集、告警平台或
跨进程去重；完整边界见 `docs/shop-development-t15-exception-observability-20260911.md`。

### T10 发布调度后端幂等与并发收口（2026-09-11）

`MAPstore/services/shop_erp/storefront_publishing.py` 已补齐同一租户/页面、目标 release 或 source draft revision、预期线上 revision、发布时间和恢复配置相同的调度重试幂等：重试返回原父/子调度，不重复创建 immutable release 或 schedule；取消后的任务仍需新的显式提交。既有页面锁、条件状态写、预期 published revision、父任务执行条件、409 conflict 审计、租户隔离和 release 历史语义保持不变，未新增迁移。

最终真实隔离数据库回归：SQLite `17 passed`；随机 schema 本机 PostgreSQL `6 passed`；按前序要求重跑 T16 `2 passed`。首轮 SQLite 的 `15 passed, 2 failed` 是旧测试夹具缺少已发布 storefront site，已仅修正夹具；首轮默认沙箱 PostgreSQL 是本机连接权限错误，受控本机重跑后 `1 failed, 5 passed` 的旧重复调度断言已改为幂等契约，最终 `6 passed`。早期 T10 release-diff 进程失败和 SQLite DDL 失败记录保留。完整范围、命令、改动文件、证据与未验证边界见 `docs/shop-development-t10-scheduling-idempotency-20260911.md`；本项未部署、未扣款、未使用 mock、未提交 Git。
### 2026-09-11 T03 ERP buyer 390 预览卡死修复

针对 T03 真实视觉 QA 发现的 P1：ERP 桌面装修器在真实 `POST /v1/erp/storefront/pages/{page_id}/preview` 返回 `200` 后，buyer 390 预览 iframe 可能只显示 Shopfront 的 `Loading storefront preview...`。修复仅涉及 ERP storefront editor/preview 前端：挂载 iframe 前先用 ERP 当前同源 API 读取响应中的真实 `data_url` 快照；iframe 以页面、preview token 和 buyer 设备为生命周期 key；通过同源共享渲染器的 `[data-storefront-preview]` 标记判断 ready；frame load/error 或 10 秒未 ready 时 fail-closed 显示“买家预览暂不可用，未显示旧内容。”并提供重新加载。切页、刷新和草稿内容变更会清除旧 iframe 状态。没有修改 Shopfront、后端、migration、security，也没有把 390px 作为 ERP 手机版；它仍是桌面 ERP 内的 buyer Shopfront 移动预览。

专属契约检查为 `npm run verify:storefront-preview --workspace=@map/erp`。真实验收脚本为 `MAPstore/webfront/apps/erp/src/storefront/storefront-preview-reliability.playwright.cjs`，要求隔离真实 API 与 ERP Vite、系统 Chrome、无 `route.fulfill`/mock；覆盖真实成功内容、撤回后的失败态、editor reload、真实切页及 console/page error，证据输出到 `/private/tmp/map-t03-erp-preview-*.json`。本修复不代表生产部署、真实支付或生产验收。
T03 ERP buyer 390 预览修复已在真实隔离服务完成：ERP 先读取真实 preview `data_url` 快照，再挂载按页面、preview 和 buyer 设备隔离的 iframe；同源 ready/兼容渲染条件、load/error、10 秒超时和重试态避免 HTML shell 长期停留在 `Loading storefront preview...`。最终专属契约通过，ERP typecheck 通过；真实 Chrome Playwright `7/7` 通过，覆盖合法内容渲染、POST/frame/snapshot 三段真实请求 `200`、390 buyer 预览、撤回失败态、刷新、切页和无 unexpected console/page error。证据 `/private/tmp/map-t03-erp-preview-fix-final-20260911.json`。撤回场景的真实 frame `404`/CSP 控制台信号作为预期失败记录，未掩盖应用错误；未修改 Shopfront、后端、migration/security，不代表生产部署或生产验收。
T02 Shopfront 触控尺寸专项（2026-09-11）：已修正搜索/类目结果目录与商家目录分页的真实交互控件。目录上一页/下一页统一使用 `.marketplace-pagination-button`，实际元素 `min-width/min-height:44px` 且采用 border-box；类目导航链接也保留至少 44px 高度和宽度，长文案可自然撑开，不使用透明伪元素欺骗尺寸。桌面密度、键盘焦点、RTL 与 390px 溢出规则保持不变。聚焦组件测试 `5/5`、Shopfront typecheck 通过；真实隔离服务 Playwright 对搜索页和类目页在 1440/390 共 4 个视口实测分页按钮均为 `44x44` 且无横向溢出。T06/T07 真实夹具的商家目录均返回空态，未产生分页控件，因此商家分页尺寸仍记为未验证；没有用 mock、`route.fulfill` 或空态冒充通过。T02 全量 runner 的历史 `40x44` 失败证据继续保留；本轮未部署、未扣款、未使用 git。

### 2026-09-11 T03 Shopfront 客服浮动入口安全区

针对真实 390px 购物车抽屉、购物车页和 checkout 中客服浮层靠近商品数量/结算控件的 P1，Shopfront 现在在 `/cart`、`/checkout` 或购物车抽屉打开时，将客服入口迁移到文档流安全栏；普通首页、搜索、类目和 PDP 仍保留右下角 fixed 入口。安全栏不覆盖输入、按钮或抽屉内容，入口与文字按钮保持至少 `44x44`，具备原生键盘焦点。ERP、CartProvider、购物车焦点恢复、搜索、PDP、consent、后端均未修改。

专属结构契约为 `node MAPstore/webfront/apps/shopfront/src/components/support-floating-layout.contract.mjs`；真实验收 runner 为 `node MAPstore/webfront/apps/shopfront/acceptance/t03-support-floating-layout.runner.mjs`，启动真实隔离 API 与 Shopfront Vite，使用系统 Chrome Playwright 在 1440/390 检查首页、购物车页、checkout、购物车抽屉的 placement、44px 尺寸、键盘可达、与页面控件无几何重叠、抽屉关闭焦点回归、横向溢出及 runtime/console error，并生成 `evidence.json` 与截图。禁止 `mock`/`route.fulfill`；本项不部署、不扣款、不执行 Git。

最终真实验收 `40/40` 通过，runtime errors `0`、console errors `0`；证据为 `/tmp/map-t03-support-floating-layout-final-20260911/evidence.json`，截图覆盖 1440/390 首页、购物车页和 checkout，抽屉安全区迁移与关闭焦点回归包含在同一证据中。

### 2026-09-11 T03 Shopfront 分析偏好移动端安全栏修复

针对最终视觉复核发现的唯一明确 P1：390px 商家店铺页“分析偏好” fixed 入口压住商品标题，Shopfront 移动端现在将全局工具容器放入页面顶部文档流安全栏；`AnalyticsConsentPreferences` 入口在移动端改为 `position: static`，保持可发现、至少 `44x44`、键盘焦点可见、点击打开偏好，原有明确同意、撤回、跨标签同步和 fail-closed 规则不变。桌面入口继续使用 fixed 定位，并通过真实 bounding box 检查不覆盖商品卡。SupportWidget、cart、搜索业务、PDP、ERP 与后端未修改。

契约命令为 `node MAPstore/webfront/apps/shopfront/src/components/analytics-consent-ui.contract.mjs`，结果通过；Shopfront typecheck 命令为 `npm --prefix MAPstore/webfront/apps/shopfront run typecheck`，结果通过。最终一次真实动态 API + Chrome Playwright 证据为 `/tmp/map-t03-consent-ui-1789141695784/evidence.json`：店铺 1440/390、购物车 1440、checkout 390 的 `62/62` 布局与 consent 检查通过，runtime errors `0`、unexpected console errors `0`；390 店铺入口 `x=16,y=186,w=358,h=44`，主内容 `y=239`，首个商品卡 `y=688.3`，无覆盖。新增 search 390 用例在等待真实搜索页 consent 错误态时超时，已如实保留失败证据，未伪报通过或无界重试。预期的初始 consent GET 中断和真实缺图 `404` 信号记录在 `expectedConsoleErrors`，未混入 unexpected console errors。截图位于 `/tmp/map-t03-consent-ui-1789141695784/`。

冻结后的完整前端 `verify-shop-development` `scope all` 已统一通过：实际 `60/60` 组，其中 `56 unit + 2 typecheck + 2 build`，无未执行组。新机器报告为 `/tmp/map-shop-luna-full-release-final-20260911-v3.json`。输出中的警告仅为测试环境 Vite WebSocket 绑定 `EPERM` 和依赖重新优化提示，无业务失败；该结果不替代真实服务、生产部署或支付验收。本轮仅更新文档，未部署、未执行 Git。

### 2026-09-11 T03 Shopfront 购物车抽屉视觉层级

`CartDrawer` 现在使用独立的 surface/overlay 层级：全屏 scrim 位于后层，抽屉面板是明确不透明的白色表面，桌面最大 512px、390px 占满宽度，并通过边界、反向阴影、header/footer 阴影与独立商品分组建立视觉边界。分组结账按钮使用次级 outline，底部复核购物车保留唯一 primary CTA；关闭按钮和数量操作继续保持至少 44px。新增 `cart-drawer-visual` 契约与真实隔离服务 Playwright runner，覆盖 1440/390 的真实商品、金额、层级、scrim、横向溢出与焦点恢复；未修改 CartProvider、焦点逻辑、SupportWidget、搜索、PDP、consent、ERP 或后端。

契约命令为 `node MAPstore/webfront/apps/shopfront/src/lib/cart-drawer-visual.contract.mjs`；真实验收命令为 `node MAPstore/webfront/apps/shopfront/acceptance/t03-cart-drawer-visual.runner.mjs`，最终真实 Chrome Playwright `28/28` 通过，视觉契约 `ok`，既有 CartDrawer 行为契约 `1/1` 通过，runtime errors `0`、console errors `0`；证据与 1440/390 截图输出在 `/tmp/map-t03-cart-drawer-visual-final-20260911/`。禁止 `mock`/`route.fulfill`，不部署、不扣款。

T03 Shopfront PDP 缺图与长标题首屏层级收口（2026-09-11）：共享 `Img` 的缺图/加载失败状态现在明确显示“暂无商品图片”和真实商品名称可访问标签，仅保留非商品化首字母标识，不生成或伪造商品图、认证、库存或费用事实；有图继续使用真实 `src` 与 `object-contain`。PDP 主图采用稳定 1:1 画幅，标题按字内断行，卖家、价格/币种、Offer、目的地配送与费用摘要拥有稳定语义边界；PDP 触控控件保持至少 `44x44`，主图和信息列增加 1440/390 无水平溢出的布局约束。聚焦契约为 `node MAPstore/webfront/apps/shopfront/src/components/pdp-visual-hierarchy.behavior.test.mjs`，其 `13/13` 通过，Shopfront typecheck 通过；本次真实隔离 Playwright 在服务绑定阶段失败，未生成截图或 `evidence.json`，失败日志为 `/tmp/map-t03-pdp-visual-hierarchy-20260911/harness.log` 与 `/tmp/map-t03-pdp-visual-hierarchy-20260911-retry/harness.log`。完整范围和验收边界见 [T03 PDP 视觉层级报告](docs/shop-development-t03-pdp-visual-hierarchy-20260911.md)。本项未修改搜索、consent、T02 runner、ERP 或后端；未部署、未扣款、未使用 mock。

T03 PDP 缺图占位与字体稳定性最终视觉验收（2026-09-11）：仅在 PDP 阶段包含现有 `[data-image-placeholder="true"]` 时，通过 `marketplace.css` 将缺图媒体状态在桌面收敛为 `360–440px`、`390px` 收敛为 `160px`；390px 仅将真实配送/费用摘要排到价格之后、Offer 之前并压缩缺图路径间距，不隐藏或删除标题、卖家、价格、选项、费用或其他内容，让真实信息更早进入首屏；有图阶段仍保持原有 1:1 与 `object-contain`，没有生成或伪造商品图。仓库无本地字体资源，已移除不可达的 Google Fonts 远程依赖，PDP 使用可靠系统 fallback；runner 对 `document.fonts` 执行有界 4 秒等待，记录字体状态、失败请求及 computed `font-family`，超时直接失败。现有 PDP 契约 `13/13` 通过，Shopfront typecheck 退出码为 `0`；本次动态端口真实 Chrome Playwright 字体阶段通过，但 390px 缺图 PDP 的目的地/费用摘要首屏断言仍失败，完整 evidence、font snapshot 和新截图目录为 `/tmp/map-t03-pdp-visual-hierarchy-font-stable-final-20260911/`。本项仅修改 Shopfront 字体入口、PDP 专属 CSS、既有截图 runner、README 与视觉报告，不改 `shop.tsx`、`ui.tsx`、checkout、订单、搜索、consent、cart、ERP 或后端。

T03 PDP 真实浏览器 runner 修正（2026-09-11）：`t06-complete-vertical.runner.mjs` 与隔离 harness 不再使用固定 `5827/8827` 端口；runner 通过本机 `127.0.0.1:0` 申请 Shopfront 端口，harness 在未显式提供端口时同样申请空闲 API 端口，并按进程组清理自己启动的 harness、Vite 与 Playwright 子进程。PDP runner 新增有图/缺图/长标题在 1440/390 的 1:1 画幅、`object-fit:contain`、卖家/价格/配送摘要、可见控件 `>=44x44`、标题不溢出、水平溢出和 runtime/console error 断言；Beta 夹具的 `/store/products/catalog/electronics.png` 仅是仓库静态资源加载验证，不代表商品实拍、认证、库存或价格事实。最终真实隔离 Chrome Playwright `70/70` 通过，动态 API/Shopfront 端口为 `64543/64542`，最终截图和 `evidence.json` 位于 `/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/`；本项仍不使用 `mock`/`route.fulfill`、不部署、不扣款。

### 2026-09-11 T03 Shopfront 缺图 i18n 与筛选字段语义修复

共享 `Img` 的缺图/加载失败可见文案已接入现有 i18n：英文为 `Product image unavailable`，简体中文为 `暂无商品图片`，其余目标语种沿用既有异步字典缺词回退英文；占位容器的 `aria-label` 继续使用调用方传入的真实商品名，不生成商品图。目录筛选的类目、品牌、属性、属性值、币种、库存、评分、价格区间和排序控件现在均有唯一 `id` 与可见 `label` 关联，筛选清除动作改名为 `Clear filters`，评分/价格的空选项改为字段化的 `Any rating`/`Any price`，不改变既有 URL 参数和硬筛选逻辑。

聚焦组件契约：`ui-image.behavior.test.mjs` `1/1`、`pdp-visual-hierarchy.behavior.test.mjs` `13/13`、`catalog-controls.accessibility.contract.mjs` `13/13`；Shopfront `typecheck` 通过。真实动态端口 Chrome Playwright：T03 搜索 `38/38`，T06 首页/PDP 纵切通过，截图与证据分别位于 `/tmp/map-t03-i18n-filters-final-20260911/` 和 `/tmp/map-t03-i18n-filters-pdp-final-20260911/`，覆盖 1440/390 英文缺图与筛选行。视觉分诊中“英文中文缺图文案”和“无字段 View all”两项已解决；历史基线截图中的其他浮层、内容密度问题不在本次范围内。本次限定只改 Shopfront 组件、i18n、组件测试和文档，不改全局 CSS、搜索结果/推荐分区、PDP 尺寸布局、consent、cart、ERP 或后端；不使用 mock/`route.fulfill`，不部署、不扣款、不执行 Git。

### T14 售后决定理由完整性与跨库幂等（2026-09-11）

Order 退款/退货内部 RPC 的 `decision_reason` 现为必填非空字段，首尾空白会被清理，
超过 1000 字符或全空白直接拒绝。Order 在 `RefundRequest`/`ReturnRequest` 持久化理由
和 `decision_operation_key`；同一操作键、状态和理由重放返回幂等结果，矛盾理由或
重复终态 fail-closed 为 `409`。ERP 以稳定 `erp:{kind}:{request_id}:{action}` 键调用
Order，并把相同键写入 `ErpAuditEvent` 的 metadata 与 after 快照；ERP 审计提交失败
返回可重试 `503`，重试只补缺失审计。审计不保存支付载荷，历史空理由记录不猜补。
迁移 `0206` 从当前 `0205` 单头继承，仅新增 Order 售后字段；聚焦 SQLite/本地
PostgreSQL 验收、测试清单与未部署边界见 `docs/shop-development-t14-backend-closeout-20260911.md`。

### 2026-09-11 T03 PDP 390px 缺图首屏最终验收

缺图 PDP 在 390px 仅保留 `120px` 紧凑媒体状态；真实标题、卖家、价格、目的地与费用摘要均保留并进入 `390x844` 首屏，规格与 Offer 仍完整存在于后续内容。有图 PDP 未改变，继续保持 `1:1` 与 `object-contain`。真实动态端口 Chrome Playwright 完整验收 `72/72` 通过，覆盖 1440/390 首页、搜索、类目、缺图长标题 PDP、有图 PDP、精确 SKU、购物车、报价失败、失效 SKU、空类目与商家隔离；无横向溢出、runtime errors `0`、console errors `0`。

本轮 runner 对字体执行有界 4 秒等待，`document.fonts.status` 均为 `loaded`，失败字体请求为空，并记录 PDP bounding boxes。390px 缺图关键坐标为：stage `288–408`、title `424–544.625`、seller `552.625–586.625`、price `598.625–650.625`、destination/fee `650.625–788.625`。证据与新截图位于 `/tmp/map-t03-pdp-visual-hierarchy-final-20260911/`。未使用 mock/`route.fulfill`，未生成或伪造商品图，未部署、未真实扣款、未执行 Git。

### Checkout pending behavior regression guard (2026-09-11)

`CheckoutPage` now treats a current response with missing or partial `tax`, `brokerage`, or `charges` facts as `not_quoted` instead of dereferencing an absent fee object. The fee panel keeps real shipping facts only, shows the existing incomplete-quote prompt, suppresses an unverified total, and keeps both the button and submit handler fail-closed until a complete server quote is present. Pending/legacy envelopes remain references only and do not supply fee facts. The pending-checkout behavior suite covers a complete quote, no quote, missing charges, partial charges, and a pending order response without fee fields; no mock, `route.fulfill`, payment, deployment, or Git is involved.

### T12 final real Playwright acceptance (2026-09-11)

The final isolated T12 run completed `24/24` checks with `6` real server quotes. It exercised the Shopfront through a real Vite proxy and service harness at both `1440px` and `390px`, plus real create-order requests for missing, null, empty, stale, destination-changed, quantity-changed, currency-changed, SKU-changed, tax-rule-context-changed, and `not_quoted` fee cases. Every rejected request returned structured `409/422` without an `order_id`; `routeFulfillUsed` was `false` and no payment was attempted. The runner uses the absolute Playwright runtime, `channel: "chrome"`, dynamic localhost ports, and independent writable `/private/tmp` HOME/XDG/user-data directories which are cleaned after the run. Evidence and screenshots are in `/private/tmp/map-t12-strict-final-20260911-v6`. The real fixture has no complete brokerage quote, so the confirmation/no-payment path is explicitly not claimed and no mock provider was introduced.

### T12 Shopfront postfix（2026-09-12）

Shopfront now validates the server-shaped 64-hex `quote_id` before enabling or submitting checkout, treats fee facts as explicit `confirmed`/`not_quoted`/`unknown` records with source and currency, and renders order charge snapshots without the legacy `dduDisclosure` fallback. Confirmed brokerage `0` and confirmed non-zero amounts are both valid known charges; `not_quoted` remains null and blocks checkout. The PDP no longer hard-codes brokerage as unquoted when the real quote says confirmed. The dedicated contract is `MAPstore/webfront/apps/shopfront/src/lib/t12-landed-cost.contract.mjs`, runnable with `npm run verify:t12-landed-cost`.

The real runner records required coverage instead of calling unsupported legs passed. The final isolated-service run verifies `not_quoted` fail-closed, idempotent no-side-effect rejection, successful order through the explicit non-production `t12_acceptance` provider, confirmed brokerage `0/non-zero`, real tax-rule mutation stale-quote rejection, and bundle child/version mutation stale-quote rejection. The shared worktree contains backend T12 migration `0207` after `0206`; its marker/同名列 ownership preflight and fail-closed downgrade handling are documented in `docs/shop-t12-postfix-risk-review-20260912.md`. See the final evidence at `/private/tmp/map-t12-landed-cost-real-20260912-final10/evidence.json`; no remote payment, charge, deployment, or production claim was made.

### T15 ERP 审计异常 writer 接线收口（2026-09-12）

T15 异常 emitter 现在支持 `ContextVar` 请求作用域：默认包装函数优先使用当前请求
绑定的 emitter，请求结束后始终恢复默认上下文；请求 emitter 复用默认计数器和有界
TTL 去重缓存，不因临时接入审计 writer 而破坏重试幂等。ERP-owned 店铺发布内部路由
在真实 ERP session 中绑定既有 `MAPstore.services.shop_erp.audit.record_audit`，发布
冲突/校验失败的安全 T15 事件写入既有 `erp_audit_events`，不新增表、不把失败发布
提交为成功。发布前校验/冲突没有 release 指针变更，异常审计可独立提交；未预期异常
会先回滚业务事务，再提交审计行。

审计 writer 或审计 commit 不可用时，业务异常语义不被改写：保留结构化日志与原有
异常指标，同时产生低基数 `shop_t15_audit_write_failure_total` 和安全降级日志，异常
内容不会被写入日志。定向真实 SQLite/API 测试命令为
`PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_exception_observability.py backend/tests/test_t15_exception_business_paths.py`，结果为 `20 passed, 251 warnings`。ERP 仍为桌面 Web；Shopfront 的移动浏览器范围不变。未部署、未扣款、未使用 mock、未执行 Git；详细接线、CodeGraph 定位、证据和剩余外部依赖见 `docs/shop-t15-observability-review-20260912.md`。
# Update: 2026-09-12 sparse Shopfront discovery states

### 2026-09-12 Shopfront marketplace campaign rail

The Shopfront home now uses a marketplace-first information hierarchy: the compact
destination-aware search command strip leads into a horizontally browseable campaign rail,
then destination, fulfillment, merchant, and compare entry points, followed by real category
and product data. Twelve versioned ImageGen campaign visuals live under
`MAPstore/webfront/apps/shopfront/public/images/marketplace/`; their HTML overlay copy makes
no price, free-shipping, stock, or merchant promises. Each campaign routes to an existing
real Shopfront discovery path, and the product shelves continue to render API responses rather
than duplicated or mock offers. The rail has native horizontal scrolling and scroll snap on
small screens. Generated with the built-in ImageGen workflow; no ERP behavior, checkout,
consent semantics, merchant data, or pricing behavior changed.

Shopfront 首页货架与搜索结果在真实 API 只返回 1-2 个商品时进入明确的低密度布局：1440px 的首页发现区使用高于通用四列规则的专属两列选择器，商品卡可随内容列缩小且最大约 320px，两张真实卡与真实分类、配送范围、商品目录和商家目录入口共同组织内容节奏，不复制卡片或虚构总量；390px 保持双列快速扫描并将探索面板紧凑堆叠。搜索结果与相关推荐继续分区，分别显示结束说明；无数据仍使用诚实空态。搜索命中依据已改为买家可理解的“商品名称/介绍/标签/实时目录”文案，未修改 checkout、cart、consent、PDP、后端或任何真实商品/商家数据。

本轮契约测试为 `sparse-discovery.behavior.test.mjs`；首页纵切与搜索结果真实动态端口 Playwright 已增加低密度断言，证据与 1440/390 截图记录在 [Shopfront 低密度视觉报告](docs/shop-visual-sparse-discovery-20260912.md) 中。验收脚本的故障恢复仍使用真实请求中止来验证 fail-closed，不使用 mock 或 `route.fulfill`；未部署、未支付、未执行 Git。

### T14 内部售后 RPC actor/tenant 可信绑定（2026-09-12）

Order 的退款/退货决策写入口现在把签名上下文 claim 作为唯一可信的租户与操作者来源；`tenant_id` query 和 `actor_id` body 只用于一致性校验，落库的 `reviewed_by` 与查询 scope 一律取 claim。ERP 售后决定模型拒绝浏览器 JSON 提供的身份字段，ERP handler 只能从真实认证 `AuthContext.tenant_id/user_id` 传入 Order client，再由 client 签发绑定 service、tenant、operator、方法、路径、时效和 nonce 的 HMAC 上下文。

专项验收结果：内部认证、decision contract 与两条 provider 前置安全用例 `17 passed`；完整 `test_refund_money_safety.py` 为 `30 passed`；既有 return/governance 回归为 `7 passed`；隔离 PostgreSQL 决定字段迁移与重复升级为 `1 passed`。覆盖 return/refund 正常调用、伪造 actor/tenant、过期签名、错误 service、同一 nonce 重放、跨租户，以及 ERP body 身份字段拒绝。未硬编码 secret、未打印 claim、未部署、未真实扣款/退款、未用 mock 冒充业务成功。
### 2026-09-12 unified frontend gate v9

The unified `verify-shop-development.mjs --scope all` gate registers all five previously omitted pure-local contracts in their existing `unit` group: ERP fulfillment readiness, storefront creation flow, storefront activities, Shopfront discovery recovery, and product-image fallback. The gate remains fail-fast: any non-zero unit, typecheck, or build check stops execution and records every later check as `not_run`; no existing check was removed or weakened. Its three build checks cover ERP build, Shopfront build, and the production mock gate. Component tests use a unique per-instance Vite cache directory; shutdown waits for server handles to close before bounded cleanup, and cleanup errors outside the known filesystem race fail the check. This local frontend gate does not replace real-service browser acceptance, backend regression, production rollout, or live payment/refund verification.

### 2026-09-12 current mobile visual P1 closeout

The current worktree was rechecked once with a dynamic-port isolated T06 API, Shopfront Vite, and Chrome at 390x844 and 1440x1100. The acceptance completed 100/100 checks: no bounding-box overlap between the consent panel or preference entry and the top navigation, real checkout form/fields, or PDP sticky purchase bar; the mobile preference entry stayed 44-48px high; panel-title focus, Escape focus restoration, horizontal overflow, runtime errors, and unexpected console errors all passed. The desktop PDP preference entry now sits above the 77px sticky purchase bar with a 12px gap. No mock, route.fulfill, deployment, payment, consent-rule, quote, or product-data change was used. Evidence and screenshots are in /tmp/map-t03-mobile-safe-area-current-20260912/evidence.json.
### T12 quote-backed order money boundary (2026-09-12)

The Order quote response now returns a self-verifying `quote_id` and complete `quote_snapshot`. Its identity includes every product/variant/quantity/unit price, delivery zone/warehouse/service identity, nullable brokerage fact, tax facts, and—when a bundle is present—the parent `bundle_version`, `composition_version`, and full child product/variant/SKU/component-quantity/quantity/price/currency/weight snapshot. Order creation must submit that snapshot; it validates current mutable Catalog/tax identity for staleness but takes all payable amounts from the submitted snapshot, without using a second TaxRule or current bundle read to calculate money. Bundle composition changes return structured `409 quote_stale` before CheckoutSaga, inventory, or payment.

Orders persist `quote_id`, `quote_snapshot`, and `brokerage_fee_cents`; the Stripe/Waffo checkout payload and persisted order total are derived from the same snapshot, including explicit brokerage `0` or positive amounts. Migration `0207` is the sole head after `0206`, adds the model fields, upgrades the legacy bundle unique constraint to include `variant_id`, and records ownership so downgrade never removes pre-existing same-named columns/indexes. Focused contracts are `backend/tests/test_t12_quote_snapshot_contract.py`, `backend/tests/test_t12_bundle_snapshot_postgres.py`, and `backend/tests/test_t12_strict_quote_gate.py`.

The T12 real browser harness prepares confirmed brokerage `0` and nonzero values, an explicitly unquoted market, tax-rule mutation, and bundle child/version mutation through an isolated real database. Successful checkout uses only the explicit non-production `t12_acceptance` provider (`ENV=test/dev/staging` plus the harness-only encrypted secret); it creates no remote payment or charge and evidence records `charged=false`. This acceptance path does not claim production payment, tax, logistics, or deployment readiness.

### 2026-09-12 Shopfront honest product-image fallback

The supplied ImageGen asset `product-image-unavailable-v1` is now versioned under
`MAPstore/webfront/apps/shopfront/public/images/marketplace/` as the original 1254px PNG
plus 320/640/960 AVIF derivatives. It is used only by the shared Shopfront product image
component for missing or failed merchant imagery across `/store/shop`, merchant store
pages, search results and PDP gallery states. Real image URLs remain authoritative; a failed
real image switches once to the local visual and never retries between fallback sources.
The artwork is explicitly abstract and decorative, never a product image. Accessible naming
keeps the product alt/name and localized visible status text: `Merchant has not provided a
product image` / `商家暂未提供商品图片`. The machine ledger is
`MAPstore/webfront/apps/shopfront/public/images/marketplace/asset-ledger.json`, the focused
contract is `src/components/product-image-fallback.contract.mjs`, and the package command is
`npm run verify:product-image-fallback`. Minimum checks for this change are the focused
contract, shared image behavior test, Shopfront typecheck, and production build; no status
table/evidence manifest, Git, deployment or payment was changed.

The generated fallback now renders as a semantic `figure` with stable
`data-image-asset-kind="generated-neutral-product-fallback"` and loading/loaded asset state.
Browser acceptance identifies the generated responsive asset from these DOM semantics plus a
successfully decoded image; it does not couple product behavior to a versioned asset filename.
T15 dispatcher error safety and ERP database ownership (2026-09-12): dispatcher failure
records now persist and log only an allowlisted `error_code`, sanitized exception type,
fixed non-sensitive summary, and a diagnostic ID. Raw exception text is never used, so
tokens, URLs, credentials, and provider response bodies cannot enter `last_error` or JSON
logs. The worker accepts only explicit `--database-url` or `ERP_DATABASE_URL`; a generic
`DATABASE_URL` is ignored and a missing ERP URL exits non-zero fail-closed. Targeted negative
tests cover token/URL/response leakage, error-code allowlisting, CLI precedence, generic URL
rejection, ERP URL selection, and missing-URL failure. This change does not alter migrations,
status/evidence manifests, T17 gates, deployment, or payment behavior.
