# T15 ERP 审计异常 writer 接线复核（2026-09-12）

## 结论

T15 的跨 worker 去重已收口：四类真实业务异常出口现在优先写入 ERP-owned
`erp_t15_signal_outbox`。该表同时保存 durable receipt 与待派发状态；真实 ERP-owned
店铺发布异常仍会写入既有 `erp_audit_events`，并与 signal receipt 处于同一请求提交。
本次新增迁移 `0208`（`0207 -> 0208`），未新增支付、外部告警平台或部署改动。

ERP 产品边界保持不变：ERP 只支持桌面 Web；Shopfront 才支持移动浏览器。此次改动只
涉及 ERP 后端内部发布异常审计和后端 emitter，不增加手机 ERP 页面、导航或验收项。

## CodeGraph 定位与调用链

本轮会话未暴露可调用的 CodeGraph MCP；按仓库规则使用精确 `rg` 结构定位，没有做
全仓宽泛扫描。定位确认 Catalog 搜索、Order 物流/税费报价、ERP 店铺发布、Order
支付未知状态四类真实出口，以及既有 `erp_audit_events` / `erp_outbox_events` 模型。

关键结果：

- `backend/app/observability/shop_t15_signals.py` 定义 `T15ExceptionEmitter`、
  `default_t15_emitter`、`emit_t15_exception` 和 `make_erp_audit_writer`。
- `emit_storefront_publish_failure` 与 `emit_storefront_publish_conflict` 是
  `MAPstore/services/shop_erp/storefront_internal_api.py:storefront_publish` 的
  业务调用点。
- CodeGraph 的 caller 结果显示 `make_erp_audit_writer` 之前只有测试调用，
  `default_t15_emitter` 没有生产调用者；业务包装函数直接落到没有 writer 的模块级
  emitter，这正是本 P2 的断点。
- 既有 `MAPstore/services/shop_erp/audit.py:record_audit` 只向传入的 ERP session
  添加 `ErpAuditEvent`，由调用方事务提交；没有绕过 ERP owner 直接访问别的逻辑库。

## 跨 worker receipt/outbox 实现

新增 `backend/app/observability/t15_signal_outbox.py` 的
`T15SignalOutbox`，由 ERP owner 持有的 `erp_t15_signal_outbox` 表保存安全 payload、
`request_id`、`correlation_id`、创建/更新时间、重试次数、锁定时间、派发时间、错误和
`dispatch_state`。唯一约束是 `(tenant_id, signal_kind, event_key)`；事件键不再只依赖
进程内 FIFO+TTL，真正的跨 worker claim 使用 SQLite/PostgreSQL 的
`ON CONFLICT DO NOTHING`。

`emit_persisted_t15_exception()` 在请求内先执行唯一插入并提交；只有插入获胜者才记
`shop_t15_exception_total`、写已有 ERP audit writer 并留下 `pending` 行。冲突请求
返回 durable duplicate，不重复持久化、指标或审计派发。没有可信 tenant 的请求不使用
共享的伪造 tenant，直接进入降级日志路径。

新增 `0208`（父版本 `0207`）创建该表、索引、RLS 和 ownership marker；正常 downgrade
只删除本迁移实际创建的对象，缺失 marker 或发现预存目标表时 fail-closed。T17 gate
的静态图契约已同步为唯一 head `0208`、父 `0207`、`199` revisions。

## 实现

### 请求作用域 emitter

`shop_t15_signals.py` 新增 `t15_emitter_scope()`。`emit_t15_exception()` 现在优先
读取当前 async task 的请求作用域 emitter，没有作用域时仍使用
`default_t15_emitter`，因此既兼容原有调用者，也不会把某次请求的数据库或操作者泄漏
到下一个请求。

请求 emitter 通过 `with_audit_writer()` 从默认 emitter 派生，共享默认的计数器和
有界 TTL 去重缓存。这样同一稳定去重键跨请求重试仍只产生一次日志、指标和审计写入。
作用域使用 token 恢复，异常和正常返回都会清理绑定。

### ERP 真实持久化

`storefront_publish()` 为当前内部调用创建可信的 `AuthContext`（租户来自该内部请求
的租户参数，操作者来自已存在的 `actor_id`），把既有 `record_audit` 适配到当前 ERP
session，然后在整个发布调用期间绑定请求 emitter。发布冲突和预发布校验失败发生在
release 指针变更前，审计行写入后提交当前事务；未预期异常先回滚失败业务事务，再提交
审计行，避免把半成品 release 与异常审计一起提交。

### 可观测降级

writer 的同步适配或后续审计 commit 失败时，不伪造已持久化：

- 原有 T15 结构化日志和 `shop_t15_exception_total` 仍保留；
- 产生 `shop_t15_audit_write_failure_total`，标签仍限制为 `operation` 和 `error_code`；
- 记录不含异常文本、token、支付载荷或原始 dedupe key；
- 保留原始业务异常，不把审计基础设施故障改写成业务成功。

