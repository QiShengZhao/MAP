# 3H5 · Layer Result → Deletion Request Ledger Bridge（PARTIAL）

状态：**PARTIAL**。`DeletionLedgerBridge` 不是四层 coordinator、没有 executor、
后台线程或重试循环；它只把已经由单层 authority 声明为 completed 的严格 receipt
转换成现有 durable `DeletionRequestLedger` 的一条 layer receipt。

支持的 source type 仅为 exact dataclass `PgDeletionAuthorityResult`、
`RawLakeDeletionReceipt` 与 `DorisDeletionReceipt`。每一种都必须回绑相同的 request
ID、tenant、env；PG 的 request fingerprint 直接对应 ledger，而 Raw Lake/Doris 的
`ledger_request_fingerprint` 必须精确对应 ledger。Raw Lake/Doris 原有 `fingerprint` 保留
为 layer delivery/idempotency fingerprint，只检查其 SHA-256 结构，绝不把它伪装成 ledger
fingerprint。completed receipt 还要求无 gap/failure/error、完整固定 table 或 prefix、count
合法并 `readback == 0`、authority identity/version 安全、completion time aware。partial、
schema gap、missing receipt、mapping/伪造类型、extra/untrusted structure 或跨 scope/correlation
result 都在
`ledger.record()` 之前拒绝，因而不会创建 pending request/layer row。

写入的 `summary_sha256` 只 hash canonical 的 table/prefix identity、deleted/readback
count、authority ID/version；Doris 的 completed 必须覆盖完整
`DORIS_FIXED_ALLOWLIST`（不是历史 `DORIS_EXECUTABLE_ALLOWLIST` 子集）。PG receipt 的
idempotency key 由 bridge 使用 authority 的 canonical request-fingerprint/table/tenant/env
payload 重算并严格相等。它不保存 source payload、SQL、object 内容、approval ref、
executor error 或 credential。bridge 用 hash 派生稳定 opaque receipt ID，因此相同
completed result 可重放；已 completed layer 的不同 canonical count/summary 仍由 ledger
以 immutable conflict 拒绝。

当前生产等价 catalog 结果不能当作完成证据：PG 的三个 legacy target 都没有 `env`，
`PgTenantEnvDeletionAuthority` 返回 schema-gap partial；Doris 当前也有 env schema gap，
`DorisDeletionAuthority` 同样 partial。专项成功路径使用真实 authority：PG 以替换的安全
catalog、Raw Lake 以 fake executor、Doris 仅在测试时解除 schema-gap gate 后的 fake executor；
Dataset 则使用真实 `DatasetDeletionExecutionAuthority`、fake object-storage executor 与
SQLite 中持久的 governance/inventory row。四层正测只证明这些 authority→bridge 契约，
不表示真实 S3、Doris 或 PostgreSQL 删除已经发生。

Dataset layer 只接受 exact `DatasetDeletionExecutionReceipt` 和 exact
`DatasetObjectDeletionReceipt`：outer 必须 completed/non-retryable、metadata deleted、无
error、aware completed time，并把 `ledger_request_fingerprint` 精确回绑 ledger。bridge 重算
Dataset execution request 的 delivery fingerprint（其本身不等于 ledger fingerprint）；object
必须 `absent=True`、bucket `map-datasets`、固定
`datasets/{tenant}/{env}/{dataset}/v{version}.parquet` key、scope/authority/version/correlation
一致、deleted count 非负、delete/readback time aware 且 readback 不早于 delete。只有全部
通过才记录 `layer=dataset`。`status` 必须为 exact string、`retryable is False`、
`metadata_deleted is True`、`dataset_deleted` 为 exact bool，object `version` 为正 exact int；
因此 `0`/`True` 这类 Python bool-like 伪造值不能穿透。

本地 TDD（SQLite durable ledger + real authority/fake executor seam）：

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_deletion_ledger_bridge.py
```

结果：先红为 bridge module 缺失；Dataset bridge 后 bridge 10 项、Doris 16 项、Raw Lake 23 项
分组累计为 **49 passed，2 warnings**。覆盖三层真实 authority completed bridge、same-result
replay、changed-summary immutable conflict、partial/missing/forged/额外 dataclass attribute/
cross-correlation、缺少任一 fixed Doris table、伪造 64 字符 PG idempotency key 的零 mutation，
以及当前 PG/Doris schema-gap result 的拒绝。四层独立 authority receipt 最终使 ledger
completed；Dataset partial/forged/cross-scope/missing-object、retryable=0 与 object version=True
均 zero ledger mutation。
既有 `test_dataset_deletion_execution.py` 13 项分组回归也均通过（2 warnings）。

仍缺：真实 PG/Lake/Doris/Dataset ACL executor 与 readback、source authority 与 ledger
间统一 request fingerprint 契约（Raw/Doris 已增加 correlation 字段，PG 是直接绑定）、
跨进程 delivery/durable dedupe、四层完成协调、rollback/compensation 和真实隔离环境演练。
bridge 不负责调度任何 layer，也没有构成 coordinator。因此状态保持 **PARTIAL**，不代表
任一或全部数据层已经删除。
