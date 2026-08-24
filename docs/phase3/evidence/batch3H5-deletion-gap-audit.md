# 3H5-1 · 四层租户删除级联缺口审计

审计日期：2026-08-24（Asia/Shanghai）

状态：**PARTIAL**。本文件是只读代码/契约审计，不是删除演练记录；没有启动
真实删除、Kafka、Doris 或对象存储操作，也不把本地单测/fake 外推为四层
端到端删除已经完成。

范围：3H5-1 要求的 PG → Lake → Doris → Dataset 四层租户删除、审计留痕和
跨租户零泄漏。本文不改变 `docs/phase3/summary.md` 的 DoD 状态。

## 当前真实 authority 与缺口

PG/Doris 逐表 env schema、不可回填结论与迁移/验收顺序见
[`batch3H5-deletion-schema-readiness.md`](./batch3H5-deletion-schema-readiness.md)。

| 层 | 当前 authority / 可确认行为 | 缺口 | 不能替代的证据 |
|---|---|---|---|
| PG | legacy `request_tenant_deletion()` / `execute_tenant_deletion()` 仍只处理三张表；`PgTenantEnvDeletionAuthority` 与 0150 durable request ledger/strict bridge 已提供 tenant/env/request fingerprint receipt 的隔离边界。 | 真实 catalog 中三张 legacy 表缺 `env`，故新 PG authority fail-closed partial；legacy 函数未接新 authority/production worker，约 70+ tenant 表仍未分类。 | 生产 PG catalog/env 迁移或语义裁定、受限 worker/API、按 tenant/env 实际读回与完整表普查。 |
| Raw Lake | 原有原语 `lake.list_prefix()` / `delete_prefix()` 可处理 `map-raw` 的 `events/{env}/{tenant_id}/` 与 `trajectories/{env}/{tenant_id}/` 前缀。`RawLakeDeletionAuthority` 固定 scope 并回绑 `DeletionRequest.fingerprint`；`RawLakeStorageExecutor` 要求显式开关、aware clock 与 authority/version，delete/readback 为 exact receipt。 | 0150 durable ledger 与 strict 四层 bridge 已在 SQLite/injected authorities 验证；Raw completed replay 仍部分进程内。本轮未跑真实 S3/MinIO ACL/readback、跨进程 worker/API retry 或生产 coordinator。 | 受限服务身份的前缀删除读回、跨 tenant/env 不变扫描、生产重放/冲突审计。 |
| Doris | `build_doris_deletion_statements()` 为 tenant-scoped 表生成 `DELETE ... WHERE tenant_id = ...`；`governance.doris_deletion.DorisDeletionAuthority` 新增了本地、注入式的 table-name-only execute/readback seam。它不接收 caller SQL、connection 或凭据。 | 原有执行器仍明确 skipped；新 seam 也因固定目录中存在缺 `env` 的维表而在 executor 前 fail-closed 成 retryable partial。没有真实 executor、Doris ACL、执行或读回。 | 受限服务身份执行的 prepared delete、表级结果/读回、失败重试和 ACL 越权拒绝演练。 |
| Dataset | 持久 governance/inventory 与 exact object→metadata seam 已实现；adapter 默认关闭，只适配 publisher 固定 key，absence 后才按 Sample → Split → inventory → governance → version 删除。 | 0150 ledger/strict bridge 已在 SQLite/injected authorities 验证；Dataset completed replay 仍部分进程内。没有真实 S3/MinIO ACL、生产 coordinator、跨进程 worker/API retry 或跨 tenant/env 演练。 | 受限对象存储单对象 delete/readback、生产方言 FK/冻结 guard 与跨 scope 扫描。 |

## 为什么当前不能安全增加 coordinator

现有 `execute_tenant_deletion()` 不是四层 authority：它无 env/request identity，
执行 PG 和 Raw Lake 后把 Doris 标为 skipped，Dataset 完全不在其范围。
`DorisDeletionAuthority`、`RawLakeDeletionAuthority` 与 Dataset execution seam
只建立了窄 executor contract 和 receipt 行为；前者在当前 schema gap 下不执行
任何表，后两者未注入真实对象存储 executor 时同样不执行。它们均不能替代
真实 layer authority 或 production coordinator。若在其上新增一个仅靠
injected/fake layer 的 coordinator，
会产生一个看似 `completed` 的平行状态机，却没有 Doris 或 Dataset 的真实、
可读回执行结果。这不能满足“四层全成功才 completed”，且会把部分删除伪装
为完整删除。

