# 商城后端高风险只读代码审查（2026-09-11）

## 范围与结论

本轮只读审查覆盖 T04、T10、T12、T14、T15 已改区域。未运行测试、未使用 Git、未修改业务代码；未把未部署或外部 provider 未授权当作代码 finding。

结论：未发现可证明的 P0；发现 3 条 P1、5 条 P2。T04 的 production provider injection 门禁本身未发现可由当前源码直接证明的生产绕过，但 Stripe checkout URL 的信任边界仍不完整。

## Findings

### [P1] T10 排期幂等为应用层先查后插，并发请求仍可创建重复发布/恢复任务

位置：

- `/Users/feifei/MAP/MAPstore/services/shop_erp/storefront_publishing.py:395-434`
- `/Users/feifei/MAP/MAPstore/services/shop_erp/storefront_publishing.py:654-679`
- `/Users/feifei/MAP/MAPstore/backend/domain/c5_storefront_models.py:73-93`

`schedule_release()` 先调用 `_find_idempotent_schedule()`，找不到后创建 release、主 schedule 和可选 restore schedule。`ErpStorefrontPublicationSchedule.__table_args__` 只有索引，没有覆盖租户、页面、发布目标、预期版本和时间的唯一约束。两个并发事务可以同时完成查询并各自插入；后续执行器的行锁只能保证各自任务单次执行，不能撤销已经产生的重复 release/排期。该问题直接破坏“同一调度重试不重复创建”的核心 money/content 发布一致性语义。

建议修复方向：引入稳定的客户端/服务端 operation key，并以数据库唯一约束作为最终幂等门；恢复子任务也应绑定同一 operation key 或受唯一约束保护。需要补充真实 PostgreSQL 双并发插入、主任务与 restore 子任务同时重试、跨 worker 重试的验收。

### [P1] T12 `quote_id` 可省略，过期/变更 quote 的 409 保护不是强制门禁

位置：

- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:1520-1537`
- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:1752-1759`

`CreateOrderIn.quote_id` 定义为可选；创建订单时只有在 `req.quote_id` 非空时才比较服务端重新计算的 quote id。调用方省略该字段即可绕过 stale quote 的 409 分支，继续使用当前重算结果创建订单。这样“报价页面展示的运费/税费”和“实际收单订单”的绑定成为可选行为，而不是订单入口的强制不变量。对费率、目的地、商品数量或税务规则在报价后变化的场景，客户端可以不接受显式 stale 结果而直接继续结账。

建议修复方向：对正式 storefront checkout 强制要求 quote_id；若必须保留旧客户端兼容，应把兼容入口隔离为明确版本/权限，并记录迁移期限，不能让普通订单路径静默降级。需要补充缺失 quote_id、空字符串、旧 quote、目的地变化、费率变化和税则变化的 API 组合用例，并确认所有订单创建入口一致执行门禁。

### [P1] T12 `not_quoted` 税费状态不会阻止订单继续收款，可能形成未确认税费订单

位置：

- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:1345-1355`
- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:1287-1308`
- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:1746-1759`

当没有税则时，`_quote_tax_public()` 明确返回 `status="not_quoted"`，并将税/关税相关金额置为 `None`；quote 响应也对税费显示该状态。但订单创建路径只计算 `quote_tax`、生成 `quote_tax_view` 和 quote id，没有针对 `quote_tax_view["status"]` 的拒绝或人工确认门禁，随后继续进入订单/收单流程。由此同一服务可以明确告诉客户端“税费未报价”，同时仍允许订单按未确认税费金额继续收款。若业务政策要求税费必须确认，这会造成金额、合规和目的地履约风险。

建议修复方向：明确区分合法 DDU/到付税费与“无法报价”；对无法报价的状态返回结构化 409/422，或要求显式的到付政策和买家确认，并在 quote、checkout、订单快照三处保持同一状态语义。需要补充无税则、仅 duty、DDP、DDU、税则切换和 quote/checkout 状态一致性用例。

### [P2] T14 Order 内部退款/退货 RPC 接受请求体伪造的 operator，且 tenant scope 仅做格式校验

位置：

- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:284-305`
- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:2144-2157`
- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:2172-2205`
- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:2263-2269`
- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:63-68`

