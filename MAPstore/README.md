# Commerce (Shop) — 跨境电商

Commerce 是一个面向多商户的跨境电商零售市场应用，包含商品目录、订单、履约、ERP 和买家商城前端。

当前处于与 Thor 完全拆分的迁移期：下述旧统一入口仍使用 Thor 身份与共享运行内核；新 Commerce 网关只有预览入口，独立身份、数据库迁移基线和公网切流尚未完成。各切片的局部测试不能代替独立生产验收。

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

## 快速启动

```bash
# 完整栈（Thor + Commerce + 基础设施）
cp .env.example .env
docker-compose up -d

# Commerce 进程（不启动 Agent worker）
cp MAPstore/.env.example .env
# 必须先填写模板中必需的身份库、分析仓库、对象存储和认证配置。
npm --prefix MAPstore/webfront ci
npm --prefix MAPstore/webfront run build
docker compose -f docker-compose.shop.yml config --quiet
docker compose -f docker-compose.shop.yml up -d --build
```

该组合不是无外部依赖的一键演示：Platform 身份 schema 必须通过独立的平台发布流程预先初始化，Doris 必须已配置 ERP 数据集。所有 API 共享同一 JWT 签名配置、内部令牌和 Redis 撤销存储，Commerce 服务不能获得身份库或其他业务库的访问权。Compose 在 `127.0.0.1:8000` 提供统一入口，并等待各 Commerce 数据所有者的 schema 门禁成功；不会自动执行 Platform/Agent 的全局迁移。生产须额外配置 TLS、可信主机、邮件和真实提供商凭据。

## 数据库

四个垂直分库，跨域读写只能通过 HTTP RPC / outbox：

| 域 | 数据库 | 连接串变量 |
|---|---|---|
| Catalog | `shop_catalog` | `CATALOG_DATABASE_URL` |
| Order | `shop_order` | `ORDER_DATABASE_URL` |
| Support | `shop_support` | `SUPPORT_DATABASE_URL` |
| ERP | `shop_erp` | `ERP_DATABASE_URL` |

`shop_erp` 现在可在服务本身的 `/erp/` 提供桌面 ERP SPA、深链接和构建资产；`shop_erp` 镜像阶段显式包含 `MAPstore/static/erp`，并拒绝缺少非空 `index.html` 的构建。此处仅是服务自有入口，当前统一公网入口仍经旧 Platform API；Commerce 网关与独立身份切换尚未完成，镜像实际构建也未在本轮验证。
`MAPstore/gateway` 是仅包含 Commerce 源码的独立 HTTP 网关切片，支持公开 Shop/ERP/Support 路由，并将 `/v1/auth/*` 指向单独配置的 `COMMERCE_IDENTITY_URL`；未配置身份上游会返回 503，绝不回退 Thor。`/healthz` 只表示进程存活，`/readyz` 会检查身份、Catalog、Order、Support、ERP 五个上游的真实就绪状态。预览运行可用 `docker compose -f docker-compose.shop.yml --profile separation-preview up shop-gateway-preview`，本机端口为 `127.0.0.1:8001`；要验证实际代理还须启动对应 Commerce 上游及独立身份服务。当前默认 `api` 入口和身份仍是 Thor 平台，未切流；网关镜像因 Docker 守护进程不可用尚未实构。
Support schema 专属发布入口位于 `MAPstore.services.shop_support.schema_release`；Shop Compose 的 `support-schema-release` 现在从 Commerce 包调用它，镜像不再复制 `thor/scripts/support_schema_release.py`。它仍只接受专属 Support 管理库凭据并验证角色、表及 RLS；Support ORM/Base 与更早的 bootstrap 链仍含共享内核依赖，本轮没有完成独立迁移或真实数据库演练。
Order/ERP schema 发布入口已归 `MAPstore.scripts.commerce_schema_release`，Catalog/Order/ERP 的增量产品类型发布器归 `MAPstore.scripts.product_types_schema_release`；Commerce 自有 `MAPstore.core.owned_schema` 对显式归属表实施 RLS。全栈/Shop Compose 和 Shop K8s 的 Order/ERP 发布命令均为 `python -m MAPstore.scripts.commerce_schema_release apply-and-verify`，Order 镜像不再复制这两份 Thor 发布源文件。此切片未拆根级 `thor_platform` Base/表绑定，未验证真实 PostgreSQL、Docker 镜像或上线切流。
ERP→Order 售后内部调用的签名/验签实现由 `MAPstore.runtime.internal_service_auth` 持有；`MAPstore.core.after_sales_security` 只读取独立 `COMMERCE_AFTER_SALES_HMAC_KEY` 与 `COMMERCE_AFTER_SALES_REPLAY_REDIS_URL`，不回退旧 `INTERNAL_TOKEN`/`REDIS_URL`，也拒绝与共享 Redis 同一主机/端口/逻辑 DB。Order 用该 Redis 做原子 nonce 去重，存储故障 503；ERP 直接退款 RPC 额外签名绑定操作人、租户、订单路径和退款金额，旧内部令牌单独无权退款。两套 Compose 与 Shop K8s 分别给 ERP/Order 注入所需配置。旧内部路由的 `X-Internal-Token` 校验和其他 RPC、JWT/人类身份仍与 Thor 共享，不能据此认为 Commerce 已全拆开。本地 `.env.example` 的 Redis DB 1 只用于联调，生产须注入 Commerce 专属 Redis 凭据并验证 ACL；仅凭 URL 不同不能证明隔离。

