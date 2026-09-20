# Batch 3J4 AccessPolicy authority verification

验证日期：2026-08-24（Asia/Shanghai）。执行环境：`.venv-test` Python 3.11，
工作目录 `backend/`。

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_access_policy_registry.py tests/test_agent_control_api.py
```

结果：**33 passed，3 warnings**（`test_access_policy_registry.py` 19、
`test_agent_control_api.py` 14）。

已验证：严格 AccessPolicy contract（unknown fields、effect/scope、approval role）、
精确 tenant/env/application scope、active Capability operation_scope 覆盖、版本升级不可
重绑 application_id、idempotency key+payload 冲突在 mutation 前拒绝、历史 key 保留、
revoke 幂等且普通注册不能复活、任意深度 policy_json 凭据/URL userinfo/query/fragment
拒绝且不回显、DB 零 mutation、secret-free view/audit，以及 admin API
register/list/revoke 的真实 Registry 接线与跨租户拒绝。Agent Console 的 Policies
资源路径统一为 `/v1/agent-control/access-policies`，并通过 boundary/redaction 测试
与 TypeScript typecheck。

本轮新增持久化策略到运行时的显式适配边界：

- `agent/control_plane/access_policy_runtime.py` 只接受精确三参数
  `policy_loader(tenant_id, env, application_id)`，每次
  `RuntimeAuthorizationRequest` 调用重新加载，不缓存；loader 只能返回非空、
  无重复 policy_id 的 `tuple[AccessPolicyView, ...]`，只把严格校验的
  `AccessPolicyView` 转换为 `AccessPolicyReceipt`，不查 ORM、不创建第二
  Authority。
- `RegistryAccessPolicyLoader` 只调用 Registry 的公共
  `list_access_policies(tenant_id, env)`，严格验证其 tuple/view 输出后按
  `application_id` 精确过滤；SQLite 集成已验证 Application + AccessPolicy
  注册后经该 loader 到真实 `ConnectorRuntime.invoke` 允许。该 public read 以
  `populate_existing` 强制回读当前持久行；writer/revoker session 已提交的 revoke
  会被同一注入 runtime 的下一调用观察到并拒绝，不会由 reader ORM identity map
  复用旧 active policy。
- `resource_scope` 冻结为四个完整 selector：
  `connector_id:<pattern>`、`data_source_id:<pattern>`、
  `endpoint:<pattern>`、`operation:<pattern>`；采用 `fnmatchcase`，未知、
  空、重复或缺失 selector fail closed。相同纯 grammar 已在
  `AccessPolicyContract` 注册边界执行，所以非法 policy 在 DB mutation 前拒绝。
  所有 receipt tenant/env/application 必须精确匹配；仅 operation/resource
  匹配的 retired/inactive policy 拒绝，active matching deny precedence，至少一个
  allow 才通过。
- `approval_required` 只能由独立 `ApprovalAuthority` 返回完整
  `ApprovalReceipt`（approval_ref、role、tenant/env/application、application
  version、policy ID/version、operation、operation/resource scope 与实际
  connector/data source/endpoint 全部相等，以及 secret-free `approver_id`、aware
  `approved_at`/`verified_at`）通过；重叠 allow 不能绕过任何匹配的
  approval-required policy。异常、未知 effect/status/reason、非法 receipt 和
  loader 异常均返回稳定的 `False`，不会回显依赖异常或 secret。

专项命令（`.venv-test` Python 3.11，工作目录 `backend/`）：

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_access_policy_runtime.py
```

结果：**11 passed，2 warnings**。专项测试覆盖真实 `ConnectorRuntime`
`invoke`、`connection_test` 与 dead-letter `replay` 路径，allow、deny precedence、
跨 tenant/env/application/resource、retired 下一次调用、审批完整 policy/request
scope、Registry 公共 loader 的 strict tuple/view/application filter 与 SQLite
register/revoke、跨独立 SQLite writer/reader session 的 committed revoke readback、
retired orders 不影响 catalog 而 retired catalog 立即拒绝、loader/receipt 异常和
secret-free 稳定错误。

回归（同一环境）已完成：`test_agent_control_api.py` +
`test_agent_control_plane_contracts.py` **39 passed**；
`test_access_policy_registry.py` + `test_control_plane_registry.py` **36 passed**；
`py_compile` 和 `git diff --check` 均通过。

状态：**PARTIAL**。真实 PostgreSQL/RLS/secret manager、生产 Console 端到端和外部
approval authority 实现尚未演练；专项测试使用可注入 authority/provider 证明接线与
fail-closed 行为。