退款和退货决定模型把 `actor_id` 作为请求体字段接收，决定时直接写入 `reviewed_by`；端点只声明 `Depends(verify_internal)`。`tenant_id` 由 query 参数提供，`_require_scoped_tenant()` 只校验字符格式，不能把 tenant 与调用者身份绑定。ERP 外层页面确实传入 `auth.user_id` 和 `auth.tenant_id`，但 Order 内部 RPC 本身没有防止其他持有同一内部凭据的调用方伪造 operator 或横向选择 tenant 的约束。结果是审计主体可被伪造，且内部边界失守时可能对其他商家执行售后状态变更。

建议修复方向：内部 RPC 使用服务身份 + 经过签名/可信 header 的 operator context，或由 ERP 授权服务端签发不可改写的 actor/tenant claim；不要把 operator identity 作为普通业务 body 字段信任。补充跨租户、伪造 actor、空 actor、不同内部 service identity 的拒绝用例。

### [P2] T14 退款/退货决定理由不是服务端必填，Order 侧状态记录不保存决定理由

位置：

- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:284-305`
- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:2135-2141`
- `/Users/feifei/MAP/MAPstore/services/shop_order/erp_internal_api.py:2199-2205`
- `/Users/feifei/MAP/MAPstore/services/shop_erp/api.py:5853-5867`
- `/Users/feifei/MAP/MAPstore/services/shop_erp/api.py:5880-5893`
- `/Users/feifei/MAP/MAPstore/services/shop_erp/api.py:5944-5956`
- `/Users/feifei/MAP/MAPstore/services/shop_erp/api.py:5969-5980`

ERP 审计层把 body 中的 `reason`/`note` 作为可选 `decision_reason` 写入 metadata，但退款的 Order RPC 输入没有 reason 字段，退货只有可选 note；空字符串会被接受并落库。因而退款/退货可以完成审批而没有强制的决定理由，且 Order 侧的售后状态本身无法独立重建决定依据。对审计查询、争议处理和跨服务重放，这是完整性缺口。

建议修复方向：定义长度、敏感内容和非空规则一致的 `decision_reason` 合约，由 Order 侧持久化不可变摘要或可靠引用；审计 metadata 与业务状态必须同一操作键关联。补充批准/拒绝空理由、理由只在 ERP 未到达 Order、重试和审计提交失败后的完整性用例。

### [P2] T15 去重只在单进程内存中，且 `_seen` 无界增长；多 worker/重启会重复放大，长期会造成内存压力

位置：

- `/Users/feifei/MAP/backend/app/observability/shop_t15_signals.py:124-134`
- `/Users/feifei/MAP/backend/app/observability/shop_t15_signals.py:151-173`
- `/Users/feifei/MAP/backend/app/observability/shop_t15_signals.py:176-180`

默认 emitter 使用进程内 `set` 保存所有历史 digest，没有 TTL、容量上限或持久化/共享存储。服务重启或多 worker 部署后，同一稳定 key 会再次产生日志、计数和审计；持续产生唯一 request/error key 时 `_seen` 会无限增长。该实现不能提供跨实例 exactly-once 去重，并带来长生命周期 worker 的内存风险。

建议修复方向：将去重交给带 TTL 和唯一约束的共享存储/审计 outbox，或至少使用有界 TTL cache，并明确“日志最多一次”与“业务告警至少一次”的语义。补充多进程、重启、TTL 到期、百万唯一 key 和存储不可用时的 fail-closed/降级策略用例。

### [P2] T15 ERP 审计适配器未接入默认业务 emitter，四类异常出口不会自动落 ERP 审计

位置：

