# T14 后台运营后端闭环补充收口

日期：2026-09-11

## 本次最小修复

### 内部售后 RPC 主体绑定补丁（2026-09-12）

- 退款/退货决策写 RPC 在现有 `X-Internal-Token` 之外要求 `shop-erp` 的短期签名上下文；签名绑定请求路径、方法、租户、操作者、签发时间和随机 nonce。
- Order 在业务查询和状态变更前验证 token、调用服务身份、签名、五分钟时效和一次性 nonce；不记录 claim 或 secret，重放与过期请求 fail-closed。
- ERP order client 从已认证 ERP `AuthContext` 传入真实 `auth.tenant_id/auth.user_id` 生成上下文；Order 以签名 claim 作为审计主体，body `actor_id` 和 query `tenant_id` 仅允许与 claim 一致，伪造会返回 403。
- operation key、`decision_reason`、真实 provider 退款语义保持不变；未新增 secret、字段或 migration，未触碰前端、T15 观测和 T12 quote。

### 决定理由完整性补丁

- 退款批准/拒绝和退货批准/拒绝的 Order 内部 RPC 统一要求非空
  `decision_reason`，去除首尾空白后仍须有内容，长度上限为 1000 字符。
- `RefundRequest` 与 `ReturnRequest` 持久化 Order-owned `decision_reason` 和
  `decision_operation_key`；新终态决定只写一次，历史缺失理由不推测、不伪造。
- ERP 使用稳定 `erp:{kind}:{request_id}:{action}` 操作键传给 Order，并在
  `ErpAuditEvent.metadata_json.operation_key` 与审计 after 快照中保存同一键和理由。
- 同键同状态同理由重试返回幂等结果；同键不同理由、不同键重复终态或跨租户请求均
  fail-closed，避免形成矛盾理由。
- ERP 审计提交失败返回 503；Order 已提交的决定可用同一键重试，ERP 仅补缺失审计。
  审计内容只含申请/决定理由、状态、操作者、订单和申请 ID，不记录支付载荷。

对应新增迁移为 `0206`，从当前 `0205` 单头线性继承，仅向 Order 售后申请表增加
决定字段，不改动 T10 `0205` 迁移。

- 商家 ERP 退款批准/拒绝在 Order owner RPC 成功返回后写入现有 `ErpAuditEvent`，审计包含订单、申请原因、决定原因、状态、操作者和时间；失败的 Order 动作不会写成功审计。
- 商家 ERP 退货批准/拒绝审计补齐申请原因、管理端决定备注和 Order 返回的审计摘要。
- Order 的退款批准 RPC 与 `RefundRequest` DTO 均返回 `reviewed_by`、`reviewed_at`、`updated_at` 和统一 `audit` 摘要；不把退款回执或订单状态冒充退款申请。
- `RefundApprovalIn`、`RefundDecisionIn`、`ReturnDecisionIn` 的操作者改为必填，空操作者在 Order RPC 层 fail-closed。
- 平台全局评价/售后审计继续使用平台权限，但额外记录真实卖家租户上下文；仍只审计 `ProductReview`、`RefundRequest`、`ReturnRequest`，未创建不存在的争议或商家服务评价实体。

## 验收边界

- 商家数据按 Order 的 `seller_tenant_id` / `RefundRequest.tenant_id` / `ReturnRequest.tenant_id` 读取；平台管理员可跨商家读取治理队列，普通商家不能访问平台治理入口。
- 待发货来自 Order 的可发货状态，库存异常来自 Catalog 的低库存事实，售后待办来自退款/退货申请状态，评价审核来自 `ProductReview.status`；来源故障仍返回错误而不是零。
- 重复或非法状态动作沿用现有状态机 409 与稳定回执；支付批准仍要求真实 provider 确认，未执行真实扣款。

## 文件

- `MAPstore/services/shop_order/erp_internal_api.py`
- `MAPstore/services/shop_erp/api.py`
- `backend/app/api/routes_platform_commerce.py`
- `backend/tests/test_shop_order_return_requests.py`
- `backend/tests/test_t14_governance_contract.py`
- `README.md`

## 未覆盖的产品建模边界

