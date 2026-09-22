# Commerce (Shop) — 跨境电商

Commerce 是一个面向多商户的跨境电商零售市场应用，包含商品目录、订单、履约、ERP 和买家商城前端。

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
