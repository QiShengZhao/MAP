# Batch 3H5 Dataset Deletion Eligibility Authority（PARTIAL / superseded-supplement）

> 本文记录最初的只读 eligibility 边界，现由
> [`batch3H5-deletion-gap-audit.md`](./batch3H5-deletion-gap-audit.md) 的 persistent
> governance/inventory 与 exact object execution seam 补充。它不再表示“没有
> object-key authority”或“没有 metadata/object deletion seam”；状态仍为
> **PARTIAL**，因为未进行真实 S3/MinIO ACL、durable ledger/coordinator 或跨租户读回。

历史审计结论已被 0151 后的持久 `DatasetVersionDeletionGovernance` 与
`DatasetPublishedObjectInventory` 收窄：eligibility 仍是只读输入，execution seam
才在 exact object absence 后受控删除 metadata。它们均不等于四层生产级删除。

`agent/intelligence/dataset/deletion_eligibility.py` 是只读 seam：精确绑定
request id、tenant、env、dataset 和 version IDs，读取既有 Dataset/DatasetVersion
scope，要求版本 frozen；再要求注入 compliance authority 的 exact receipt 同时证明
`legal_hold is False`、`retention_expired is True`、`frozen_references_clear is True`、
aware assessment time 和 secret-free authority/version。任一条件、scope 或 receipt
异常均为 ineligible；报告固定 `metadata_deleted=false`、`objects_deleted=false`。
它不接受 object-store client、prefix 或 object key，故不存在宽前缀/跨租户对象删除。

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_dataset_deletion_eligibility.py tests/test_dataset_registry.py \
  tests/test_dataset_parquet.py
```

结果：**33 passed，2 warnings**（包含 Dataset Registry/Parquet 回归）。

本地 fake compliance authority 只证明 receipt/fail-closed 边界，状态保持
**PARTIAL**。0151 现提供持久 governance/inventory，仍缺真实 S3/MinIO
delete+readback ACL、PG（仍无 env）/Doris（固定表 env gap）/Raw Lake 的生产删除、
coordinator、RLS、跨租户读回和恢复/审计演练。
