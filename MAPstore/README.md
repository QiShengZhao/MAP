# Commerce (Shop) — 跨境电商

Commerce 是一个面向多商户的跨境电商零售市场应用，包含商品目录、订单、履约、ERP 和买家商城前端。

2026-09-28 当前代码：Commerce 自有 `core/`、ORM、四个业务数据库、Identity 数据库/Redis/JWT、网关、前端与独立迁移链。默认 Compose/K8s 启动 Commerce identity，不存在 Thor 人类身份 fallback；`THOR_PLATFORM_SERVICE_URL` 仅为可选跨应用 Agent/模型/分析能力，Commerce 登录和业务启动不依赖它。镜像不复制 Thor 源码。历史混合测试/迁移在 `integration/legacy/`，不参与活跃发布。真实历史账号迁移与公网切流仍需要明确目标环境。

Catalog 持有 SellerShop 全生命周期和追加式 SellerShopEvent；Identity 持有用户/租户、Commerce 管理授权及独立自营经营成员。Commerce 管理账号不能充当店铺经营者；自营店必须授权专门经营账号。桌面 ERP 承接店铺、用户、支付通道和 payout 管理，买家 Shopfront 保持桌面/移动浏览器；没有新增移动 ERP 产品。Catalog/Order 的管理审计与业务变更同事务落库，Gateway 的 `/v1/platform/audit?tenant_id=...` 查询真实 owner 事实；上游不可用返回 503，不回退旧临时审计投递。

`COMMERCE_INTERNAL_TOKEN` 仅用于 Commerce 内部；Thor 内部令牌与跨应用服务/Agent assertion/模型/分析/Signals/Outcome 凭据分别限定身份和端点。ERP 注册 Signals API 为 `/internal/erp/events/signals/observations/v1`，Outcome 为 `/internal/erp/events/decision-settled`：验证注册授权及 tenant/env/application/schema，Outcome 同 payload 重试返回同一收据、payload 变化返回 409；普通内部令牌不能调用它。历史事件不自动赋予新 provenance。

当前实际验证与发布顺序见[六块交付记录](../thor/docs/app-separation/2026-09-28-six-block-delivery.md)。隔离 PostgreSQL16/Redis/六服务真实 HTTP 与 Chrome 验收 7 项通过：登录→ERP 店铺申请→Catalog 审核→持久审计、追加自营店及独立经营授权、跨商家订单筛选/提现分页、管理页冻结/恢复和运行角色跨库拒绝；并不等于历史生产数据已经迁走。没有真实 SMTP 时 Identity/Gateway readiness 必须返回 503。Docker Hub 获取基础镜像令牌 EOF 阻止镜像实构，生产入口与凭据文件位置未提供；不能声明已发布。

支付、订单、履约、导入导出和 API Key/Webhook 等纯 Commerce 历史回归归入 `tests/business_regression/`，只加载 Commerce metadata，分别在 Catalog/Order/Support/ERP 四个独立 SQLite 文件建表；owner 任务获得单域 session，意外外部网络访问拒绝。单元测试中的显式 Identity/Catalog/storage/HTTP transport fixture 不是已联通真实上游的证据。CI 对 `MAPstore/tests` 执行 `--cov=MAPstore --cov-fail-under=40`，仅省略测试代码；最终完整 **1170 passed，8 warnings，297.07s，源码40.52%**，无 skip/deselection、exit0。此前1139项/39.37%的失败保留为历史证据，不能混作当前门禁。

前端 owner 锁文件与 `npm ci --ignore-scripts` 保持一致；两套 frontend CI 在对应 owner 工作目录先执行 `test:boundary` 再构建。契约反例拒绝注释、echo、here-doc、错误工作目录和构建后才测试，不以命令文本出现次数冒充真实执行顺序。

## 架构

```
MAPstore/
├── services/                     # 微服务（每个独立镜像）
│   ├── shop_catalog/             # 商品目录服务
│   ├── shop_order/               # 订单服务（含支付、库存、Saga）
│   ├── shop_support/             # 客服服务
│   ├── shop_erp/                 # ERP 服务（履约规则、承运商、采购）
│   └── Dockerfile.microservice   # 多 stage 构建文件
├── backend/
│   ├── domain/                   # 纯电商 ORM 模型（ERP / 商品 / 店面 / UGC）
│   └── platform_services/        # tax / FX / RMA / 结算 / 支付 / 物流
├── webfront/                     # 前端（@shop/* npm workspaces）
│   ├── apps/
│   │   ├── shopfront/            # 买家商城 React 源码
│   │   └── erp/                  # 商家后台 React 源码（桌面端）
│   └── packages/shared/          # 共享包（独立副本，不依赖 Thor）
├── static/                       # 生产构建产物
│   ├── store/                    # Shopfront 静态产物
│   └── erp/                      # ERP 静态产物
├── deploy/                       # K8s 部署（namespace: shop）
│   ├── k8s-shop.yaml
│   └── k8s-shop-databases.yaml
└── .env.example                  # Commerce 环境变量模板
```

