# 3H5 PG / Doris tenant-env deletion schema readiness（PARTIAL / BLOCKED-on-data-semantics）

本记录是只读 schema 审计；**未执行迁移、回填、Doris DELETE 或生产读回**。0150 ledger/bridge
不放宽任何缺 `env` 的删除谓词。

## PG 矩阵

| legacy executable target | tenant_id | env | 结论 |
|---|---:|---:|---|
| `run_events` | 是 | 否 | BLOCKED：不能从 tenant-only 推断 env。 |
| `messages` | 是 | 否 | BLOCKED：同上。 |
| `memory_items` | 是 | 否 | BLOCKED：同上。 |

`PgTenantEnvDeletionAuthority` 因此只返回 `missing_env_column` partial。不可用
created_at、当前租户配置、默认 env 或历史事件反向“回填”：它们均不能证明每一行的
原始 env。三表的写路径以及可追溯上游 `Run`/`Session` 同样没有持久 env；因此不能
借关联对象补写：关联只会把未知扩大为猜测。

PG 六步：1) nullable `env`（无 default）及不破坏旧读；2) 仅 trusted ingress 双写；
3) 逐行用不可变、可审计映射回填；4) 无映射行标记 unresolved 并继续阻断删除；5) 对
已解析集合做 tenant/env 计数、跨 scope 扫描与 rollback 演练；6) unresolved 清零后才
NOT NULL、复合索引/约束、读写强制，并纳入 allowlist。

## Doris 矩阵与裁定

`DORIS_FIXED_ALLOWLIST` 中 `dim_tenant`、`dim_agent`、`dim_agent_version`、
`dim_prompt_version`、`dim_workflow_version`、`dim_skill`、`dim_experiment` 当前触发
env schema gap；其余 fixed fact/ODS/DWD 表仅是契约 allowlist，不代表已在真实 Doris
执行。

| 类别 | 决策 |
|---|---|
| tenant+env scoped facts/ODS/DWD | 只有实际 DDL 同时具备 tenant_id/env、ACL 与 readback 后才能执行。 |
| `dim_tenant` | global：不得按 tenant/env 删除；需独立 global retention/ownership 裁定。 |
| `dim_agent` | 当前共享源无 env；BLOCKED，不可推断。 |
| `dim_agent_version` | 当前共享源无 env；BLOCKED，不可推断。 |
| `dim_workflow_version` | 当前共享源无 env；BLOCKED，不可推断。 |
| `dim_skill` | 当前共享源无 env；BLOCKED，不可推断。 |
| `dim_prompt_version` | 无持久可信上游；生产非零即阻断，不能 default/backfill。 |
| `dim_experiment` | 唯一条件可重建者：仅当每个 Doris id 可与 PG `experiments(id, tenant_id, env)` 一一匹配时重建；不匹配/缺失即 unresolved 阻断。 |

没有可靠语义时不可加默认 env、由上游当前值回填或将 global dimension 误删为 tenant
数据。Doris authority 必须在 executor 前 fail-closed。可迁移的 env-scoped 表采用
v2 影子表（含 env 与复合 key）→ trusted dual-write → 可比对的 backfill/reconcile →
shadow read/删除 readback → 原子 switch；保留旧表与 dual-read rollback 窗口，只有
计数、hash/主键差集和跨 tenant/env 扫描全绿后才退役旧表。

## 不可替代的真实验收

- PG/Doris migration 的生产等价 DDL、回填来源、row counts、rollback 与跨 tenant/env
  readback；
- Doris v2 shadow/dual-write/reconcile/switch/rollback 每一步的真实演练，及
  `dim_experiment` 与 PG experiments 的一一映射差集为零；
- Doris 最小权限 ACL allow/deny、prepared delete 与每表 post-delete count=0；
- schema 裁定后由 production coordinator 驱动的跨进程 retry，而非 SQLite/fake receipt；
- RLS/对象存储 ACL 与四层同 request 的跨租户零泄漏扫描。

结论：状态保持 **PARTIAL / BLOCKED-on-data-semantics**，直到表级语义与真实验收齐备。
