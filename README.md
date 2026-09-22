# MAP

MAP 是一个包含两个独立应用的 monorepo：Thor 提供数据中台与 AI Agent 能力，Commerce 提供多商户跨境电商能力。两者共享基础设施，但不共享业务数据库或业务 ORM 写入。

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

Thor 已完成 M0 调用身份账本，以及 M2 的 Workflow→Workflow 持久派发与等待/结果恢复切片：同步子流程会持久化 `ExecutionWait`，父流程以恢复代数挂起并由子终态或补偿扫描唤醒；队列完成和 Redis 丢失投递补偿已有定向回归。该状态不代表完整 M2 或生产上线，Agent→Agent、Workflow→Agent、Agent→Workflow、根预算、跨类型取消/等待环和稳定公共输出契约仍待开发。详细边界与验证证据见 [Thor README](thor/README.md) 和 [System RSI 路线](thor/docs/system-rsi/delivery-roadmap.md)。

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
