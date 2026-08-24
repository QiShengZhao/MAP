# 3H5 · Durable Deletion Request Ledger（PARTIAL）

状态：**PARTIAL**。本切片只增加 SQLite 可验证的、secret-free 删除请求
协调账本；它不调用 PG、Lake、Doris 或 Dataset 的物理删除接口，也不把 receipt
摘要当作实际删除/readback 证据。

`agent.intelligence.governance.deletion_ledger.DeletionRequestLedger` 由
`deletion_request_ledger` 和 `deletion_layer_ledger` 持久化。请求精确绑定
`request_id`、tenant、`sim`/`prod`、唯一支持的 `full` scope、approval reference
和这些字段的 SHA-256 fingerprint。每一个请求固定拥有 `pg`、`lake`、`doris`、
`dataset` 四个 layer row；row 只保存受限的 opaque receipt ID、状态和 64 位摘要，
不保存删除 payload、对象路径、SQL、结果内容或凭据。每个外部 layer receipt 在
写入前必须精确回绑相同的 request ID、tenant、env 和 request fingerprint。

同一 ID/同一 fingerprint 可由新的 DB session 重放；相同 ID 的任一绑定字段变化在
创建或 layer mutation 前 fail closed。任一 layer failed 或仍 pending 时总体保持
retryable；仅四个 layer 都为 `completed` 才会写总体 completed。完成 layer 的 receipt
不可覆盖，failed layer 只可由新的 completed receipt 重试。

本地验证（SQLite 隔离，不等同于跨系统删除演练）：

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_deletion_request_ledger.py
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_migrations.py tests/test_db_boundaries.py
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_retention_deletion.py -k 'DeletionScope or DeletionRedLine or DeletionPlan'
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_retention_deletion.py -k 'DeletionExecution or DeletionAudit or DeletionLakeIntegration'
```

实际运行：ledger 专项 10 passed，`test_migrations.py` 3 passed，DB boundary 20
passed；既有 deletion scope/plan 11 passed，execution/audit/lake 5 passed、2 skipped
（测试环境未配置 Lake endpoint）。均为 2 warnings。

新增专项覆盖 durable cross-session replay、fingerprint mutation-before-state-change
拒绝、receipt 的 request/tenant/env/fingerprint mismatch（包括空 DB 上不得先创建
pending request/layer row）、四层 completed 门槛、failed retry、unknown/extra/
credential-shaped 输入拒绝；另有从 stamped `0149` 空 SQLite DB
独立升级 `0150` 的测试。`20260824_0150_deletion_request_ledger.py` 将账本注册为
PLATFORM ownership。

仍缺：真实 PG/Lake/Doris/Dataset authority 对同一 immutable request 的执行与
readback、真实 PostgreSQL RLS/ACL、审批 authority 验证、跨进程/外部消息重复投递
演练、回滚/补偿和生产级审计保留。故不得据此宣称四层租户删除或真实数据擦除已
完成。
