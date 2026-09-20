# T09 PostgreSQL 规模与查询计划终验

日期：2026-09-11

## 范围

本终验只覆盖 Catalog/saved-search 后端、相关索引/迁移和测试。性能数据是隔离 PostgreSQL 中明确标注的 synthetic performance fixture，不是商家业务数据；没有 mock API 成功、没有调用生产 provider、没有部署，也没有真实支付。

## 验收口径

- Catalog fixture：目标租户 12,000 条商品，另一个租户 3,000 条商品，30,000 条动态属性，另含变体和已发布评分。
- 过滤与排序：租户、类目、品牌、动态属性、库存、评分、价格和 `zone_id` 目的地硬条件全部进入同一条查询，在 `ORDER BY price ASC, id DESC` 后才 `OFFSET/LIMIT`。
- 稳定分页：比较前两页 40 条与 fixture 计算出的完整过滤结果，断言无重复、无漏项且总数一致。
- 查询计划：记录动态属性索引迁移前后 `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`，确认表达式索引可用，并记录自然计划的节点、索引名和耗时。耗时仅是本机一次性观察，不外推生产 SLA。
- saved-search：真实 PostgreSQL RLS 验证租户不可见；Catalog API 的 `tenant_id + user_id` 组合条件验证账号隔离；记录保存搜索查询计划。

## 执行与证据

执行命令：

```bash
T09_PG_FINAL_URL=postgresql://map_test@127.0.0.1:55439/postgres \
T09_PG_FINAL_REPORT=/private/tmp/map-t09-pg-final \
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
backend/tests/test_t09_pg_scale_final.py
```

测试会为每次运行创建随机 schema，结束时删除 schema 和测试角色。机器可读证据：

- `/private/tmp/map-t09-pg-final/catalog-scale.json`
- `/private/tmp/map-t09-pg-final/saved-search-rls.json`

迁移结论：没有发现需要新增迁移的明确缺口。动态属性表达式索引仍由唯一 revision `0200` 提供，saved-search 仍由唯一 revision `0204s` 提供；本终验只验证 `0200` 的 upgrade/downgrade，不修改迁移链。

生产边界：本报告不代表生产容量、生产查询计划、生产 RLS 配置或任何生产 SLA。
