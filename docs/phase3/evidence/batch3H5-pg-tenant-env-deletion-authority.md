# 3H5 · PG Tenant/Env Deletion Authority Seam（PARTIAL）

状态：**PARTIAL**。这不是 PG 物理删除演练，也没有修改既有
`execute_tenant_deletion()` 的 tenant-only destructive 路径。

审计 `agent.intelligence.governance.deletion.PG_TARGETS` 的三个现有
`EXECUTABLE` 表：`run_events`、`messages`、`memory_items` 都有 `tenant_id`，但
`backend/app/domain/models.py` 均**没有** `env` 列。因此没有一张表能证明
`tenant_id + env` 的精确删除范围；本切片绝不降级为 tenant-wide delete。

`agent.intelligence.governance.pg_deletion_authority.PgTenantEnvDeletionAuthority`
是一个无 SQL、ORM model 或 connection 输入的注入式 seam。它只向独立 PG
authority 发出绑定 request ID、request fingerprint、table、tenant、env 和稳定
idempotency key 的命令，并且只接受回绑上述 scope、authority ID、aware verification
time、删除 count、`readback_count == 0` 的 `verdict="completed"` receipt。异常、
mapping/其他输出、scope mismatch、非空 readback、secret-shaped identity 或未知 catalog
均 fail-closed 为 `partial/retryable`，不回显 executor 内容。

当前真实 catalog 固化三个 `missing_env_column` gap；只要任一 gap 存在，就在调用
executor 前返回 `partial`，不执行任意子集。待 schema/迁移为每个获准删除表定义可靠
的 `env` ownership 后，仍需独立验证该列的历史数据语义及物理 executor ACL。

本地 TDD（SQLite/纯注入 seam，不是实际 delete）：

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_pg_tenant_env_deletion_authority.py
```

结果：先红为缺少 authority module；实现后 **4 passed，2 warnings**。覆盖真实 catalog
gap 不调用 executor、替换安全 catalog 时的 scoped command/zero-readback receipt、重复
调用稳定 idempotency key、scope-mismatched receipt，以及 executor exception/unknown
catalog 不泄露 secret。

仍缺：每张目标表的 env schema 与迁移/回填证明、真正由受限 PG authority 执行的
parameterized delete+readback、request ledger 写入层级 receipt、PostgreSQL RLS/ACL、真实
重试/跨进程 dedupe、PG/Lake/Doris/Dataset 四层协调及生产演练。因此状态保持
**PARTIAL**，不得据此宣称任何 tenant 数据已经被删除。