- 系统没有持久化争议/chargeback 业务实体，本次不虚构争议队列；已存在的支付 webhook/退款回执仍是 Order 事实。
- 系统没有 `SellerServiceReview` 模型，商品评价仍是 `ProductReview`，不混入商家服务评分。
- 生产部署、生产权限、真实支付/退款提供方、承运商生产回调和正式 PostgreSQL 发布未在本次授权范围内验证。

## 本次聚焦验收结果

- SQLite/in-process Order + ERP client 聚焦组合：`43 passed`，覆盖理由模型、ERP
  请求传递、退货/退款状态持久化、跨租户隔离、同键同理由重试、同键不同理由冲突、
  不同键终态冲突和审计操作键租户隔离。
- 内部认证聚焦回归覆盖正常签名调用、伪造 actor/tenant、重放、过期签名、错误服务身份、
  跨租户拒绝；SQLite/API 与本机 PostgreSQL 聚焦命令作为本地证据执行，未部署。
- 退款资金安全专项已修正测试侧 Checkout fixture，使其返回真实 T04 形状（`id` 映射
  为 `provider_ref`、合法 `https://checkout.stripe.com/c/pay/cs_test_...` URL、
  `status=open`、`payment_status=unpaid`、`mode=payment`），未放宽 Stripe 校验。
  审计故障专项通过真实 ERP HTTP 路径验证：首次审计写入失败返回结构化 `503`，Order
  决定状态只提交一次且不重复 provider refund；同理由重试补写一条审计，第三次重试
  仍只有一条审计。
- 最后一轮完整退款安全执行为 `29 passed, 1 failed`，唯一失败是测试断言仍期待旧的
  单字段错误体；实际 API 已
  返回结构化 `503`（`error.code=service_unavailable` 并带 `request_id`）。该断言已按
  当前统一错误契约修正，专项用例随即单独复验为 `1 passed`；按本轮限定未再次执行
  整套长回归。
- 真实本机 PostgreSQL 随机 schema：`1 passed`；`0206` 重复执行安全，两张 Order
  售后表成功加列并写入理由和操作键，退出时 schema 已清理。
- Alembic revision scan：`6 passed`；当前实际单一 head 为 `0206`，`0206` 只从
  既有 T10 `0205` 继承，未修改 `0205`。
- 源码/测试 `py_compile`：通过。
- 全链 SQLite migration 仍被既有 `0203` 的 SQLite 不兼容
  `ALTER COLUMN ... DROP DEFAULT` 阻断；本次没有触碰该 migration。该阻断不属于本次
  退款资金安全专项范围。
- 所有验收均未部署、未真实扣款/退款、未使用 mock 冒充业务成功；已记录的依赖弃用
  警告不影响上述业务断言。

## 2026-09-12 内部售后 RPC actor/tenant 可信绑定复核

本轮将 claim authority 明确落实到 Order 写入：四个退款/退货决策入口先验证签名
上下文，再把签名 claim 的 tenant/operator 用于 Order scope 与 `reviewed_by`；query
`tenant_id` 与 body `actor_id` 不可覆盖 claim，任何不一致均 fail-closed。ERP 的
`ShopAfterSalesDecisionIn` 现在拒绝额外身份字段，ERP 只能从已认证 `AuthContext` 把
tenant/operator 交给 `ErpOrderClient` 签发短期 `shop-erp` 上下文。HMAC secret 仍来自
`settings.INTERNAL_TOKEN`，没有新增或硬编码 secret，也没有记录 claim/secret。

专项测试补齐 return 与 refund 两条真实 Order ASGI RPC 路径：伪造 actor/tenant、过期、
错误 service、nonce 重放、正常调用和跨租户均有断言，并确认 refund 持久化操作者来自
签名 claim；ERP body 身份字段被拒绝。认证/decision contract 与两条 provider 前置用例
为 `17 passed`，完整 `test_refund_money_safety.py` 为 `30 passed`，既有
`test_shop_order_return_requests.py` 与 `test_t14_governance_contract.py` 合计 `7 passed`，
隔离 PostgreSQL 决定字段迁移与重复升级为 `1 passed`。未部署、未真实扣款/退款、未用
mock 冒充业务成功。
