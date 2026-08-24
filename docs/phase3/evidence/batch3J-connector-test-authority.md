# 3J Connector Test Authority 接线证据

验证日期：2026-08-24（Asia/Shanghai）

状态：**PARTIAL**。API 的 `POST /v1/agent-control/connectors/{connector_id}/test`
现在通过可注入的 ConnectorTest authority seam 接收严格的
`tenant_id + env + application_id + application_version + connector_id`
范围，缺失真实 authority 时保持明确 `501`。成功结果只返回稳定的
secret-free test view（状态、尝试次数、延迟、错误码）；transport payload、
`secret_ref`、异常原文均不会进入响应。调用参数包含 operation scope、可选
幂等键和 actor，便于真实 authority 持有只读探活与审计语义。

```text
.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_connector_test_authority.py \
  backend/tests/test_agent_control_api.py \
  backend/tests/test_control_plane_runtime.py
```

结果：**38 passed，3 warnings**。另已执行 control-plane runtime/API
`py_compile`。

未完成的真实出口：没有演练外部 Connector、真实 Secret Manager、真实
PostgreSQL/RLS 或生产审计 authority；当前 authority 仍需部署方注入，不能
将本地 fake/隔离测试视为真实连接成功。