`identity/` 持有 Commerce 用户/租户/成员/会话 schema、Alembic、API 和 Dockerfile。Identity/数据库/Redis/迁移 Job 已是默认 Compose 服务；默认 Ingress 指向 Commerce 网关，身份上游为 `shop-identity`。Identity 0002 通过 ENABLE ALWAYS 触发器禁止审计 UPDATE/DELETE/TRUNCATE，运行角色只授 SELECT/INSERT；不能用降级删除审计历史。

四个 Commerce 微服务的 tracing setup 由 `MAPstore.core.tracing` 持有，不再依赖 Thor `thor_platform.observability.tracing`。Exporter 只读取 `COMMERCE_OTEL_EXPORTER_OTLP_ENDPOINT` 与 `COMMERCE_OTEL_EXPORTER_HEADERS`，默认 endpoint 为空时不导出；两套 Compose 与 K8s 分别按 Commerce 服务配置/Secret 注入。Commerce Dockerfile 不再 COPY Thor tracing 源文件；SDK 仍由每个服务自己的 requirements 提供。未构建镜像，也未连接真实 OTLP backend。

活跃业务迁移由 `MAPstore.scripts.commerce_release apply-and-verify --owners catalog support` 和 `--owners order erp` 发布；子进程只获得各自 owner admin URL，先升级再核验 schema、RLS、角色权限和不可变审计。Catalog/Order head 为各自 0002（店铺/审计），Support/ERP 为 0001；初始快照不随新增 metadata 漂移。`commerce_migrate` 按当前 revision 的冻结 schema 预检，因此旧 0001 可严格核验后正常增量升级，不要求它提前拥有 head 的表。旧库使用 `commerce_adopt inspect|verify|adopt`，必须先核对结构/历史/备份与冻结收据，不允许盲目 stamp 或静默跳过错误。

四个 owner 的冻结初始快照在 `migrations/{catalog,support,order,erp}/versions/commerce_<domain>_0001_initial.py`，Catalog 包含 search-vector/GIN/pg_trgm、public-read、tenant 与类目映射 RLS。`commerce_migration_baselines --check` 校验 frozen 源，新增店铺/审计由独立增量 revision 创建。迁移入口必须设置 `COMMERCE_MIGRATION_DOMAIN` 及仅该 owner `*_DATABASE_ADMIN_URL`；拒绝非空未版本化库、缺表、错误当前 revision 和 schema/security 漂移。Compose/K8s Job 已接入新 `commerce_release` 包装器；本地真实 PostgreSQL 演练不代替目标历史库的 adoption/备份恢复收据。

## 快速启动

```bash
# 完整栈（Thor + Commerce + 基础设施）
cp .env.example .env
docker-compose up -d

# Commerce 进程（不启动 Agent worker）
cp MAPstore/.env.example .env
# 填写 Commerce 专属 JWT/OTP/SMTP、内部凭据、业务库与对象存储。
# Identity URL 默认 shop-identity；Thor 可选连接器仅在明确注册后配置。
npm --prefix MAPstore/webfront ci
npm --prefix MAPstore/webfront run build
docker compose -f docker-compose.shop.yml config --quiet
docker compose -f docker-compose.shop.yml up -d --build
```

从仓库根目录运行 Commerce 测试：`PYTHONPATH=. .venv/bin/pytest -q MAPstore/tests`。根目录 `pytest.ini` 启用 pytest-asyncio auto 模式，并将 async fixture loop 限定为 function scope，确保 Commerce 异步测试在其独立测试目录内也能被正常执行。

Commerce Identity 是默认服务，旧预览 profile 不再是身份启用入口：

```bash
docker compose -f docker-compose.shop.yml up -d --build shop-identity api
```

独立 `shop-identity-db` / `shop-identity-redis` 经身份 migration Job 后启动，网关在 `127.0.0.1:8000` 提供入口。必须配置独立 `COMMERCE_JWT_KEYS` / `COMMERCE_JWT_ACTIVE_KID`、至少 32 字节 `COMMERCE_OTP_PEPPER` 和真实 SMTP；缺失则 readiness 失败。初始化空库不会迁移既有用户，也不是切流。

该组合不是无外部依赖的一键生产发布：真实账号必须先复制并对账，运行角色不能访问其他 owner 库，SMTP、对象存储、TLS 与支付/物流 provider 必须按目标环境配置。可选 Thor 分析服务仍需显式自己的连接器凭据；不允许把 identity URL 指向 Thor 或网关自身。独立启动不会自动迁移 Thor。

## 历史迁移阶段说明

