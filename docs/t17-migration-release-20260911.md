# T17 迁移、备份与回滚门禁

日期：2026-09-11

## 范围与事实

本 runbook 覆盖当前发布准备涉及的迁移链 0198 -> 0199 -> 0200 -> 0201 -> 0202 -> 0203/0203b -> 0204。其中：

- 0199 创建平台类目映射表，并启用平台专属 RLS/授权。
- 0200 为 product_attributes 增加买家筛选表达式索引。
- 0201 为 marketplace_offer_audits 增加不可变触发器和函数。
- 0202 为既有 shop_promo_rules 增加乐观并发 version 列；其 downgrade 故意拒绝，以避免删除并发安全边界。
- 0203 为 marketplace identity governance，保留既有 revision；0203b 为尚未部署的 order content attribution 分支，仅修复 revision 标识，不修改 schema/业务 SQL。
- 0204 为无 schema 操作的 merge-only revision，双父为 0203 和 0203b，是唯一 release head。

空库 alembic upgrade head 不是本轮 gate：当前历史 0192 与初始模型存在重复 commerce_kind 加列冲突。gate 从真实前置 revision 0198 建立最小前置表形状，再执行本轮完整链条，避免把历史空库问题隐藏成“通过”。

## 服务启动依赖

1. PostgreSQL owner 数据库可连接并通过健康检查。
2. 在应用服务启动前执行并核对 0199 -> 0200 -> 0201 -> 0202。
3. 启动 Catalog（0200/0201/0203 的表拥有者）和 Order（0202/0203b 的表拥有者）。
4. 两个 owner 就绪后启动 ERP/API gateway；再执行健康、就绪和浏览器/API smoke。
5. 任一迁移、关键对象、备份列表或恢复检查失败，门禁保持 fail-closed，不启动发布流程。

## 回滚边界

- 0200：应用兼容旧索引状态后，可回退到 0199，只删除该索引。
- 0201：应用不再依赖数据库拒绝变更后，可回退到 0200，只删除触发器和函数。
- 0202：不可用数据库 downgrade；先回滚应用代码，保留 version 列，必要时从已核验的备份恢复。不得用手工删列替代恢复演练。
- 0203：身份审计/版本并发安全边界不可直接 downgrade；先回滚应用代码并恢复已核验备份。
- 0203b：order content attribution 的列/索引可在兼容性确认后 downgrade，本地门禁已单独验证。
- 0204：merge-only，无 schema 操作；回滚需按两个父分支和应用兼容性共同判断。
- 0199：本轮不执行删除映射数据的 downgrade；需要回退时走已核验备份/恢复，并由平台数据 owner 决定数据边界。

## 真实本地演练命令

    T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' \
      .venv-test/bin/python backend/scripts/t17_migration_release_gate.py \
      --output /private/tmp/map-t17-migration-release

脚本只接受 127.0.0.1/localhost/::1、端口 55439、数据库 postgres，拒绝 ENV=production，拒绝从通用 DATABASE_URL 回退。它创建随机 t17_migration_* 和 t17_downgrade_* schema，执行后只清理这两个临时 schema；不删除真实业务数据。

## 备份、恢复与证据

脚本用 pg_dump --format=custom --no-owner --no-acl --schema=<random-schema> 生成临时演练备份，用 pg_restore --list 检查归档目录，再 drop/recreate 临时 schema 并用 pg_restore --clean --if-exists 恢复。检查内容包括 Alembic revision、0200 索引、0201 触发器/函数、0202 version 默认值、历史行保留及 UPDATE/DELETE 被触发器拒绝。

机器可读结果：/private/tmp/map-t17-migration-release-20260911/release-manifest.json。该 manifest 明确记录 production_backup_completed=false、deployed=false、real_environment_data_deleted=false；本地 dump 不是生产备份证明。

## Fail-closed gate

只有以下全部为真才允许进入后续发布审批：数据库地址为 loopback 测试库；迁移版本达到 0204 且 heads 唯一；0203/0203b 两分支关键对象和 0202 version 存在；历史数据未丢；审计 UPDATE/DELETE 被触发器拒；适用的 0203b/0200/0201 downgrade 真实去除对象，0203 边界 downgrade fail-closed；custom dump 有效且 restore 后上述检查再次通过。任何异常均写入 manifest、退出码非零，并保留证据，不输出“部分通过”作为放行结论。

