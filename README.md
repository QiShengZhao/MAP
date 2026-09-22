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

Thor 已完成 M0 调用身份账本、M2 的 Workflow→Workflow 持久派发与等待/结果恢复切片，以及 A2A 持久委派计划的 Task 1 状态契约。0214 为 `Run` 增加委派模式、输入/输出载荷与派发代数，`waiting_children` 进入 Run 状态机和并发配额统计，并增加受正整数校验的深度/超时配置。0214 的兼容形态检查要求精确物理列类型，并通过 PostgreSQL catalog OID 绑定和 schema-qualified DDL 锁定实际 `runs.status` 枚举；标量默认值校验会消费完整 SQL 表达式，只接受精确字面量、无害外层括号和规范 PostgreSQL cast，拒绝拼接、算术、尾随 token、注释及大小写错误的模式值。重复升级保留对象归属，回退测试覆盖所有旧状态与代表性行数据。该 Task 1 已通过本地定向测试和迁移单 head 扫描；隔离 PostgreSQL T17 已显式尝试但因本机 `127.0.0.1:55439` 拒绝连接而 fail closed，不能声明实库排练通过。Task 1 尚未部署，也不包含 checkpoint、child Run 创建、等待/唤醒或完整 A2A 运行时。Agent→Agent、Workflow→Agent、Agent→Workflow、根预算、跨类型取消/等待环和稳定公共输出契约仍待后续任务完成。详细边界与验证证据见 [Thor README](thor/README.md) 和 [System RSI 路线](thor/docs/system-rsi/delivery-roadmap.md)。

## 快速启动

```bash
# Thor + Commerce + 基础设施
cp .env.example .env
docker compose up -d

# 仅 Thor
cp thor/.env.example .env
docker compose -f docker-compose.thor.yml up -d

# 仅 Commerce
cp MAPstore/.env.example .env
docker compose -f docker-compose.shop.yml up -d
```

Commerce 前端开发：

```bash
cd MAPstore/webfront
npm install
npm run dev:erp
npm run dev:shopfront
```

## 验证入口

```bash
cd MAPstore/webfront
npm run typecheck
npm run build
```

后端测试位于 `backend/tests/`；迁移和发布校验脚本位于 `thor/scripts/`。运行测试前请按相应应用 README 配置数据库、内部服务 URL 和支付/物流等外部凭据。

## 约束

- 不将 Commerce 业务逻辑重新放回 Thor，也不让 Commerce 直接写 Thor 或其他 Commerce 服务的业务库。
- 任何代码、配置、测试、迁移或部署变更必须同步更新本 README 或相应应用 README。
- 生产配置中的密钥只通过环境变量或受管密钥提供，不能提交到仓库。
