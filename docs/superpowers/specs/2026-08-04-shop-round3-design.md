# 商城三轮完善设计（2026-08-04）

延续一轮（支付履约闭环）、二轮（对账/低库存/CSV/购物车/邮件），本轮补齐售后、运营数据、营销与体验。

## 1. 数据模型（alembic 20260804_0006_shop_round3）

- `shop_coupons`：id / code(unique 大写) / kind(percent|fixed) / value(percent 为 1-100，fixed 为分) / min_subtotal_cents / max_uses(0=不限) / used_count / expires_at(nullable) / active / created_at
- `buyer_addresses`：id / user_id(idx) / tenant_id / name / phone / country / state / city / line1 / line2 / zip / is_default / created_at / updated_at
- `refund_requests`：id / tenant_id / user_id(idx) / order_id(FK idx) / reason / status(pending|approved|rejected, idx) / reviewed_by / reviewed_at / refund_id / created_at / updated_at
- `orders` 增列：discount_cents(default 0)、coupon_code(default '')

## 2. 买家售后（退款申请）

- `POST /v1/shop/orders/{id}/refund-request`：仅 `paid`（未发货）可申请；已有 pending 申请则 409；创建 RefundRequest + 邮件通知管理员
- `GET /v1/platform/refund-requests?status=`：列表（含订单号/买家邮箱/金额）
- `POST /v1/platform/refund-requests/{id}/approve`：复用抽取的共享退款函数 `_execute_order_refund(db, order)`（管理端直接退款同用）→ Stripe create_refund → order=refunded（paid 回补库存）→ request=approved + 邮件通知买家
- `POST /v1/platform/refund-requests/{id}/reject`
- 买家订单列表/详情附 `refund_request` 状态

## 3. 商城看板

`GET /v1/platform/overview` 增加 `shop` 对象：
- gmv_cents（paid+shipped+delivered 订单 total 合计）
- orders_today、pending_ship（status=paid 待发货）、open_refunds（pending 售后）、low_stock（stock≤阈值商品数）

管理端总览页展示这 5 个指标。

## 4. 优惠券

- 管理端 CRUD：`GET/POST /v1/platform/coupons`、`PUT/DELETE /v1/platform/coupons/{id}`（code 唯一大写校验）
- 买家校验：`POST /v1/shop/coupons/validate` {code, subtotal_cents} → {ok, discount_cents, message}；校验 active/未过期/未用尽/满额
- 下单：CreateOrderIn 增 `coupon_code`；下单时重新校验计算 discount（percent 对 subtotal 向下取整；fixed 不超过 subtotal）；total = subtotal+fee-discount；total < 50 分时 400（Stripe 最低收款额）
- orders 快照 discount_cents/coupon_code；Stripe 不允许负数行，折扣按比例分摊到各行单价（多件展开为独立行）；waffo 渠道不支持优惠券（400）
- pay_order 重建会话时同样按分摊后单价重建
- confirm_shop_order 支付确认后 coupon.used_count += 1（幂等：仅 pending→paid 路径）

## 5. 确认收货

`POST /v1/shop/orders/{id}/confirm-receipt`：仅 shipped；order.status=delivered，shipment.status=delivered + delivered_at=now。

## 6. 地址簿

- `GET/POST/PUT/DELETE /v1/shop/addresses`（买家本人；字段同 AddressIn + is_default）
- 结算弹窗与购物车结算支持选择已存地址或新填

## 前端

- shop.js：订单列表/详情（申请退款、确认收货）、购物车结算优惠券输入、地址簿选择与管理
- platform.js：售后审批 tab、优惠券管理 tab、总览商城指标

## 测试

- 优惠券：validate 各分支、下单折扣与 total、支付确认 used_count 递增、waffo 拒绝优惠券
- 售后：申请 → approve（fake Stripe refund）→ 订单 refunded + 库存回补；reject
- 确认收货：shipped → delivered
- 地址簿 CRUD
- overview 含 shop 字段
