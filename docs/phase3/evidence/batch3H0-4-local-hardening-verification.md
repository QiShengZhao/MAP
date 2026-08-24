# 3H0–3H4 本地硬化工具验证

日期：2026-08-24
状态：**LOCAL PASS / DEPLOYMENT EVIDENCE PENDING**

本批次新增 `agent/intelligence/governance/local_hardening.py`，提供四个只在
`hardening-*` 专用租户和 `sim` 环境运行的依赖注入式演练工具：

- `LocalLoadDrill`：记录逐次执行、计算 P95，并要求清理后 readback=0；
- `LocalBackupRestoreDrill`：将 backup id、manifest SHA-256、对象数与恢复回读精确绑定；
- `LocalAclDrill`：固定验证同 scope 只读，以及跨租户、跨 env、任意 SQL、内联凭据、无审批写入五类拒绝；
- `LocalChaosDrill`：固定覆盖消费者宕机、Doris 不可用、训练中断、结算器落后，并在成功或失败时都调用 stop。

所有 authority receipt 都要求精确字段，异常被压缩为 secret-free 失败结果，不能把
额外字段、scope 漂移、truthy 非布尔值或未验证 readback 当成通过。工具不创建
Kafka、Doris、对象存储或数据库客户端，也不会访问 `prod`。

验证命令：

```bash
cd backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_local_hardening.py
```

结果：`7 passed`。

该结果只签署本地工具和失败边界。真实规模、Kafka/S3 ACL、PG/Doris/Lake/Registry
备份恢复、RTO/RPO 以及四场真实故障注入仍属于部署验收，不能由 injected authority
或单元测试替代。
