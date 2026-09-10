# 商城生产发布门禁（VPS Compose）

商城现网采用 VPS Docker Compose；Kubernetes 清单仅作备用拓扑。发布前不得跳过以下门禁。

## 发布前

1. 生产密钥管理中配置 JWT、内部 RPC、`SECRET_ENCRYPTION_KEYS`、支付及对象存储凭据，禁止写入仓库或命令历史。
2. 对 Catalog、Order、ERP、Support 四个 PostgreSQL 分别执行 `backend/scripts/shop_backup.sh`，将 dump 与 SHA-256 清单复制到异机加密存储。
3. 至少选择一份最新备份，在名字含 `drill`/`restore_test`/`scratch` 的隔离数据库执行 `backend/scripts/shop_restore_drill.sh`，保存成功日志。
4. 对**已有** Order/ERP 物理库，使用外置、权限为 `0600` 的发布环境文件执行专属 schema gate（不要把连接串写入命令历史）：

   ```bash
   SHOP_ENV=/etc/map/shop-production.env
   docker compose --env-file "$SHOP_ENV" --profile commerce-release run --rm commerce-schema-release
   # 需要窄范围回滚/补发时，明确选择单库；另一个 owner 不会被连接。
   docker compose --env-file "$SHOP_ENV" --profile commerce-release run --rm commerce-schema-release \
     python scripts/commerce_schema_release.py apply-and-verify --target order
   ```

   该任务只接受 `ORDER_DATABASE_ADMIN_URL` / `ERP_DATABASE_ADMIN_URL`，在每个 owner 独立事务中做增量
   bootstrap、receipt guard、该 owner 的 RLS/runtime grant 及 verify。它拒绝 `DATABASE_URL`、共享回退和
   Platform/Agent/Catalog/Support URL；**禁止**对 Order/ERP 运行 `scripts/init_db.py`、通用
   `alembic upgrade head`、`split_databases.py migrate` 或 `schema-prune`。ERP 遗留的 `erp_agent_*` 表只会
   被报告为 unmanaged，绝不会创建、删除、读行、改 schema、授予权限或重写 RLS。
5. 运行 `PYTHON=.venv-test/bin/python SHOP_BASE_URL=https://shop.metaflowing.com backend/scripts/shop_release_gate.sh`。任何公开 API 非 2xx、JSON 非法、迁移多头、边界/支付测试或前端构建失败都阻断发布。
6. Order/ERP 的 RLS 复核由上一步 `commerce-schema-release` 的 `verify` 完成；要单独只读重检，运行 `python scripts/commerce_schema_release.py verify --target order` 或 `--target erp`。`backend/scripts/check_rls.py` 属于 Platform/Agent 迁移流程，不得作为商城 Order/ERP 发布入口。

## 发布与交易烟测

1. 只发布带不可变 commit SHA 的四个商城镜像，执行迁移 job 后依次启动 catalog、order、support、erp，再启动平台 gateway。
2. 检查 `/healthz`、`/v1/shop/products`、`/v1/shop/categories` 和 `/store/`。商品、分类为空可以发布，500 不可以。
3. 使用支付方 sandbox 创建一笔最小金额订单，完成支付回调、订单 paid、发货、退款；核对订单号、支付 provider、退款 ID、审计与账务金额。未配置 sandbox 凭据时只能开放内测，不能开放真实收款。
4. 检查 `/erp/` 标题为“电商工作台”，确认本次静态产物与 API 镜像使用同一 commit。

## 回滚

应用镜像回滚到上一个 SHA；数据库迁移只允许经审查的前向修复。若发生数据损坏，先停止写流量，再从已验证备份恢复。每次发布证据必须包含 commit、迁移 head、备份清单哈希、恢复演练时间、门禁日志与 sandbox 交易编号。