- `/Users/feifei/MAP/backend/app/observability/shop_t15_signals.py:50-58`
- `/Users/feifei/MAP/backend/app/observability/shop_t15_signals.py:176-180`
- `/Users/feifei/MAP/MAPstore/services/shop_catalog/api.py:169`
- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:1233-1279`
- `/Users/feifei/MAP/MAPstore/services/shop_order/api.py:2292-2295`
- `/Users/feifei/MAP/MAPstore/services/shop_erp/storefront_internal_api.py:308-315`

`make_erp_audit_writer()` 只定义了适配器；生产默认实例在 176 行以无 `audit_writer` 的 `T15ExceptionEmitter()` 创建，顶层 `emit_t15_exception()` 也始终调用该默认实例。四类业务出口调用的是 `emit_search_error`、quote、publish 或 payment 的顶层函数，因此当前路径只写日志和进程内计数，不会自动写入 ERP `record_audit`。这会使需要按租户、操作人或实体回溯的异常缺少审计事实，即使日志采集失败也无法从 ERP 审计恢复。

建议修复方向：在请求/租户上下文明确的业务边界创建带 `make_erp_audit_writer` 的 emitter，或将事件写入共享 outbox 后由 ERP 审计消费者落库；不要用全局默认 emitter 猜测租户或复用数据库连接。补充四个出口各自的审计落库、租户隔离、审计写失败和重复事件用例。

## T04 专项结论

生产 injection 门禁位于 `/Users/feifei/MAP/MAPstore/services/shop_erp/connectors/__init__.py:634-719`：注入供货数据要求显式 test/dev 条件，production 分支返回失败；本轮没有从该代码直接证明出生产可绕过路径。Stripe refund 还要求 id/status，且实际退款金额、币种、支付引用的进一步核验在 `/Users/feifei/MAP/MAPstore/services/shop_order/refund_service.py:138-163` 完成，因此未将“缺少金额校验”列为 finding。

仍有一个 P2 信任边界缺口：

### [P2] Stripe checkout 只验证返回 URL 为 HTTPS，不验证 Stripe 托管域名

位置：

- `/Users/feifei/MAP/MAPstore/backend/platform_services/payment/stripe.py:74-85`

适配器要求 `id` 非空且 URL 以 `https://` 开头，但没有校验 URL host 是否为 Stripe 托管 checkout 域名。若 provider client、配置注入或上游响应被错误替换，任意 HTTPS 地址都能进入订单响应并交给买家跳转，形成支付钓鱼/错误收款入口。HTTPS 本身不能证明 URL 属于 Stripe。

建议修复方向：按 Stripe 官方 checkout URL 形状做 host/path allowlist，并把不合规响应当作 provider failure；补充任意 HTTPS、非 HTTPS、userinfo、跨域、空 URL 的响应契约用例。

## 未列为 finding 的事项

- 未部署生产、未接入真实外部 provider、未真实扣款/退款：按要求不作为代码 finding。
- T04 connector 的测试 fixture/injection 在显式 test/dev 下存在：源码已显式标记 injected/stub，未发现 production 分支直接返回 fixture 的证据。
- T15 的审计适配器未接入默认业务 emitter 已单列为 P2；不把日志采集、持久化指标或告警平台未部署当作代码 finding。

## 残余测试边界

本轮按要求没有执行测试。仍应由后续验收覆盖：

- T10 PostgreSQL 双并发相同排期、恢复子任务重试、跨 worker 竞争，以及取消与到期执行交叉。
- T12 缺失/过期/变更 quote、无税则和不同 incoterm 的报价到收单金额一致性。
- T14 内部 service identity 与 operator/tenant claim 绑定、空/伪造决定理由、跨租户 RPC、审计提交失败后的重试。
- T15 多进程/重启/TTL/有界内存、默认 emitter 的审计接线和四个业务出口的端到端信号可观测性。
- T04 Stripe checkout URL host allowlist，以及注入 provider 在所有 production 配置组合下的 fail-closed 契约。
