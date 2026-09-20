# Batch 3F Signal 双层适配证据（PARTIAL）

验证日期：2026-08-24（Asia/Shanghai）
范围：3F0-2 contextual bandit 的 Signal feature source seam。

## 已交付契约

`agent/intelligence/policy/signal_adapter.py` 提供
`RedisDataAPISignalFeatureAdapter`（及同实现别名），接入既有
`SignalFeatureAdapter.features(context)` 同步协议：

- 构造时固定 `tenant_id`、`env` 和 metric allowlist；请求中的 scope 只能与
  固定 scope 一致，metric 子集必须来自 allowlist；不接受 caller SQL、表名或
  任意谓词。
- Redis key 仅为固定前缀、scope digest 和 request digest；原始 tenant、metric、
  dimension 或敏感标识不出现在 key。缓存快照只保存 schema version、scope
  digest 和有限数值 feature，写入带 TTL。
- 热层命中会校验 JSON schema、scope、完整 metric 集合及有限数值；miss、损坏、
  Redis 不可用统一转权威冷层。缓存写失败不会覆盖权威查询成功。
- 冷层通过注入的 Data API `query(metric, tenant_id=..., env=..., limit=1, …)`
  取数；只接受 exact mapping `{schema_version, metric, tenant_id, env, value}`，
  校验 scope、schema、metric 和有限数值。权威异常、响应越权或坏数据统一抛既有
  `FeatureAdapterError("feature authority unavailable")`，由现有 pipeline
  触发 scope/action 受限的 incumbent ε-greedy fallback，不伪造 feature。
- authority 的 `query`/`aquery` 签名必须显式支持 tenant/env（或 `**kwargs`）；
  非空 dimensions 还必须显式支持 dimensions（或 `**kwargs`），否则调用前
  fail-closed。dimensions 仅允许有界 JSON 标量，拒绝嵌套、控制字符、SQL、URL
  和凭据形态。
- 同步路径发现 async-only authority 时 fail-closed；已有 async authority
  使用显式 `features_async()` seam，未创建/嵌套 event loop。

## 本地验证

执行环境：`/Users/feifei/MAP/.venv-test/bin/python`，Python 3.11。

```text
.venv-test/bin/pytest -q backend/tests/test_3f_signal_adapter.py
```

结果：**17 passed**。测试只使用进程内 FakeRedis/FakeAuthority，覆盖 scope 和
allowlist、key/cache 脱敏、热层命中、损坏/不可用回冷层、有限数值和 authority
scope 校验、缓存写失败不掩盖冷层成功，以及 async-only authority 的同步
fail-closed 行为。

既有 3F policy/bandit/pipeline/dataset/eval-registry 定向回归：

```text
.venv-test/bin/pytest -q \
  backend/tests/test_policy_ope_bandit.py \
  backend/tests/test_policy_pipeline.py \
  backend/tests/test_policy_datasets.py \
  backend/tests/test_policy_eval_registry.py
```

结果：**通过**（本地 pytest 进程无失败；既有依赖 warning 保留）。

加入本次 Signal 专项后的联合回归（11 个 3F policy/reward 套件）：

```text
.venv-test/bin/pytest -o addopts='' --no-cov -q \
  backend/tests/test_3f_signal_adapter.py \
  backend/tests/test_policy_ope_bandit.py backend/tests/test_policy_pipeline.py \
  backend/tests/test_policy_datasets.py backend/tests/test_policy_eval_registry.py \
  backend/tests/test_process_reward.py backend/tests/test_reward_model_pipeline.py \
  backend/tests/test_reward_compute.py backend/tests/test_reward_consistency.py \
  backend/tests/test_reward_registry.py backend/tests/test_engine_reward_contracts.py
```

结果：**159 passed，33 warnings，153.29s**；warning 为既有依赖/标记提示。

静态检查：

```text
.venv-test/bin/python -m py_compile \
  agent/intelligence/policy/signal_adapter.py \
  backend/tests/test_3f_signal_adapter.py
```

## 真实环境缺口

本 evidence 不声称 Redis、Doris 或 Data API 生产验收：尚未连接真实 Redis
ACL/HA、真实 Data API registry-backed Doris、P95/故障切换、在线/离线 feature
对账或连续 shadow 流量。上述缺口保持 Batch 3F **PARTIAL**；fake authority
仅证明注入契约、schema/scope 验证和 fail-closed 编排。
