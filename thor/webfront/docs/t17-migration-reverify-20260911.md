# T17 迁移、备份恢复终验复验

日期：2026-09-11

## 结论

本次复验在本机 loopback PostgreSQL `127.0.0.1:55439/postgres` 的显式随机
`t17_*` schema 内通过。迁移扫描、fresh base -> head、历史 `0191` -> head、
两个原分支合并、适用 downgrade、head downgrade fail-closed、custom
`pg_dump`/`pg_restore` 和恢复后关键表/版本复验全部通过。

这不是生产备份、生产部署或生产放行证明。最终 manifest 明确记录：

- `gate_passed=true`
- `production_backup_completed=false`
- `deployed=false`
- `real_environment_data_deleted=false`

本机数据库的 `server_encoding` 是 `SQL_ASCII`。由于历史迁移包含多语言种子
数据，本次仅通过连接级 `PGCLIENTENCODING=UTF8` 进行隔离演练，没有修改数据库
编码、数据库、用户数据或生产配置。

## 迁移缺陷与最小修复

复验开始时发现两个明确问题：

1. 保存搜索 migration 与 release merge 共用 `0204`，revision 扫描报告重复 ID
   且 Alembic 存在两个 head。
2. 共享 RLS SQL 模板含中文行注释；在本机 `SQL_ASCII` client encoding 下，
   fresh migration 在 `0001`/`0002` 及后续历史链发送 SQL 时失败。`0031` 的多语言
   种子数据进一步证明该数据库必须使用 UTF-8 client encoding 才能执行真实链。

只做了迁移基础设施范围内的修复：

- 将未部署保存搜索 migration 改为 `0204s`，父级为 `0203`、`0203b`；
  无 schema 的 `0204` merge 同时合并三条分支，保持唯一 release head `0204`。
- 将共享 RLS SQL 模板中的说明注释改为 ASCII；`0001` 执行前仍过滤 SQL 行
  注释作为防线。RLS 表扫描、策略、触发器和业务 schema SQL 未改变。
- 补充 Alembic revision/迁移编码测试。未修改商城、ERP、业务 API、前端或状态总表。

## 门禁事实

| 门禁 | 事实 | 结果 |
|---|---|---|
| Revision ID | 195 个迁移，无重复 ID | 通过 |
| Alembic head | `0204 (head)`，单一 head | 通过 |
| Fresh base -> head | 随机 schema 升级到 `0204`；0200 索引、0201 审计触发器、0202 version、0203 identity 审计对象、0203b 订单归因对象均存在 | 通过 |
| 历史 `0191` -> head | 旧状态升级到 `0204`；`platform` 与 `t17-legacy-merchant` 的 commerce kind 保持正确 | 通过 |
| 原分支合并 | `0203`、`0203b`、`0204s` 合并到唯一 `0204` | 通过 |
| 适用 downgrade | `0203b -> 0202` 删除归因列/索引；`0201 -> 0199` 删除 0200 索引和 0201 触发器 | 通过 |
| 不可安全 downgrade | head downgrade 按预期拒绝，`head_downgrade_fail_closed=true` | 通过 |
| 缺 URL | 未设置 `T17_MIGRATION_DATABASE_URL` 时退出码 1，manifest `gate_passed=false` | 通过 |
| Custom dump | `pg_dump --format=custom --no-owner --no-acl` 成功，dump 为 `1105716` bytes，`pg_restore --list` 成功 | 通过 |
| Restore | 新建显式恢复 schema 后 `pg_restore` 退出码 0；版本为 `0204`，关键表包含 `shop_saved_searches` | 通过 |
| 清理 | 门禁结束后 `t17_*` schema 数量为 0；独立恢复 schema 也已清理 | 通过 |

## 实际命令

Revision 扫描：

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  backend/scripts/check_alembic_revisions.py backend/alembic/versions
```

迁移扫描测试：

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  -m pytest -q -o addopts='' backend/tests/test_alembic_revision_scan.py
```

最终本地门禁：

```text
PGCLIENTENCODING=UTF8 \
T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' \
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  backend/scripts/t17_migration_release_gate.py \
  --output /private/tmp/map-t17-migration-reverify-pass-20260911
```

## 证据

- 最终机器证据：[release-manifest.json](/private/tmp/map-t17-migration-reverify-pass-20260911/release-manifest.json)
- 清理与摘要：[cleanup-and-summary.json](/private/tmp/map-t17-migration-reverify-pass-20260911/cleanup-and-summary.json)
- 独立恢复关键表复验：[restore-schema-check.json](/private/tmp/map-t17-migration-reverify-pass-20260911/restore-schema-check.json)
- 独立恢复日志：[restore-schema-check.log](/private/tmp/map-t17-migration-reverify-pass-20260911/restore-schema-check.log)
- Custom dump：[t17_head_54513869034346f9ae4e0da08e874e2b-after-head.dump](/private/tmp/map-t17-migration-reverify-pass-20260911/t17_head_54513869034346f9ae4e0da08e874e2b-after-head.dump)
- Restore list：[t17_head_54513869034346f9ae4e0da08e874e2b-restore-list.txt](/private/tmp/map-t17-migration-reverify-pass-20260911/t17_head_54513869034346f9ae4e0da08e874e2b-restore-list.txt)
- 缺 URL fail-closed：[release-manifest.json](/private/tmp/map-t17-migration-reverify-20260911-no-url/release-manifest.json)
- 修复前 SQL_ASCII/Unicode 失败记录：[release-manifest.json](/private/tmp/map-t17-migration-reverify-final2-20260911/release-manifest.json)

迁移测试最终结果：`6 passed`，保留 Pydantic 与 python-multipart deprecation
warnings；它们不影响本次 gate 结果。

## 当前 head `0206` 复验追加记录

在既有 `0204` 复验后，当前 migration head 已推进为 `0206`。最终本机隔离 PostgreSQL gate 通过：`197` 个 migration revision 无重复、单一 head 为 `0206`；fresh 与历史 `0191` 均到 `0206`；`0203/0203b/0204s/0204/0205/0206` 分支链、`0205 -> 0206` 双次升级、`0206 -> 0205`、`0203b -> 0202`、`0201 -> 0199`、head downgrade fail-closed、关键字段/版本、custom `pg_dump -> pg_restore` 和清理临时 schema 均有 manifest 记录。

最终 manifest：`/private/tmp/map-t17-migration-release-0206-final3-20260911/release-manifest.json`。

缺 URL fail-closed manifest：`/private/tmp/map-t17-migration-release-0206-no-url-20260911/release-manifest.json`。

两次早期 gate 失败证据未覆盖：首次为 sandbox 禁止本机 socket，第二次为临时 schema 的 `pg_trgm` 继承问题；修复仅限 T17 gate 的验证生命周期和当前 head/安全拒绝文案适配。全链 SQLite Alembic 不是生产门禁，既有 `0203` SQLite 不兼容只属于测试后端限制。