本演练没有部署生产，也没有完成或声称完成生产备份。

## 0203 分支标识修复与 0204 merge gate（2026-09-11）

本次最小修复保留 marketplace identity migration 为 `0203`。尚未部署的 order content attribution migration 已同步改名为 `20260911_0203b_order_content_attribution.py` 并将 `revision` 改为 `0203b`，其 schema 和业务 SQL 未修改。新增 `20260911_0204_merge_marketplace_identity_and_order_content.py`，仅声明 `down_revision=("0203", "0203b")`，无 schema 操作。`0192` 仅增加了对既有列、约束和索引的条件检查，解决历史路径重复加列，不改变已部署 revision 语义。

真实门禁命令：

`T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. ./.venv-test/bin/python backend/scripts/t17_migration_release_gate.py --output /private/tmp/map-t17-migration-release-20260911`

结果为通过：`alembic heads` 唯一为 `0204`；全新随机 schema 从 base 到 `0204` 成功，`0203` 与 `0203b` 两分支的表、列、索引、约束和触发器均存在；已有旧 `0191` 状态升级到 `0204` 成功；`0203b -> 0202` 与 `0201 -> 0199` 的适用 downgrade 成功；身份治理边界的 head downgrade 按预期拒绝；custom `pg_dump`、`pg_restore` 和恢复后关键对象复验成功。脚本创建的所有随机 `t17_*` schema 已清理。

机器可读证据为 `/private/tmp/map-t17-migration-release-20260911/release-manifest.json`，对应 dump、restore list 和 restore log 也在同目录。该 manifest 明确记录 `production_backup_completed=false`、`deployed=false`、`real_environment_data_deleted=false`；本地演练不等同于生产备份、部署或生产放行。

## 本次执行结果

最终命令退出码为 0，release-manifest.json 的 gate_passed=true。真实本机测试库中完成 fresh base -> 0204、旧 0191 状态 -> 0204、两分支关键对象检查、审计 UPDATE/DELETE 拒绝、0203 head downgrade fail-closed、0203b -> 0202、0201 -> 0199，以及 custom dump/restore 后复验。未设置 T17_MIGRATION_DATABASE_URL 的负向命令退出码为 1 且 gate_passed=false。

证据目录为 /private/tmp/map-t17-migration-release-20260911/，包含最终 release-manifest.json、随机 schema 的 custom dump、restore-list 和 restore-log。数据库查询确认 `t17_schema_count=0`；production_backup_completed=false、deployed=false、real_environment_data_deleted=false。

## 0206 最终本地 PostgreSQL 复验（2026-09-11）

当前 head 已推进到 `0206`。T17 gate 脚本已更新为检查 `0203/0203b/0204s -> 0204 -> 0205 -> 0206`，并补充 `0205 -> 0206` 双次升级、`0206 -> 0205` 适用降级、两张 Order 售后表的 `decision_reason`/`decision_operation_key`、排期 `operation_key` 及恢复后同一组关键对象。

最终命令：

```bash
PGCLIENTENCODING=UTF8 \
T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' \
PYTHONPATH=backend:. ./.venv-test/bin/python \
  backend/scripts/t17_migration_release_gate.py \
  --output /private/tmp/map-t17-migration-release-0206-final3-20260911
```

最终 manifest：`/private/tmp/map-t17-migration-release-0206-final3-20260911/release-manifest.json`，`gate_passed=true`。包含 fresh/head、历史 `0191`、分支合并、`0205 -> 0206` 双次幂等升级、`0206 -> 0205`、`0203b -> 0202`、`0201 -> 0199`、head downgrade fail-closed、custom dump/restore、恢复后关键列/版本和临时 schema 清理证据。custom dump、restore list、restore log 均位于同目录。

缺 URL 负向 manifest：`/private/tmp/map-t17-migration-release-0206-no-url-20260911/release-manifest.json`，退出非零且 `gate_passed=false`；它拒绝 `DATABASE_URL` fallback。全链 SQLite Alembic 未作为生产门禁执行；既有 `0203` SQLite `ALTER COLUMN ... DROP DEFAULT` 仅记录为测试后端限制。两次早期失败 manifest 仍保留：`/private/tmp/map-t17-migration-release-0206-20260911/release-manifest.json` 和 `/private/tmp/map-t17-migration-release-0206-final-20260911/release-manifest.json`。
