# Phase 4F：前后台信号闭环（后端纵切）

状态：**PARTIAL**。本切片完成 ORDER-owned durable CommerceSignal v1 写入、只读解释和契约测试；真实 shopfront 尚未 opt-in 上报 v1，DecisionOutcome recommendation/outcome 归因仍由既有 PLATFORM 结算/relay 管道负责，未在本批伪造闭环。当前没有可信 producer 写入 `source_signal_id`；shopfront v1 consent authority 仍 BLOCKED，AnalyticsEvent retention 与 Doris 真实部署也未验证。

## 现状审计与 authority 决策

- `POST /v1/shop/track` 位于 `MAPstore/services/shop_order/api.py`，真实写入
  ORDER 库的 `analytics_events`，搜索词另写同一 ORDER authority 的
  `shop_search_queries`，漏斗兼容写 `shop_funnel_events`。
- `analytics_events` 已由 `backend/alembic/versions/20260813_0080_analytics_events.py`
  建立，并由 `backend/analytics/ingest/pg_sync.py` 复制到既有
  `ods_analytics_events`；本批扩列，不新建 signal table、指标或事件总线。
- 订单事实的既有 durable relay 是 `order_domain_events`；决策结果的既有
  authority/relay 是 PLATFORM `DecisionOutcome` /
  `decision_outcome_event_outbox`（`agent/intelligence/outcome/settler.py`）。
  CommerceSignal 不越权写库存、价格、利润或履约字段，ERP 只读返回 signal
  payload；Metric Registry 继续只定义指标，不重算 signal。
- 现有 retention sweeper 仅纳管 `run_events`，没有 AnalyticsEvent 的删除/归档
  authority。因此本批不宣称 retention/deletion 完成；真实保留期、删除请求、
  ODS 冷存储挂载需后续治理批次批准后接入。

## v1 契约与边界

`analytics_events` 新增 `env`、`actor_scope`、`locale`、`context`、`occurred_at`、
`consent`、`source_version`、`schema_version`、`event_version`、
`idempotency_key`、`signal_fingerprint`。服务端固定 `source=shopfront`、
`actor_scope=anonymous`、接收时间 `occurred_at` 和 v1 版本，客户端不能伪造
会员 scope、历史时间或版本；`context` 是客户端不可信输入，仅允许有限键值。

允许事件：`search`、`search_click`、`compare`、`add_to_cart`、
`return_reason`（及既有页面/漏斗事件）。payload 只允许 bounded identifier、
搜索词、结果数和 return reason code；email/phone/address/token 等敏感字段和
未登记键 fail closed。`return_reason` 只接受枚举 code，不接受自由文本。

同一 `(tenant_id, idempotency_key)` 的 keyed v1 重放：同 fingerprint 返回 204，
不同 payload 返回 409；数据库唯一约束和提交后冲突处理覆盖并发竞态。没有 key
的 legacy 请求继续兼容，但明确是 unkeyed、非 exactly-once（`source_version=legacy:v1`）。

Consent 语义：`granted` 才可写含买家意图的 v1 payload；`denied` 直接 204 且
不落库；显式 `unknown` 携带 payload 被拒绝，空 payload 才可记录。省略 consent
的旧客户端映射为 `not_required` compatibility envelope，不能被当作 v1 consent
证据；真实前台切换 v1 前必须增加明确 consent 和 idempotency key。

## Tests First / 验收证据

先新增 `backend/tests/test_commerce_signals.py`，再实现契约、ORDER 模型扩列、
Alembic 0179、只读内部 RPC 与 ODS schema。覆盖：

- allowlist、schema/event version、sensitive payload rejection、return code；
- granted 持久化 tenant/env/locale/context/occurred_at/consent；
- denied no-write、tenant/env/source 只读边界；
- keyed replay、不同 payload conflict，以及 IntegrityError 并发竞态；
- migration upgrade → downgrade → upgrade SQLite round-trip。

已运行：

```text
cd backend && ../.venv-test/bin/pytest -q tests/test_commerce_signals.py
13 passed
cd backend && ../.venv-test/bin/pytest -q tests/test_commerce_signals.py tests/test_shop_funnel.py tests/test_analytics_events.py tests/test_search_queries.py
全部通过（13 个新测试 + 既有漏斗/埋点/搜索回归）
cd backend && env PYTHONPATH=/Users/feifei/MAP ../.venv-test/bin/alembic heads
# 0179 (head) —— 4F 局部迁移证据记录（当时最新）
SQLite alembic upgrade 0179; downgrade 0178; upgrade 0179
通过（可升级/降级/再升级）
```

上述是 4F 局部纵切验收时的历史输出；当前完整迁移图另有 0180 outcome correlation，
由 `backend/scripts/check_alembic_revisions.py` 复核为单一 head `0180`、共 169 个 revision。

真实环境仍需人工/运营验收：shopfront v1 opt-in 发布、a11y/视觉、真实 Data API
仓库同步、Web Vitals、弱网/PDA，以及经批准的 AnalyticsEvent retention/deletion
authority。故 4F 门禁建议：后端纵切可验收，批次总体保持 PARTIAL。
