# MAP 项目长期记忆

## 出海平台业务定位（2026-08-09 确认修正）
- **定位：Shopify 式多商家 B2B 平台**（多商家各自开店上架、买家跨店采购的 SaaS 平台），**不是对标米思米/怡合达**（此前云端记忆有误，已由用户明确纠正）
- 三端架构对应 Shopify：平台管理端（console /admin/）≈ Shopify Admin；卖家管理端（ERP /erp）≈ 商家后台；买家端（/shopfront/）≈ Storefront
- 当前差距：商品主档仍在**平台租户**（自营），要达到 Shopify 式多商家需将商品归属迁到各商家租户、前台按店铺隔离

## 项目结构（2026-08-06 拆分后）
- `backend/` 总后端：app（FastAPI）+ alembic + browser + deploy + flink + sandbox + scripts + sidecar + tests + requirements + alembic.ini + pytest.ini
- `agent/` 智能体独立微服务：main.py（入口）+ runtime/{agents,state,tools}.py + memory/ + skills/，`agent/__init__.py` 为对外能力入口
- `services/` 电商微服务：shop_common.py（共享辅助）+ shop_catalog/ + shop_order/ + shop_support/，各自 main.py + api.py + requirements.txt；通用镜像 services/Dockerfile.microservice
- `client/` 客户端：desktop/（Tauri 壳）
- `webfront/` Web 前端：apps/{client,console} + packages/shared（npm workspaces）
- 根目录保留：docker-compose.yml、Dockerfile、.github/、README.md、.env*、docs/

## 微服务边界（重要）
- **前台 /v1/shop/\***：catalog（products/categories/reviews/images）、order（orders/coupons/quote/zones/returns/addresses/guest）已迁入 services/ 微服务
- **/v1/support/\***：已迁入 services/shop_support/
- **管理端 /v1/platform/\*** 电商端点：仍留在 backend（平台管理面，依赖 padm 鉴权）——前后台分离边界
- **backend/app/main.py 聚合微服务路由**：单进程部署时兼容；独立部署时各微服务进程承载
- **共享层**：app.domain.models / app.infra / app.config / app.platform_services（shop_tax/shop_rma/stripe_shop/shop_mail/waffo 留在 backend）供微服务引用

## 运行约定（关键！）
- **后端代码必须在 `backend/` 目录下运行**（`cd backend`）
- agent 包在根目录，运行 backend 代码需让 Python 找到 agent：
  - 本地：`PYTHONPATH=..`（相对路径，仅对 ignore_environment=0 的 Python 生效）
  - pytest：pytest.ini 已配 `pythonpath = . ..`，无需手动设置
  - Docker：Dockerfile 已配 `ENV PYTHONPATH=/srv/backend:/srv`
- 本地开发：`cd backend && PYTHONPATH=.. uvicorn app.main:app --reload`
- 迁移：`cd backend && alembic upgrade head`（迁移脚本只依赖 app.infra.db / app.domain.models，无需 agent 路径）

## 本机环境注意事项
- `.venv-test` 基于 AIDI Python（C:\Users\Public\Applications\AIDI_3.3.0_stable_20250606），以 `ignore_environment=1` 运行 → **命令行 PYTHONPATH 环境变量不生效**（pytest 通过 pytest.ini 配置仍正常）
- `app/runtime/sandbox_local.py` 使用 `resource`（Unix 模块），Windows 本机无法导入该模块，测试需排除 `test_sandbox_local.py`；Linux/CI/Docker 正常

## 测试
- 533 项测试全绿（Windows 排除 test_sandbox_local.py）
- alembic 28 个迁移（0001→0028）在 sqlite+aiosqlite 下完整执行验证通过
- app.main 可完整加载，191 条路由