因此本次不新增协调器、删除 API、后台 job 或生产连接。已有 PG/Raw Lake 删除
能力及 Raw Lake/Doris 的 fake-executor seam 都不被作为四层 E2E 成功的证据。

## 按依赖顺序的下一任务规格

### 1. Durable deletion request ledger + strict four-layer bridge — 隔离实现已验证，生产未实现

0150 ledger 已在 SQLite/injected authority 中持久化请求与层状态，strict bridge 只接受
completed、scope-bound receipt；同 request+payload replay、同 id mutation 拒绝和四层
状态计算已有隔离验证。生产仍需要获授权的 PG schema/API/worker 接线：请求必须至少绑定
`request_id`、tenant、env、审批/发起 reference、不可变 payload fingerprint 和
每层状态/receipt。相同 request+payload 重放返回同一 receipt；同 request id
不同 payload 在任何 layer mutation 前拒绝；跨 tenant/env 直接拒绝。任何失败
保留 retryable partial 状态，绝不写 `completed`。

不可替代证据：数据库唯一约束与重启后重放测试；失败后重试不跨 scope；审计
记录不含裸凭据。

### 2. Dataset deletion authority — execution seam 已实现，真实 authority 未实现

`DatasetDeletionExecutionAuthority` 现在严格按 tenant/env/request/ledger
fingerprint/dataset/version scope 读取持久 eligibility 和唯一 inventory，对内部
单对象 delete/readback receipt 做 exact 回绑；absence 前绝不删 Registry metadata。
它以 savepoint 显式处理无 FK 的 Sample 与 RESTRICT governance/inventory，且只在
该 tenant 已无 DatasetVersion 后删除 Dataset 父记录。该 seam 的 completed replay
仍只在进程内，不能替代 durable ledger。

下一步将其接到受限对象存储服务身份与 durable request evidence，再做 metadata、
Parquet 对象及引用三者的前后读回；不得以宽前缀或无 scope object-store API 删除。

不可替代证据：生产等价 ACL 下的单对象删除/readback、tenant B/env B 不变扫描、
持久 request 重放/冲突与 Registry FK/冻结 guard 演练。

### 3. Doris execute / ACL / readback authority — seam 已实现，真实 authority 未实现

现有 seam 只允许固定 allowlist table name 与绑定的 tenant/env/request/authority
version。删除与 readback 均要求 exact receipt：必须回显完整 scope、计数和各自
的 aware authority time；extra/missing/bool、跨 scope、naive time 和 exception
都返回 secret-free retryable partial，不能以本地时钟伪造完成时间。固定目录中 `dim_tenant` 和六张
tenant-scoped dimension 表缺 `env`，因此当前必须在任何 executor 调用前
fail-closed，绝不退化为 tenant-wide delete。

下一步先完成这些表的 env schema/语义裁定，再把 seam 接到受限服务身份的
prepared execution authority。执行后保存每表结果并做读回。Doris 不可用、部分
表失败或 readback 不一致必须使该 request 保持 retryable partial，不能依赖 PG
同步最终收敛来宣布已删。

不可替代证据：生产等价 ACL 的 allow/deny 演练、每表执行/读回、断连后 retry
以及跨 tenant predicate 扫描。

### 4. Production four-layer coordinator — 依赖真实 infra 与跨进程执行演练

只在四个已实现 layer authority 都返回同一 tenant/env/request fingerprint 的
durable receipt 后写 `completed`。执行次序、幂等、补偿/重试语义必须由 request
ledger 驱动；返回值与日志只保留 request/layer/status/count/fingerprint，不含
payload、对象内容或凭据。任何一层未完成即为 partial/retryable，不能 ack 成功。

不可替代证据：进程重启、重复 delivery、同 id mutation、跨 tenant/env、每层
故障注入和 secret-free receipt 测试。

### 5. 真实治理演练 — 依赖 production coordinator 与真实 infra

在隔离的 sim tenant 与审批窗口中执行一次完整请求，保留 PG、Raw Lake、Doris、
Dataset 四层的 request receipt、前后读回和跨租户零泄漏扫描。该演练必须使用
真实但受限的 ACL/凭据；mock、SQLite、fake object store 或只生成 SQL 都不能替代。

不可替代证据：演练 request id、审批 reference、四层 durable receipts、跨
tenant/env scan 输出、失败恢复记录和人工复核结论。

## 结论

3H5-1 已有 0150 durable ledger/strict bridge 隔离状态机及各层局部 seam，不是
四层生产删除级联。完成状态继续为 **PARTIAL**，直至真实 infra、PG env/Doris env
缺口、生产 coordinator、跨进程 retry 与真实演练具备证据。