手工退款税务台账现由 `MAPstore.scripts.refund_tax_ledger` 持有，Order 镜像显式携带模块；从仓库根目录可运行 `python -m MAPstore.scripts.refund_tax_ledger --since 2026-09-01 --until 2026-10-01`，或加 `--json` 获取逐单凭据。运行前必须设置 `ORDER_DATABASE_URL` 与独立的 `COMMERCE_REFUND_LEDGER_DATABASE_URL`：后者应是指向同一 Order 物理库、但不同于运行账号的 PostgreSQL 只读角色；脚本不会回退平台库或 Order 写账号，在事务中声明 `READ ONLY`。这只是连接目标校验，不能代替数据库实际 `SELECT` 权限与 RLS 审核。文本汇总发现跨国或同国混合币种会拒绝输出；历史退款缺少 `refunded_tax_cents` 时仅告警，不推算税额。CLI 不自动调度、不在服务启动时运行，真实 PostgreSQL/只读角色及生产金额尚未验收。
Catalog 的社交分享爬虫识别现位于 `MAPstore.services.shop_catalog.social_crawler`，不再从 Thor 复制对应文件。Commerce 自有 `MAPstore/static/robots.txt` 由 Catalog 提供 GET/HEAD `/robots.txt`，预览网关转发该路径，Catalog 镜像显式携带资产；Thor 原 robots 文件在旧公网入口切换前保留。SEO 定向回归已通过，但没有真实镜像/公网爬虫验收。
Catalog 的 AI 爬虫识别、中间件和可选 GA4 服务端事件现由 `MAPstore.services.shop_catalog.ai_crawler` 持有，SEO 和 Catalog 入口不再导入 Thor 实现，Catalog 镜像不再复制 `thor/platform/infra/ai_crawler.py`。GA 凭据取自 Commerce 进程的 `GA_MEASUREMENT_ID`/`GA_API_SECRET`，缺失则不发送事件。Thor 保留自身爬虫中间件；本地行为与 SEO 回归通过，但没有实构镜像、验证公网访问或 GA4 回执。
独立 Commerce JWT 底座 `MAPstore.identity.tokens` 以 `COMMERCE_JWT_KEYS` JSON keyring 和 `COMMERCE_JWT_ACTIVE_KID` 签发/验证短期访问令牌；要求独立密钥、固定 `iss=commerce`、精确 `aud=commerce-api` 和显式 `kid`，拒绝旧 Thor 令牌。该模块仅处理密码学令牌，不查询当前账号、店铺成员关系、撤销状态，也未装入默认 Commerce 服务镜像或代替现有 `/v1/auth/*`。独立身份库、登录/迁移/撤销、所有 Commerce 调用方和网关切流仍是后续门禁；不可将本地令牌单测当作身份上线验收。
`MAPstore.core.db_bindings` 现定义 Catalog/Order/Support/ERP 的逻辑库名，Commerce 服务中仅需要这些名称的导入不再借用 `thor_platform.db_bindings`；Dockerfile 的公共 Commerce stage 复制该模块。传入当前共享 DB 会话工厂的字符串值未变；`tables_of`/`TABLE_DB`、平台库引用、共享 ORM Base、物理 DB 连接及 schema 发布链仍未独立。
Order 的 Stripe webhook 处理代码消费 `checkout.session.completed`、`checkout.session.async_payment_succeeded`、`charge.refunded`、`charge.dispute.created` 四类事件；运营侧订阅与真实回执仍须按当前部署环境核对，不能仅由代码断言推定已配置。
本地 `npm run build:erp` 已生成当前页面资产，服务侧入口测试通过；Vite 的未来 native config loader 对 `__dirname` 有兼容警告。

## 关键环境变量

| 变量 | 说明 |
|---|---|
| `STRIPE_SHOP_KEY` | Stripe 收单密钥（实体商品） |
| `STRIPE_SHOP_WEBHOOK_SECRET` | Stripe Webhook 签名密钥 |
| `WAFFO_MERCHANT_ID` | Waffo 数字商品支付商户 ID |
| `TRACK17_API_KEY` | 17TRACK 物流轨迹 API |
| `FOURPX_APP_KEY` | 4PX 物流 API |
| `YUNEXPRESS_APP_ID` | YunExpress 物流 API |
| `SHOP_PUBLIC_URL` | 商城门面 URL |

## 前端

```bash
cd MAPstore/webfront
npm ci                  # Node.js 22.12+，使用仓库锁文件及测试依赖
npm run dev:erp          # ERP 开发服务器
npm run dev:shopfront    # Shopfront 开发服务器
npm run build            # 构建全部
npm run verify:development # 组件/契约、类型检查、构建与生产 mock 禁用检查
```

买家结算必须提交服务端 `quote_id` 和原样 `quote_snapshot`；报价缺失、过期、金额篡改或费用不完整时拒绝支付创建。平台管理保留 `/v1/platform/*` 鉴权代理，业务数据仍归独立服务所有。[2026-09-22 验证记录](../docs/verification/commerce-20260922/README.md) 区分本地回归、配置契约和未执行的生产验证。

## 产品边界

- ERP 是桌面端产品（web-only for desktop browsers），不提供手机版。
- Shopfront 支持移动端浏览器。
- ERP 的 storefront editor mobile preview 代表买家商城，必须保留。

## 部署

- Docker: `MAPstore/services/Dockerfile.microservice`（4 stage: catalog/order/support/erp）
- K8s: `MAPstore/deploy/k8s-shop.yaml`（namespace: `shop`）
- K8s 身份依赖：`shop/api:80` 代理到已部署的 `thor/api:80`，必须统一 JWT/Redis/内部令牌，并启用清单要求的 Ingress 内部路径拒绝策略。代理不部署 Agent worker。
- 镜像名: `shop-catalog:local`, `shop-order:local`, `shop-support:local`, `shop-erp:local`
