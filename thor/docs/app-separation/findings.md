# Thor / Commerce 拆分：现状发现

## 已确认要求

- 用户明确要求彻底拆开，不设共享运行包。
- Thor 和 Commerce 各自拥有源码与运行时；交互经服务接口。
- 用户进一步确认账号和会话也完全独立，不维持统一登录。

## 代码现状

- `thor_platform/` 位于仓库根目录，约 17 个源文件；它同时包含 Thor Agent 与 Commerce 的配置、数据库、观测逻辑。
- `MAPstore/` 中 111 个文件引用 `thor_platform`，另有 59 个 Python 文件直接引用 `thor.*`。
- Commerce 微服务 Dockerfile 从 `thor_platform/`、`thor/` 和 `thor/scripts/` 复制代码；Shop Compose 仍启动 `thor.platform.main:app`。
- `thor/alembic/versions/` 同时包含 Thor 和 Shop 的迁移，部分迁移直接导入 `MAPstore` 模型。
- `backend/tests/` 留有 546 个测试文件，归属未拆分。
- Thor 客户端 Vite 输出路径仍指向旧 `backend/`；发送消息类型不含 `application_id`，而当前后端要求它非空。
- `thor/alembic/env.py` 在 Thor 迁移链中加载了 Commerce ORM；历史版本中亦有直接导入 `MAPstore` 的迁移。
- `docker-compose.shop.yml` 的 `api` 服务仍运行 `thor.platform.main:app`，承担身份和 Shop 网关职责；Shop 服务通过 `PLATFORM_SERVICE_URL` 调它。
- `thor_platform/db_bindings.py` 同时注册 Thor 的 PLATFORM/AGENT_CONTROL 和 Commerce 的 CATALOG/ORDER/SUPPORT/ERP 表；不是单纯移动目录即可拆开。
- `MAPstore/runtime/auth.py` 验证 Thor JWT、查共用 Redis 的撤销标记，并对 ERP/客服等路径调用 Thor 平台身份接口；因此账号拆分需要新 Commerce 身份权威，不只是替换 import。
- `thor/domain/models.py` 同时含 Tenant/User/TenantMember 等身份表与 SellerShop 等 Commerce 表；`thor/platform/api/routes_platform.py` 混合 Agent 平台指标和 Shop 管理聚合。
- `thor/platform/api/routes_store_gateway.py` 把 `/store`、`/v1/shop`、ERP 等请求代理到 Commerce；最终应由 Commerce 自身网关持有。
- Shop K8s 现以 `api.thor.svc.cluster.local` 作为身份代理上游；最终部署必须移除这条运行依赖。

## 待验证

- 全部直接与动态导入边界、配置环境变量和测试夹具的真实分布。
- Commerce 独立入口替代 Thor 平台网关所需的路由、身份与会话契约。
- 历史迁移切换的生产数据库回滚与数据一致性策略。
- 用户已选独立账号与会话；需要保留 Commerce 业务引用 ID，并在切换时令旧跨应用令牌退出，不迁移明文凭据或活跃会话。

## 参考位置

- `thor_platform/config.py`, `thor_platform/db.py`, `thor_platform/db_bindings.py`
- `MAPstore/services/Dockerfile.microservice`, `docker-compose.shop.yml`
- `thor/platform/main.py`, `thor/alembic/versions/`, `backend/tests/`
- `thor/webfront/apps/client/src/pages/ChatPage.tsx`, `thor/webfront/apps/client/vite.config.ts`
- `thor/docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md`（待书面审阅的目标方案）