以下保留旧切片的实现过程、数量与未完成描述，不能覆盖本页顶部及交付记录中的当前状态；旧 Thor auth fallback、预览 profile 和混合基线都不是现在的运行入口。

## 数据库

四个垂直分库，跨域读写只能通过 HTTP RPC / outbox：

| 域 | 数据库 | 连接串变量 |
|---|---|---|
| Catalog | `shop_catalog` | `CATALOG_DATABASE_URL` |
| Order | `shop_order` | `ORDER_DATABASE_URL` |
| Support | `shop_support` | `SUPPORT_DATABASE_URL` |
| ERP | `shop_erp` | `ERP_DATABASE_URL` |

Commerce 自有 `MAPstore.core.database` 路由只读取以上四个域连接变量；缺失域 URL 时拒绝建立会话，不读取 Thor 的 `DATABASE_URL`。Catalog、Order、Support、ERP 的 API、内部 RPC、后台任务和数据库就绪探针已切换到该路由；内部 service RLS 上下文仅在验证内部令牌后设置，Catalog 平台类目映射保留专属 PostgreSQL writer role，四个服务在关闭时释放自有连接池。ERP AI 平台 token 用量记录只经平台 RPC 写入，不打开 Thor 数据库会话。Commerce 微服务镜像显式复制此模块。ORM Base、身份/撤销 Redis、Tracing 与历史迁移尚未独立；直接 Commerce Settings 和 Nacos config/registry 已归本地，但 Commerce 其他代码间接使用的 Thor 运行时也仍在镜像内。Catalog Signals 已通过 Commerce owner API 与 Thor worker 解耦，公共服务运行时边界也未完全拆开。

Commerce TTL cache 现归 `MAPstore/core/cache.py`，Redis 键统一限定在 `commerce:cache:`；服务和目录维护脚本均使用 Commerce 自有 cache API，镜像 allow-list 只复制该实现，不再复制 `thor_platform/simple_cache.py`。Thor facade 不直接触碰 Commerce cache。Shop identity 缓存继续采用最多 300 秒 TTL，因此平台状态更新传播允许最多 5 分钟陈旧窗口。该变化隔离的是代码和键空间，不是 Redis 集群/ACL；真实 Redis 部署验证仍未完成。

Catalog 的 `/internal/catalog/signals/published-events` 是 Thor Signals worker 读取 Commerce outbox 的唯一事件源接口，要求内部服务令牌并按 `(published_at, id)` 稳定分页，仅返回 published 事件的值 DTO。Commerce lifespan 不再启动 Thor worker，也不再拥有 `EVENT_SIGNAL_FEED_ENABLED` 配置；跨应用 RSI 聚合归 Thor Agent。服务间真实凭据、生产分页负载和端到端 RSI 验收仍待完成。

Commerce 自有回归测试归 `MAPstore/tests/`；Catalog Signals endpoint 的分页和内部鉴权依赖测试放在此处。Thor 对应的聚合/游标单测位于 `thor/tests/`。大量遗留混合测试已整体保存在 `integration/legacy/backend_tests/`，尚未逐项归属迁移。

该 DB 会话迁移切片的修复后 ERP 组合回归为 216 passed（11,316 warnings）；Catalog broad 首轮 68 passed、3 skipped、10 deselected，两个失效迁移路径已在定向复测中修正，但完整 broad 命令尚未重跑。严格应用导入与构件/部署审计分别仍有 669、76 条违规；本机 Docker API socket 缺失，未执行镜像构建或真实 PostgreSQL/RLS 验证。四域拥有连接路由不等于 Commerce 已有独立 ORM、迁移链或完整运行内核。

`shop_erp` 现在可在服务本身的 `/erp/` 提供桌面 ERP SPA、深链接和构建资产；`shop_erp` 镜像阶段显式包含 `MAPstore/static/erp`，并拒绝缺少非空 `index.html` 的构建。Commerce-only Compose/K8s 的公开网关现转发到该服务；独立身份数据切流及镜像实际构建尚未验证。

## 配置与 Nacos

Commerce Python 运行时的设置由 `MAPstore.core.config.CommerceSettings` 持有；四个服务、Commerce runtime helper 与验收工具不再直接导入 `thor_platform.config.settings`。它同时声明 Commerce 身份 JWT/数据库、独立邮件传输、OTP pepper 和业务消息提供商字段；不接受 Agent-only 配置。身份生产角色要求 Commerce 数据库、Redis、SMTP、OTP 与非重用 Commerce JWT keyring 均显式配置。Thor 仍保留自己的设置模块；被 Commerce 调用的 Thor 服务客户端或观测模块在完全归属迁移前仍可能读取 Thor 配置，因此这不是整个进程配置边界已完全独立的声明。

