# Phase 4F：DecisionOutcome / Metric Registry 关联纵切

状态：**PARTIAL**。

本切片只补平台后端的精确结果解释契约，不宣称已经打通前台
CommerceSignal → recommendation → DecisionOutcome：现有 `DecisionOutcome`
没有可靠的 CommerceSignal ID，前台也没有 recommendation authority。当前仍无可信
producer 写入 `source_signal_id`；shopfront v1 consent authority 缺失，retention/Doris
真实部署未验。

## Authority 审计

- `agent_decisions`、`decision_outcomes`、
  `decision_outcome_event_outbox` 均归 PLATFORM；`(decision_id, window)` 和
  outbox idempotency key 是既有重放边界。
- `DecisionOutcome.decision_id` 精确指向已有 `AgentDecision.id`，并同时校验
  `tenant_id/env`；禁止用时间、用户、session 或相似 payload 推断关联。
- Metric Registry 是既有平台 authority：指标名通过现有 alias canonicalize，
  版本来自 `metric_specs.current_version`，历史解释需加载精确的不可变
  `metric_versions` 行。没有登记指标、版本不匹配或指标非 active 时 fail closed。
- CommerceSignal 仍由 ORDER `analytics_events` authority 持有；本切片的
  `source_signal_id` 默认为空。只有未来可信 producer 提供同一 tenant/env 下
  的精确 durable signal ID，才可变成 `signal_linked`。

## 契约与实现

`decision_outcomes` 新增向后兼容字段：

| 字段 | 语义 |
| --- | --- |
| `correlation_version` | `0` 表示 legacy/unlinked；`1` 表示版本化 Registry 关联 |
| `metric_name` | canonical Metric Registry identity |
| `metric_version` | 结算时快照的 Registry 当前版本；历史读取必须验证 `metric_versions` |
| `source_signal_id` | 精确 ORDER signal id；空值绝不由时间/用户补齐 |

settler 在同一个 PLATFORM 事务里读取 active Metric Registry 并持久化指标
identity；同一 `(decision_id, window)` 重放不会重新漂移到后来版本。既有
`decision.settled` outbox DTO 与 Doris `fact_outcomes` 投影透传这些字段，但不
新增事件总线、指标或库存/价格/利润计算。

## Fail-closed 规则

- decision/outcome 的 `decision_id`、`tenant_id`、`env` 任一不一致：拒绝解释。
- metric 名称不是 decision 的 canonical `expected_signal`：拒绝解释。
- metric inactive、版本不是 current，或没有精确 `metric_versions` snapshot：
  返回 `unmatched`，不伪造解释。
- `source_signal_id` 无 ORDER authority 行，或其 id/tenant/env 不一致：返回
  `unmatched` 或拒绝，不建立跨租户/跨环境关联。
- correlation replay 使用同一持久化字段与 outbox payload；不会以当前时间或
  当前用户重新计算归因。

CommerceSignal 输入中的顶层 `product_id/order_id` 会覆盖同名 meta 值；meta
中的单值 ID/placement 只接受受限长度的字符串或整数，拒绝对象、数组和超长
值，避免伪 ID 进入结果解释。

## 验收

`backend/tests/test_outcome_correlation.py` 覆盖：Registry 版本关联与重放稳定、
tenant/env 隔离、伪造 signal scope、缺 signal authority、版本不匹配、历史版本
精确 snapshot、inactive metric，以及错误 metric identity。

真实环境仍需：可信 producer 将 exact ORDER signal ID 传入决策 authority、
前台 recommendation 事实源、跨服务只读解释集成和真实 Doris upgrade。因此
本文件及 4F 总体门禁保持 PARTIAL。
