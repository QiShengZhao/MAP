# Batch 3J1–3J3 Agent Control API 接线证据

验证日期：2026-08-24（Asia/Shanghai）

本轮覆盖控制面 API 到独立 `agent_control` registry 的真实依赖接线、
租户/env 读隔离、connector/binding 注册/列表/撤销以及 DataSource 的
secret rotation/revocation；所有 HTTP 视图保持 secret-free。它们不解析
或执行 secret，也不伪造外部 connector authority。

执行环境：`/Users/feifei/MAP/.venv-test/bin/python`，Python 3.11；工作目录
`/Users/feifei/MAP/backend`。

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_agent_control_api.py tests/test_control_plane_registry.py \\
  tests/test_control_plane_binding_registry.py \\
  tests/test_control_plane_data_source_lifecycle.py
```

结果：本轮 `tests/test_agent_control_api.py`
`tests/test_control_plane_data_source_lifecycle.py` 为
**34 passed，3 warnings，33.18s**；其中 lifecycle 专项为
**20 passed，3 warnings，38.92s**。此前控制面联合回归为
**146 passed，3 warnings，384.85s**。同一环境下对
`agent/control_plane/registry.py` 与 `api.py` 的 `py_compile` 通过。

已验证：

- `get_control_registry` 使用 `get_db_for(AGENT_CONTROL)`，不依赖平台
  `get_db`；API 列表/详情路由和 DataSource 列表保持 scope 校验。
- Application/DataSource/Connector/Binding 的返回均为 secret-free view；
  connector/binding 注册、列表、撤销均委托 registry，并保留 admin、
  tenant/env、idempotency key 约束。
- Registry 新增 scoped `get_application`、`list_applications`、
  `list_data_sources`；connector/binding/DataSource revoke 支持幂等键并记录
  审计。DataSource rotation 只接受 opaque `secret_ref`，要求 `MAJOR.MINOR.PATCH`
  版本并仅作 patch bump；retired 数据源不可复活。
- DataSource register/rotation/revoke 将完整 mutation payload（含 actor）绑定到
  entity lineage 的 idempotency 指纹。提交后新 registry/session 可精确重放；同 key
  的 actor 或 payload 不同在写入前稳定冲突，HTTP 映射为 secret-free 409。
- DataSource revoke 会撤销相同 tenant/env 的活跃 binding；connector revoke 会退役
  所有关联活跃数据源并撤销这些 binding。回读 ORM 行覆盖了状态事实，而非只检查
  进程内 audit list。
- DataSource rotation 不让 FastAPI 自动序列化 Pydantic `input`：未知
  `password`/`token`、任意 extra、inline credential、空值/超长字段和畸形 JSON
  都返回同一不含输入的 422。Registry validation 同样不回显 `secret_ref`；
  idempotency conflict 则稳定为 secret-free 409。
- 版本兼容冲突在 HTTP 层稳定映射为 409；Application/DataSource 的
  idempotency key 在 mutation 前预检，精确重放不重复审计，版本升级保留
  历史 key 指纹。

状态：**PARTIAL**。真实 PostgreSQL API/RLS 会话、Secret Manager 的实际
secret material rotation、外部 connector test/authorize、持久化审计后端和生产
Console 端到端调用尚未演练。