Commerce Nacos 使用单独的 `COMMERCE_NACOS_*` 命名空间和 `commerce-config` data ID；通用 `NACOS_*` 仍归 Thor。默认关闭。启用前须在目标 Nacos 预置对应 namespace/group 下的 JSON 配置；Commerce 只接受自有设置中已声明、且不是运行环境/服务身份/Nacos 引导地址的字段。未找到配置、网络错误或无效 JSON 会阻止该 Commerce 服务启动；远端设置覆盖后会再次执行生产配置校验。Nacos 服务注册和心跳由 Commerce 自有客户端执行，命名服务请求使用 Nacos `namespaceId`，登录响应的 `tokenTtl` 用于提前刷新访问 token，并在 401/403 时重试认证一次。关闭时不注册；注册中心故障仍按当前服务发现契约 best-effort。Compose 分别接受 `COMMERCE_NACOS_CATALOG_SERVICE_NAME`、`..._ORDER_SERVICE_NAME`、`..._SUPPORT_SERVICE_NAME`、`..._ERP_SERVICE_NAME`，避免四个服务被同一 override 合并注册；K8s 从每个服务专属 Secret 可选读取同名键，默认未启用。镜像显式复制 `config.py`、`nacos_client.py` 与 `nacos_registry.py`，但仍保留其他尚未拆除的 Thor 依赖源码。
`MAPstore/gateway` 是仅包含 Commerce 源码的独立 HTTP 网关切片，支持公开 Shop/ERP/Support 路由，并将 `/v1/auth/*` 指向 Commerce identity Service ClusterIP；缺少身份上游会返回 503，绝不回退 Thor。`/healthz` 只表示进程存活，`/readyz` 会检查身份、Catalog、Order、Support、ERP 五个上游的真实就绪状态。`separation-preview` Compose profile 会一起启动身份 PostgreSQL/Redis、身份迁移 Job、身份 API 与预览网关，本机端口为 `127.0.0.1:8001`；它要求非空独立 Commerce keyring/OTP pepper/SMTP，否则身份 readiness 与网关 readiness 失败关闭。K8s 已定义身份部署与 ClusterIP，但默认 Ingress 仍指向旧 Thor API。默认 `api` 入口未切流；本机 Docker API socket 不可用，镜像与真实上游链路尚未实构验收。
Support schema 专属发布入口位于 `MAPstore.services.shop_support.schema_release`；Shop Compose 的 `support-schema-release` 现在从 Commerce 包调用它，镜像不再复制 `thor/scripts/support_schema_release.py`。它仍只接受专属 Support 管理库凭据并验证角色、表及 RLS；Support ORM/Base 与 tracing、身份、Redis 等启动依赖仍含共享内核代码，本轮没有完成独立迁移或真实数据库演练。