数据库唯一约束是跨 worker 的持久 receipt 去重边界：相同租户、信号类型和事件键只
保留一行，只由获胜插入者记指标、写 ERP audit 并留下 `pending` dispatch 状态。没有可信
tenant 上下文的事件不进入共享键，直接降级。进程内
FIFO+TTL 仍只作为无数据库上下文的降级降噪，不能宣称 exactly-once。
无数据库上下文或提交失败时，结构化日志明确带
`persistence=non_persistent_degraded` 与 `durable_dedupe=false`，不伪报已经落库。
外部告警平台、跨系统投递和生产观测后端仍是部署依赖，没有在本地用 mock 冒充完成。

## 定向测试

执行命令：

```bash
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_exception_observability.py backend/tests/test_t15_exception_business_paths.py
```

结果与证据：

- 原有 writer/业务路径 + revision scan：`27 passed`，日志
  `/private/tmp/map-t15-signal-outbox-final-20260912/regression.log`；
- SQLite migration round-trip、预存表 fail-closed、跨会话并发与无 DB 降级：`3 passed`，
  日志 `/private/tmp/map-t15-signal-outbox-final-20260912/sqlite.log`；
- 真实 loopback PostgreSQL 随机 schema migration round-trip 与 32 会话并发：`1 passed`，
  日志 `/private/tmp/map-t15-signal-outbox-final-20260912/postgresql.log`。

新增/加强覆盖：

- 默认包装函数在 `t15_emitter_scope` 中确实把事件交给 ERP audit writer；
- writer 失败保留事件日志/业务指标，并产生专用降级指标，敏感异常文本不进入日志；
- 真实 `storefront_publish` 首次成功不写 T15 异常；真实 stale revision `409` 与非法
  发布校验各产生一条真实 ERP 审计记录；
- 审计记录租户为 `store-a`、操作者为 `operator-a`、actor kind 为 `user`，metadata
  保留安全事件 schema；
- 原有搜索、运费/税费报价、支付未知状态和 emitter 契约回归保持通过。

## 未验证边界

本轮没有部署生产、没有真实扣款/退款、没有调用第三方支付、没有引入 mock 业务成功，
也没有修改状态总表或 evidence manifest。完整 T17 gate 本次在历史 `0031` 的重复
`tenant_isolation` policy 处 fail-closed，manifest 为
`/private/tmp/map-t17-migration-release-0208-final-20260912/release-manifest.json`；
这不是 `0208` 的测试失败。外部 dispatcher/告警平台仍需生产接入；本地实现已经把待
派发状态和重试字段持久化，但不把“已写入 outbox”冒充为外部系统已送达。
## 2026-09-12 T15 0209 + dispatcher 最终收口

本轮沿用 `0209`，未新增 migration。T15 receipt/outbox 写入始终使用 ERP 专用 tenant session；Catalog/Order 调用方的脏事务不会被提交或 rollback。租户 claim 必须与事件 tenant 一致且符合 `String(36)` 边界；event digest 使用完整 stable key，展示 key 截断不参与唯一性。持久化结果为 `persisted`、`write_failed` 或 `commit_unknown` 三态，commit 异常先在 owner session 中查询 receipt，无法确认则保持非 durable。

dispatcher 默认单条领取，batch 上限 16，且强制 `adapter_timeout_seconds * batch_size < lease_seconds`，所以顺序小批量也不会跨过同一批 lease。adapter 必须携带 `event_digest` 幂等键并在严格 timeout 内完成；已有事务、未知 dialect 均 fail-closed 且不替调用方 rollback。异常 `processing` 且无 lease 时间戳的行会恢复为 pending/dead；重试退避加入基于 digest 和 attempt 的确定性 bounded jitter。长驻 worker 缺少 adapter 时记录 unhealthy 并非零退出，`--once` 仍可用于安全观察 pending 状态。

本轮 SQLite 定向 `19 passed / 2 skipped`、随机 PostgreSQL 分库/双 worker/lease/timeout/脏事务/长 key 定向 `22 passed / 0 skipped`；证据写入 `/private/tmp/map-t15-final-postfix-20260912/evidence.json`，日志分别为 `sqlite.log` 与 `postgres.log`。本地隔离证据不代表生产部署、外部告警接入或真实支付。
## 2026-09-12 最终审计 P1 修复：错误安全与 ERP URL 边界

dispatcher 不再调用或持久化 `str(error)`。失败的 `last_error` 与 JSON 日志只包含
allowlist 内的 `error_code`、经过字符限制的异常类型、固定无敏感摘要和随机
`diagnostic_id`；未知错误码统一为 `adapter_error`，超时统一为 `adapter_timeout`。
因此 token、URL、凭据、响应体和 provider 原文不会进入持久化错误字段或日志，同时
保留 diagnostic ID 用于跨日志定位。

T15 worker 的数据库 URL 只接受显式 `--database-url` 或 `ERP_DATABASE_URL`。
通用 `DATABASE_URL` 不再作为 fallback；两者都缺失时 `_main` 立即以非零状态
fail-closed，不创建 engine、不进入轮询。新增定向负向测试覆盖 token/URL/response
泄漏、错误码 allowlist、CLI 覆盖 ERP 环境变量、ERP 优先级、通用 URL 忽略和缺失
URL 非零退出。未修改状态/evidence、迁移、T17 gate，未部署、未支付。
