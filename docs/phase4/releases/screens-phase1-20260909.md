# Admin / ERP 经营大屏一期（已上线）

2026-09-09 05:30 UTC 完成真实浏览器验收。

- Admin：`https://admin.metaflowing.com/admin/screen`，平台总览和导航「全商城大屏」可进入。
- ERP：`https://erp.metaflowing.com/erp/screen`，工作台和导航「经营大屏」可进入。
- 两端均为桌面产品，支持窗口布局、全屏、每分钟自动刷新、暂停、手动刷新、明细与业务入口。
- Admin 覆盖全商城交易、店铺状态/低库存、购物事件、退款/入驻/提现待办和支付通道配置；ERP 使用当前店铺五个经营接口。

## 数据口径与边界

平台总览必须在 `require_platform_admin` 验证之后提升本次只读查询的 RLS 上下文，不能沿用管理员的成员租户作为平台数据范围。生产初次验收复现数据库 1 家店铺而管理员总览返回 0 家；本次仅修复 `routes_platform.overview` 和 `routes_platform_commerce.admin_list_shops` 两个读取函数。最终真实管理员总览、店铺列表、待审核计数均与权威数据库集合一致；普通账号对两个入口均为 403。实际生产只有一个可用于此次验证的管理员成员范围，未创建额外账号或店铺来扩充验收。

金额接口未返回币种和汇率，页面明确标示未换汇合计，不将其呈现为统一币种收入。平台订单统计排除测试订单，ERP 沿用店铺统计口径，二者不承诺数值直接相等。行为数据是事件次数，不冒充独立访客或转化率；平台注册用户也不冒充商城买家。平台店铺列表只做状态和库存监控，不将买家租户订单归属当作卖家销售排名。旧版提现接口仅返回最近 200 条，满额时显示 ≥200。接口失败显示未知；不填充模拟业务数据。支付配置保持原有沙盒状态，本次不切换支付环境。

## 验证

- `cd webfront && npm run typecheck --workspace @map/console`：通过。
- `cd webfront && npm exec --workspace @map/console -- vite build --outDir /tmp/map-admin-screen-build`：通过。
- `cd MAPstore/webfront && npm run typecheck --workspace @map/erp`：通过。
- `cd MAPstore/webfront && npm exec --workspace @map/erp -- vite build --outDir /tmp/map-erp-screen-build`：通过。
- `node webfront/scripts/verify-marketplace-screen.mjs`：本地 Playwright 夹具验证桌面/全屏、订单/金额切换、状态/名称筛选、刷新暂停、失败/零值区分、恢复和非管理员拒绝；通过。
- `node MAPstore/webfront/scripts/verify-operations-screen.mjs`：本地 Playwright 夹具验证 7/30 日、指标切换、桌面窗口、全屏、失败恢复、成员链接权限及平台管理身份拒绝；通过。
- `.venv-test/bin/python -m pytest -q --no-cov -o addopts='' backend/tests/test_platform_api.py backend/tests/test_erp_account_boundary.py backend/tests/test_erp_multistore.py`：26 项通过，包含新增授权后提升上下文及非管理员不提升的回归。
- `public-verify.py`：最终镜像上 42 项公网门禁通过，包括 32 个资源、两端 SPA 深链、健康/就绪及匿名 401。
- `scope-verify.py`：真实管理员数据与生产数据库店铺集合一致，普通账号 403。
- `browser-verify.mjs`：最终两端生产页面用真实 API 验证主指标、全屏、刷新和趋势控制；无页面异常或 API 失败。最后一次浏览器验收共撤销 4 个初始/交换会话；凭据只存临时私有文件，结束销毁。测试会话签发、旧部署连接均获得本次用户明确授权。

证据在 [screens-phase1-20260909/evidence](screens-phase1-20260909/evidence/)。生产截图为实际数据，不是本地夹具截图。

## 发布与回滚

静态目录：`/opt/map/releases/screens-phase1-20260909/admin`、`erp`；保留旧版哈希资源供已打开的页面使用。API 最终镜像 `map-api:screens-phase1-20260909`（`f2a2b4f5de2d`），以现网镜像 SHA `3d87e24308bdafdc36d6f4ab0542686aa09fea2632e51224e6812cc3b0789cfe` 为固定基底，仅插入两个函数的 RLS 上下文调用，未覆盖工作区其他开发中的后端代码。无数据库迁移，无密钥或支付配置更改，Agent 与其他业务服务未部署。

两次切换都只重建 `map-api-1`，发布脚本核验所有其他运行服务的容器 ID 保持不变。健康、公网资源、最终跨租户验收均在自动回滚保护内。生产原有 orphan 迁移容器提示未作处理。

如需仅回滚 API 范围修复：恢复 `/opt/map/releases/screens-phase1-20260909/scope-fix/compose-before.yml` 为 `/opt/map/docker-compose.override.yml`，在 `/opt/map` 执行 `docker compose up -d --no-deps --no-build api`。这会恢复旧范围缺陷，应仅用于紧急恢复。

如需回滚整个一期：恢复 `/opt/map/releases/screens-phase1-20260909/compose-before.yml`，执行相同命令并复验健康与两端入口。静态资源备份为同目录 `admin-before` / `erp-before`，不需要数据回滚。