Shop 启动时的 Catalog/Support 基础 schema bootstrap 现由 `MAPstore.scripts.catalog_support_schema_release` 执行，使用 Commerce-only `MAPstore/scripts/Dockerfile.catalog-support`，不再启动 Thor platform 镜像或调用 `thor/scripts/split_databases.py`。发布器只接收 `CATALOG_DATABASE_ADMIN_URL` 与 `SUPPORT_DATABASE_ADMIN_URL`，拒绝其他应用连接及共享 fallback，只创建/更新 Commerce ownership registry 中的表，并验证精确表集和租户 RLS；它不迁移、复制、读取或清理其他域数据。Catalog 的 PostgreSQL 搜索 schema、Marketplace public-read RLS scope、平台类目映射专用角色策略改归 `MAPstore.services.shop_catalog.schema_security`；Catalog API 与业务镜像不再依赖 Thor `public_catalog.py`。真实 PostgreSQL 和 Docker 镜像构建尚未验证；这不等于历史 Alembic 链或 Commerce 其他共享运行时已经拆完。
Order/ERP schema 发布入口已归 `MAPstore.scripts.commerce_schema_release`，Catalog/Order/ERP 的增量产品类型发布器归 `MAPstore.scripts.product_types_schema_release`；Commerce 自有 `MAPstore.core.owned_schema` 对显式归属表实施 RLS。全栈/Shop Compose 和 Shop K8s 的 Order/ERP 发布命令均为 `python -m MAPstore.scripts.commerce_schema_release apply-and-verify`，Order 镜像不再复制这两份 Thor 发布源文件。此切片未拆根级 `thor_platform` Base/表绑定，未验证真实 PostgreSQL、Docker 镜像或上线切流。
ERP→Order 售后内部调用的签名/验签实现由 `MAPstore.runtime.internal_service_auth` 持有；`MAPstore.core.after_sales_security` 只读取独立 `COMMERCE_AFTER_SALES_HMAC_KEY` 与 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL`，不回退旧 `INTERNAL_TOKEN`/`REDIS_URL`，也拒绝与共享 Redis 同一主机/端口/逻辑 DB。Order 用该 Redis 做原子 nonce 去重，存储故障 503；ERP 直接退款 RPC 额外签名绑定操作人、租户、订单路径和退款金额，旧内部令牌单独无权退款。两套 Compose 与 Shop K8s 分别给 ERP/Order 注入所需配置。旧内部路由的 `X-Internal-Token` 校验和其他 RPC、JWT/人类身份仍与 Thor 共享，不能据此认为 Commerce 已全拆开。本地 `.env.example` 的 Redis DB 1 只用于联调，生产须注入 Commerce 专属 Redis 凭据并验证 ACL；仅凭 URL 不同不能证明隔离。

手工退款税务台账现由 `MAPstore.scripts.refund_tax_ledger` 持有，Order 镜像显式携带模块；从仓库根目录可运行 `python -m MAPstore.scripts.refund_tax_ledger --since 2026-09-01 --until 2026-10-01`，或加 `--json` 获取逐单凭据。运行前必须设置 `ORDER_DATABASE_URL` 与独立的 `COMMERCE_REFUND_LEDGER_DATABASE_URL`：后者应是指向同一 Order 物理库、但不同于运行账号的 PostgreSQL 只读角色；脚本不会回退平台库或 Order 写账号，在事务中声明 `READ ONLY`。这只是连接目标校验，不能代替数据库实际 `SELECT` 权限与 RLS 审核。文本汇总发现跨国或同国混合币种会拒绝输出；历史退款缺少 `refunded_tax_cents` 时仅告警，不推算税额。CLI 不自动调度、不在服务启动时运行，真实 PostgreSQL/只读角色及生产金额尚未验收。
Catalog 的社交分享爬虫识别现位于 `MAPstore.services.shop_catalog.social_crawler`，不再从 Thor 复制对应文件。Commerce 自有 `MAPstore/static/robots.txt` 由 Catalog 提供 GET/HEAD `/robots.txt`，预览网关转发该路径，Catalog 镜像显式携带资产；Thor 原 robots 文件在旧公网入口切换前保留。SEO 定向回归已通过，但没有真实镜像/公网爬虫验收。Commerce 请求关联 ID ContextVar 由 `MAPstore.core.trace` 所有，HTTP 错误脱敏与 request/correlation middleware 由 `MAPstore.core.http_contract` 所有；Catalog、Order、Support、ERP 均安装该契约，Commerce 镜像显式包含实现且不再复制 Thor `http_contract.py`。API 行为测试覆盖请求 ID 上下文/响应头和错误脱敏；未做真实镜像或生产入口验证。
Commerce `shop_common` 与 Catalog translation CLI 的会话和 RLS 操作现在都调用 `MAPstore.core.database`，逻辑库常量使用 `MAPstore.core.db_bindings`；CLI 不再导入 Thor DB runtime。其他尚未迁移的 Commerce 平台 RPC、共享 Redis 与 legacy test harness 仍在边界扫描中。
Commerce Order/ERP 的 S3-compatible storage 已归 `MAPstore.core.object_storage`，并由 `COMMERCE_S3_ENDPOINT/ACCESS_KEY/SECRET_KEY/BUCKET` 独立配置；生产 Order/ERP 缺少 access/secret/bucket 时拒绝启动。Compose 与 K8s 使用 Commerce service 的变量/Secret，镜像不携带 Thor storage adapter。bucket 示例仍是历史 `agent-artifacts`，仅为迁移前保持已存对象可读；复制、对账并切换到 Commerce-only bucket 仍待完成。未对真实对象存储做连通或内容对账。
Commerce 安全运行时位于 `MAPstore.core.security`，四个服务的安全响应头/body-size middleware 和限流不再导入或打包 Thor `hardening.py` / rate limiter。Order 使用滑动窗口限流，ERP OpenAPI 保留共享 Redis 固定窗口，结算报表保留 process-local 窗口；分布式键统一使用 `commerce:rl:` 命名空间并在生产依赖不可用时 fail closed。preview CSP 仅按 Commerce allowlist 放行祖先源。GA 测量/服务端 API 凭据改用 Commerce 专属设置，不回读 Thor 的通用变量。配置通过 Compose 和每个 Commerce K8s service Secret 注入。
Catalog 的 AI 爬虫识别、中间件和可选 GA4 服务端事件现由 `MAPstore.services.shop_catalog.ai_crawler` 持有，SEO 和 Catalog 入口不再导入 Thor 实现，Catalog 镜像不再复制 `thor/platform/infra/ai_crawler.py`。GA 凭据取自 Commerce 进程的 `GA_MEASUREMENT_ID`/`GA_API_SECRET`，缺失则不发送事件。Thor 保留自身爬虫中间件；本地行为与 SEO 回归通过，但没有实构镜像、验证公网访问或 GA4 回执。
独立 Commerce JWT 底座 `MAPstore.identity.tokens` 以 `COMMERCE_JWT_KEYS` JSON keyring 和 `COMMERCE_JWT_ACTIVE_KID` 签发/验证短期访问令牌；要求独立密钥、固定 `iss=commerce`、精确 `aud=commerce-api`、显式 `kid` 和独立 Commerce 管理员声明，拒绝旧 Thor 令牌。独立 identity 镜像包含专属运行依赖与 Alembic migration；Commerce identity 不复用四域业务库或旧混合 migration。服务认证消费者已支持显式 `COMMERCE_AUTH_MODE=commerce`，默认仍是 `thor` 以待身份数据迁移/核对；默认部署尚未注入身份 URL/keyring，也没有实构或切流。
`MAPstore.core.db_bindings` 现定义 Catalog/Order/Support/ERP 的逻辑库名，Commerce 服务中仅需要这些名称的导入不再借用 `thor_platform.db_bindings`；Dockerfile 的公共 Commerce stage 复制该模块。传入当前共享 DB 会话工厂的字符串值未变；`tables_of`/`TABLE_DB`、平台库引用、共享 ORM Base、物理 DB 连接及 schema 发布链仍未独立。

Commerce Redis 命令客户端现由 `MAPstore.core.redis_client` 创建，仅读取 `COMMERCE_REDIS_URL`；微服务请求、健康检查和 outbox 不再直接导入 `thor_platform.redis_client`。Compose/K8s 为 Commerce 服务显式提供该变量，镜像携带 Commerce 实现。身份/撤销存储迁移尚未完成，过渡环境可显式将 Commerce URL 指向当前共享 Redis 数据库；这不等于部署隔离或身份独立。Commerce 专属 after-sales replay URL 的同库保护现比较 Commerce 通用 Redis URL。

Commerce identity 现有独立 `MAPstore.identity.models.Base`、`MAPstore/identity/alembic/` 初始迁移、独立 FastAPI 服务和 Commerce-only 镜像。API 覆盖邮箱验证码发送、HMAC 摘要/限次/单次消费、验证码门控注册、密码与验证码登录、刷新轮换、登出撤销、当前用户和成员租户切换；另有 Commerce 专属 `/erp-session`、`/erp-identity`、`/tenants` 与供服务端逐请求核验成员/账号状态/撤销的 `/v1/auth/validate`。`COMMERCE_AUTH_MODE=commerce` 时服务先本地验签再调用此端点，Authority 不可用或返回上下文不匹配即拒绝；默认 `thor` 模式暂保留迁移期旧验权，不能宣称身份已切换。自营店成员优先且只返回自营店范围，商家账号只返回商家店铺，Commerce 管理员使用独立 `commerce_admin` JWT claim、不能借此切换/创建租户；ERP 前端读取 Commerce claim，不复用 Thor `padm`。SMTP、OTP pepper 和 admin 通知收件人使用 Commerce-owned 配置。身份/服务认证定向回归 25 passed；OAuth、账号预复制/权限对账、默认部署 identity URL/keyring 注入、真实 PostgreSQL/Redis 部署和默认 Ingress/数据权威切换仍未完成；本机 Docker daemon 不可用，未构建或启动容器；不得视为可切流。

Commerce 业务 ORM 现在使用 `MAPstore.core.db_base.Base` 独立注册表，身份 ORM 继续使用 identity-only Base；Catalog、Order、Support、ERP 模型不再注册到 Thor 的 `thor_platform.db_base.Base`。Commerce table ownership registry 已进入 `MAPstore.core.db_bindings`，Order/ERP schema runner 和增量产品类型发布器都只读 Commerce registry/metadata；Agent 专属 `erp_agent_*` 表明确不进入该 Commerce 注册表。微服务镜像携带 Commerce-owned Base 且不再复制 Thor 的 `db_base.py`。这一步只切模型/表归属，不代表 Thor 历史 Alembic/Commerce 生产表已分离：Thor `alembic/env.py` 仍显式导入 Commerce 模型，T15 runtime 仍跨界，空库/既有库双路径及迁移基线仍待切开验证。

Commerce SMTP 发送器位于 `MAPstore.core.mailer`，支持仅限 465/587 的 SMTPS/STARTTLS、总事务/请求超时和不回显敏感 transport 错误。Shop Order、ERP 和 Commerce 身份代码使用 `COMMERCE_SMTP_*`，不再导入 `thor.security.mailer`；订单邮件 readiness、Shop release gate、Compose、K8s identity Deployment Secret 引用已同步为 Commerce 变量。Thor 仍保留自己的 SMTP 配置；K8s 需预置 Commerce identity 独立 keyring、OTP pepper、运行/迁移 DB URL、Redis URL 与 SMTP Secret 后方可 ready。
Order 的 Stripe webhook 处理代码消费 `checkout.session.completed`、`checkout.session.async_payment_succeeded`、`charge.refunded`、`charge.dispute.created` 四类事件；运营侧订阅与真实回执仍须按当前部署环境核对，不能仅由代码断言推定已配置。
本地 `npm run build:erp` 已生成当前页面资产，服务侧入口测试通过；Vite 的未来 native config loader 对 `__dirname` 有兼容警告。

## 关键环境变量

Commerce ERP 的价格变更/审计 DTO 客户端由 `MAPstore.runtime.erp_events_client` 持有，读取 `COMMERCE_ERP_SERVICE_URL`，不再在 Commerce 镜像中打包 Thor 的 `erp_events_client.py`。Compose 与 Commerce Catalog/Order 部署保留现有 ERP RPC 路径和 `X-Internal-Token` 协议；Thor 自身对 ERP 的调用仍使用 Thor 客户端。该变更没有切换身份权威或外部回调。

Commerce auth runtime 自行读取用户/平台管理员实时拒绝标记，继续使用既有 Redis key 协议；标记写入方仍由 Thor 身份管理负责，Commerce Dockerfile 不再复制 Thor 的 `access_denial.py`。此举仅移除共享实现依赖，不改变 token authority 或身份数据。

ERP→Order `ErpOrderClient`、Catalog→ERP 营销 consent/event 及 storefront 客户端现经 Commerce-owned `CommerceServiceClient` 发送 DTO，分别读取 `COMMERCE_ORDER_SERVICE_URL` 与 `COMMERCE_ERP_SERVICE_URL`；保留读请求有限重试、写请求不重试及 fail-closed HTTP 错误映射。Compose/K8s ERP/Catalog 服务注入所需地址。其它 Commerce 客户端依赖仍在后续迁移，不接受旧 Thor client 作为本切片完成的证据。Storefront RPC 契约测试已归入 `MAPstore/tests`；Commerce 全量测试 245 passed。

Catalog storefront 查询平台自营租户与 SellerShop 时，使用 `MAPstore.runtime.thor_platform_client` 访问 Thor 平台 owner API；Commerce 侧只持有 DTO，不再导入 Thor `PlatformClient` 或回退到平台 ORM。通过 `THOR_PLATFORM_SERVICE_URL` 寻址；未配置时返回 503。该配置已加入两套 Compose 的 Catalog 服务、Shop K8s Catalog Deployment 与环境模板；其他 Commerce→Thor RPC 和默认流量迁移仍未完成。

Commerce 的 Thor 平台用户、店铺、ERP identity、Agent account 与计量 RPC 归属 `MAPstore.runtime.thor_platform_client`；client 只持有 DTO，依赖内部认证的 Thor owner API，不做跨库 ORM 查询。四个 Commerce 服务的 Compose/K8s 配置均设置 `THOR_PLATFORM_SERVICE_URL`；共享内部令牌尚未独立。

Commerce 的 Catalog 内部 RPC 客户端归属 `MAPstore.runtime.catalog_client`，只通过 Commerce DTO 和 `COMMERCE_CATALOG_SERVICE_URL` 访问 owner API；Order/ERP domain-event 的 Avro v1、Schema Registry client、Kafka producer 安全参数及 topic 创建归属 `MAPstore.runtime.domain_events`，并只使用 `COMMERCE_KAFKA_*` / `COMMERCE_SCHEMA_REGISTRY_*`。Catalog 产品/变体快照及 `ns` DTO 转换 helper 也已归 Commerce；`MAPstore.runtime.order_client` 经 `COMMERCE_ORDER_SERVICE_URL` 提供 Catalog/Support/ERP 的 Order DTO，缺地址拒绝调用；Waffo Pancake 客户端由 Commerce 持有并读取 `COMMERCE_WAFFO_*`，ERP 事件触发器位于 `MAPstore.services.shop_erp.erp_triggers`。Order→ERP 客户等级、库存幂等调整、营销事件现走 Commerce DTO 客户端。旧 Thor JWT、模型路由/预算与分析查询通过 Thor 内部 owner API 执行；`MAPstore.runtime.analytics_client` 只发送 Metric Registry DTO，不序列化 Commerce DB 会话。Commerce 微服务镜像已删除全部 Thor Python 源码 COPY，跨应用浏览器验收脚本归仓库级 `integration/commerce`。Commerce/Thor/边界回归 **295 passed, 24 warnings**、部署定义回归 **38 passed, 2 warnings**；严格拆分扫描仍有 **19** 条跨应用 Python 导入、**0** 条构件/部署引用。未构建镜像或联调真实仓库、数据库及服务凭据。

Catalog storefront 活动列表通过 `MAPstore.runtime.order_promo_client` 读取 Order owner 的促销规则 DTO，读取 `COMMERCE_ORDER_SERVICE_URL`，不再依赖 Thor `order_client`；Catalog Compose 与 K8s 已配置 Commerce Order 地址。该模块原有平台租户/shop 查询继续通过 Commerce-owned Thor owner DTO 客户端。

`MAPstore/.env.example` 保留空白的旧 `S3_ACCESS_KEY/SECRET_KEY` 仅用于 Shop Compose 中 Thor API 的过渡配置；Commerce Order/ERP 必须单独使用 `COMMERCE_S3_*`，两组凭据不应复用。部署配置测试中的 credential 值仅是插值占位符。

Catalog/Order 使用的 ERP storefront DTO 客户端现位于 `MAPstore.runtime.erp_storefront_client`，通过同一 Commerce 传输层调用原 RPC 路径；镜像不再打包 Thor storefront client。页面站点、内容发布、预览、交付与售前可售性等接口保持原契约。

Storefront 草稿发布/排期中的 collection 分类绑定由 Catalog 自己的会话查询当前租户激活分类，不再反向 HTTP 调用 Catalog 自身；无效/跨租户分类仍 422 拒绝。Commerce 全量测试现为 247 passed。

| 变量 | 说明 |
|---|---|
| `STRIPE_SHOP_KEY` | Stripe 收单密钥（实体商品） |
| `STRIPE_SHOP_WEBHOOK_SECRET` | Stripe Webhook 签名密钥 |
| `COMMERCE_SECRET_ENCRYPTION_KEYS` | Commerce 凭据 Fernet/MultiFernet keyring（新钥在前；保留旧钥直到历史密文重加密并验证） |
| `WAFFO_MERCHANT_ID` | Waffo 数字商品支付商户 ID |
| `TRACK17_API_KEY` | 17TRACK 物流轨迹 API |
| `FOURPX_APP_KEY` | 4PX 物流 API |
| `YUNEXPRESS_APP_ID` | YunExpress 物流 API |
| `SHOP_PUBLIC_URL` | 商城门面 URL |

支付通道和 ERP webhook 的密文格式保持 `v1:` 兼容，但密钥配置现在仅从 `COMMERCE_SECRET_ENCRYPTION_KEYS` 读取，不会回退 Thor 的旧 `SECRET_ENCRYPTION_KEYS`。迁移现有部署时，要将当前完整 keyring（相同值和顺序）存入 Commerce 专属密钥项，确保旧密文仍可解密；确认新运行时正常后再按 `python -m MAPstore.scripts.rotate_channel_secrets` dry-run、审查，再用 `--apply` 执行轮换，并验证完成后才能移除旧钥。脚本只更新密文，不输出明文；本仓库未对真实环境执行该迁移。

## 前端

```bash
cd MAPstore/webfront
npm ci                  # Node.js 22.12+，使用仓库锁文件及测试依赖
npm run dev:erp          # ERP 开发服务器
npm run dev:shopfront    # Shopfront 开发服务器
npm run build            # 构建全部
npm run verify:development # 组件/契约、类型检查、构建与生产 mock 禁用检查
```

买家结算必须提交服务端 `quote_id` 和原样 `quote_snapshot`；报价缺失、过期、金额篡改或费用不完整时拒绝支付创建。平台管理只在上文注明的部分 `/v1/platform/*` 路径有网关鉴权代理，业务数据仍归独立服务所有；旧完整 facade 未恢复。[2026-09-22 验证记录](../docs/verification/commerce-20260922/README.md) 是历史阶段证据，区分本地回归、配置契约和未执行的生产验证。

## 产品边界

- ERP 是桌面端产品（web-only for desktop browsers），不提供手机版。
- Shopfront 支持移动端浏览器。
- ERP 的 storefront editor mobile preview 代表买家商城，必须保留。

## 部署

### 与 Thor 数据平台表的过渡边界

`report_subscriptions` 归 Thor 数据平台，不属于 Commerce Support。Commerce 的表归属 registry 不再登记此表，Support bootstrap 仅容忍数据库中既有的这一个额外遗留表，不读取、不迁移、不修改它；其他未登记额外表仍会触发严格校验失败。它在真实 PostgreSQL 环境的转移由 Thor 运维脚本负责，只有 Thor 完成数据校验与显式撤销 `support_runtime` 权限后，旧表才不再可由 Support runtime 访问。当前未运行真实数据库迁移。

- Docker: `MAPstore/services/Dockerfile.microservice`（4 stage: catalog/order/support/erp）
- K8s: `MAPstore/deploy/k8s-shop.yaml`（namespace: `shop`）
- K8s 身份依赖：`shop/api:80` 代理到已部署的 `thor/api:80`，必须统一 JWT/Redis/内部令牌，并启用清单要求的 Ingress 内部路径拒绝策略。代理不部署 Agent worker。
- 镜像名: `shop-catalog:local`, `shop-order:local`, `shop-support:local`, `shop-erp:local`
