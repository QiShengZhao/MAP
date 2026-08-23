# Batch 3J8 migration/RLS 审计证据

验证日期：2026-08-24（Asia/Shanghai）

本轮仅审计 0149 Agent Control Plane migration、`agent_control_models` 的
PostgreSQL boolean CHECK 兼容性，以及 RLS SQL 的表范围；不宣称真实
PostgreSQL RLS、备份恢复或生产删除级联演练完成。

执行环境：`/Users/feifei/MAP/.venv-test/bin/python`，Python 3.11；工作目录
`/Users/feifei/MAP/backend`。

```text
../.venv-test/bin/python -m py_compile \
  alembic/versions/20260823_0149_agent_control_plane.py \
  app/domain/agent_control_models.py tests/test_agent_control_models.py
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_agent_control_models.py tests/test_migrations.py
```

结果：**17 passed，2 warnings，13.52s**。

控制面与数据库边界回归（移除不存在的测试路径后执行）：

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_agent_control_models.py tests/test_agent_control_plane_contracts.py \
  tests/test_control_plane_registry.py tests/test_control_plane_binding_registry.py \
  tests/test_control_plane_runtime.py tests/test_control_plane_health.py \
  tests/test_db_boundaries.py tests/test_db_security.py
```

结果：**94 passed，2 warnings，112.71s**。

已修复/验证：

- 0149 与 ORM 的 `approval_required`/`revoked` CHECK 统一使用
  `IS TRUE`/`IS FALSE`，静态检查和 PostgreSQL dialect 编译测试拒绝
  `boolean = integer` 形式；SQLite 全量迁移仍通过。
- 0149 的 RLS SQL 只枚举六张 `agent_control_*` 基表，且只执行
  `ENABLE/FORCE RLS`、删除/创建 `tenant_isolation` policy；不再调用会
  扫描并重写所有 tenant 表的全平台 `RLS_SQL`。共享 fallback 因此不会
  改写其他平台表。

状态：**PARTIAL**。尚未连接真实 PostgreSQL 验证 RLS 执行计划/策略效果，
也未完成计划要求的备份恢复和生产级删除级联演练。
