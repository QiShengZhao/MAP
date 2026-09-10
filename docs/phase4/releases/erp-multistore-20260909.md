# ERP 多自营商城交付记录（已上线）

2026-09-09 已部署 `map-api:erp-multistore-20260909`，公网 69 项验收通过，
覆盖自营、平台管理与普通商户三种身份。仅 `map-api-1` 重建，其他服务容器保持原样。
Admin/ERP 新前端作为版本化只读挂载随本次 API 发布生效。

## 设计决策

`tenants.commerce_kind` 是 Platform 认证域的经营类型权威字段，取值为
`merchant` 或 `self_operated`。迁移 `0192` 只在回填时使用 canonical `platform`
slug，将它标记为自营，其余历史租户标记为商户；运行时不再把 slug 当作授权规则。
公开注册和 `/v1/auth/tenants` 创建入口固定创建 `merchant`。平台管理员通过
`/v1/platform/tenants/{tenant_id}/commerce-kind` 以及
`/self-operated-members/{user_id}` 管理商城标记和账号成员关系；也可调用
`POST /v1/platform/self-operated-stores` 原子创建自营租户、active SellerShop
和首位 operator 成员。

非平台账号的 ERP 经营范围按 self-operated 授权优先投影；历史自营账号遗留的
merchant 成员关系保留但永远不进入 ERP 经营列表，避免既有自营账号升级后无法登录。
无 self-operated 授权的账号只返回 merchant 列表。自营账号的 ERP session 只返回其
self-operated 商城列表，服务端每次
交换都会重新核验成员关系和类型。

## 修改范围

- `backend/app/domain/models.py`：Tenant 类型字段、CHECK 约束与索引。
- `backend/alembic/versions/20260909_0192_tenant_commerce_kind.py`：字段与历史类型回填。
- `backend/app/security/erp_identity.py`：账号类型判定、成员范围和混合类型隔离。
- `backend/app/api/routes_auth.py`、`routes_platform.py`、`routes_platform_commerce.py`：安全切换、平台管理员管理入口和店铺类型 DTO。
- `MAPstore/webfront/apps/erp/src/components/Layout.tsx`：自营商城切换器、键盘操作、状态与缓存清理。
- `MAPstore/webfront/apps/erp/src/pages/ProductsPage.tsx`、`SupportPage.tsx`：将商品编辑和客服草稿接入切换前的未保存检查。
- `webfront/apps/console/src/pages/ShopsPage.tsx`：平台管理员创建自营商城、选择首位经营账号及增删后续经营账号。
- `webfront/packages/shared/src/types.ts`、`README.md`：DTO 与能力文档同步。

## 本地验证

- 发布前新增切换第二家商城后再次交换会话仍保持第二家商城的回归；多商城 5 项测试再次通过。

- `.venv-test/bin/python -m pytest -q --no-cov -o addopts='' backend/tests/test_erp_multistore.py backend/tests/test_erp_account_boundary.py backend/tests/test_platform_api.py backend/tests/test_shop_sellers.py backend/tests/test_alembic_revision_scan.py`：44 项通过，覆盖迁移回填、多商城会话、创建/授权/撤权、商户与平台管理员拒绝路径、店铺治理及 Alembic 链检查。
- `npm run build`（`MAPstore/webfront/apps/erp`）：通过。
- `npm run build --workspace @map/console`（`webfront`）：通过。
- `PYTHONPATH=.. ../.venv-test/bin/alembic -c alembic.ini heads`（`backend`）：唯一 head 为 `0192`。
- `git diff --check`：通过。

## 上线迁移顺序与风险

先在 Platform 数据库备份并执行 `0192`，检查 canonical 租户类型、历史自营账号
成员关系和回填计数；再部署认证与平台管理 API，最后部署 Admin 和 ERP 静态资源。
迁移不会删除任何成员关系或租户业务数据；历史自营账号的 merchant 成员关系保留，
但 ERP 权威会话只返回 self-operated 商城。完成后用真实账号验证多商城列表、切换、
撤权即时生效、普通商户/平台管理员拒绝路径，再逐步放量。
以上为发布前验证；本次生产迁移与上线结果见下节。

## 2026-09-09 生产发布执行

发布目录：`/opt/map/releases/erp-multistore-20260909`。现网 API 基底为
`map-api:erp-accounts-20260909-r2`，新镜像为 `map-api:erp-multistore-20260909`。
`multistore-package.py` 只上传本次符号与前端，`multistore-prepare.py` 在服务器内
对生产快照应用补丁；不覆盖其他开发中的本地变更。

应用 DB 用户 `platform_runtime` 无 DDL 权限，直接调用迁移被拒绝；默认库也不是
运行库，默认库上的迁移因自营数量保护失败完整回滚。核对 API 实际连接到
`agent_platform_local_20260827` 后，完成该库 `pg_dump --format=custom` 和
`pg_restore --list` 校验，再由 DB 所有者在事务内执行与 `0192` 相同的加列、回填、
非空约束、CHECK 与索引。实际回填：自营 1 家、商户 11 家，成员关系数量不变。
运行库备份为 `platform-runtime-before.dump`，结果为 `migration-owner.log`。
共享历史 Alembic 版本不推进，防止误标记其他服务迁移。

发布后 `/readyz`、`/healthz`、真实账号的身份、经营/治理隔离、SPA 路径与前端资源
哈希共 69 项通过。测试会话由平台临时签发，校验后撤销；未创建示例商城或业务订单。
当前真实自营商城仍为 1 家，管理员可在“商家与自营商城”中新建其他商城并授权经营账号。
多商城切换与刷新保持由本地真实 API 回归验证。

如需回滚，恢复发布目录中的 `compose-before.yml` 为 `/opt/map/docker-compose.override.yml`，
然后执行 `docker compose up -d --no-deps --no-build api`；保留兼容旧版的新增字段。
数据库备份 1,198,784 字节，保存于服务器发布目录，未下载生产数据。
