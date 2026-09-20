# 跨境商城支付履约闭环完善 — 设计文档

日期：2026-08-04
状态：已确认（方案 A：双向兜底）

## 背景

商城卖货闭环已上线（商品/运费分区/下单/Stripe 支付/发货/17TRACK 轨迹/超时取消）。
本轮补齐六处缺口：资损竞态、退款、继续支付、买家取消、国家下拉、邮件通知。

## 1. 资损竞态防护（方案 A：双向兜底）

问题：订单 30 分钟未付自动取消并回补库存，但 Stripe 收银台会话有效期约 24 小时，
买家可能在订单取消后完成支付，webhook 确认被忽略 → 钱到账无订单。

### 1.1 取消前预检（scheduler.cancel_unpaid_shop_orders）
- 对每个超时待取消订单：若 `stripe_session_id` 非空，先调
  `StripeShopClient.get_session(session_id)` 查真实状态；
- `payment_status == "paid"` → 不取消，走 `confirm_shop_order` 置 paid（发邮件）；
- Stripe 查询失败（网络/异常）→ 本轮跳过该订单，下轮重试（不盲目取消）。

### 1.2 webhook 复活（routes_shop.confirm_shop_order）
- 订单 `pending_payment` → 照旧置 paid；
- 订单 `cancelled` → 原子重新扣库存（逐 OrderItem 条件 update，全部成功才算成功）：
  - 成功：置 paid（复活），发支付成功邮件；
  - 失败（库存不足）：调 Stripe 全额退款（refund by payment_intent），
    置 `refunded`，记日志；
- 其他状态幂等返回 True。

## 2. 继续支付（买家）

`POST /v1/shop/orders/{order_id}/pay`（本人 + pending_payment）：
- stripe 通道：`get_session(order.stripe_session_id)`，状态 open 且有 url → 直接返回原 url；
- 会话失效/不存在 → 重建 checkout session（复用下单时参数：商品行+运费行+分区国家），
  更新 `order.stripe_session_id`，返回新 url；
- 响应 `{checkout_url, expires_at}`（与下单一致）。

## 3. 买家取消订单

`POST /v1/shop/orders/{order_id}/cancel`（本人 + pending_payment）：
- 置 `cancelled`，按 OrderItem 回补库存（与 scheduler 同逻辑，提取为公共函数
  `_restock_order(db, order)` 供两处复用）；
- 与 webhook 的竞态由 1.2 复活逻辑兜底（取消后仍付款 → 复活或自动退款）。

## 4. 管理端全额退款

`POST /v1/platform/orders/{order_id}/refund`（padm）：
- 仅 `paid / shipped / delivered` 状态可退；
- 仅 Stripe 通道：`waffo_order_id` 存的是 `pi_*`（payment_intent），调
  `StripeShopClient.create_refund(payment_intent)`；非 Stripe 订单返回 400；
- 退款成功：订单置 `refunded`；若原状态为 `paid`（未发货）顺带回补库存；
- Stripe 客户端新增 `create_refund` 与 `get_session` 方法。

## 5. 邮件通知（中文）

复用 `app/security/mailer.py`（未配置 SMTP 时降级日志，不阻塞主流程；发送异常仅记日志）：
- **支付成功**：触发点 `confirm_shop_order` 置 paid 成功后（覆盖 webhook / 复活 / 预检三路径）；
  内容：订单号、金额、商品清单、收货地址摘要；
- **发货通知**：触发点 `ship_order` 成功后；内容：订单号、承运商、运单号、查询入口提示。
- 收件人：订单 user 的 email（user 无邮箱则跳过）；
- 新模块 `app/platform_services/shop_mail.py`，两个函数 `notify_paid(db, order)` /
  `notify_shipped(db, order, shipment)`，内部 try/except 静默降级。

## 6. 国家下拉（结算 UX）

- 新增免登录 `GET /v1/shop/zones`：返回平台租户全部分区的
  `{name, countries, base_fee_cents, addl_item_fee_cents}`；
- 前端 `shop.js` 结算弹窗：国家输入框改为 `<select>`，选项为各分区国家并集；
  内置常用国家中文名映射（US 美国、CA 加拿大等约 30 国），未知代码直接显示代码；
- 选中后沿用现有运费试算逻辑。

## 7. 数据模型

无 schema 变更（status 枚举已有 refunded/cancelled；复用现有字段）。

## 8. 测试计划（tests/test_shop.py 扩展）

- 超时取消预检：stripe session paid → 不取消且置 paid；查询异常 → 跳过不取消；
- webhook 复活：cancelled 订单库存充足 → paid + 库存再扣；库存不足 → refunded + 触发退款；
- 继续支付：session open 复用 url；失效重建；
- 买家取消：回补库存；非本人/非待支付 403/409；
- 管理端退款：paid 退款回补库存；shipped 退款不回补；非法状态 409；非 stripe 400；
- `GET /v1/shop/zones` 免登录返回分区。

Stripe 调用全部 monkeypatch 拦截（沿用 `_patch_stripe` 模式）。

## 9. 涉及文件

- `app/platform_services/stripe_shop.py`：+ `get_session` / `create_refund`
- `app/platform_services/shop_mail.py`：新建
- `app/api/routes_shop.py`：+ zones / pay / cancel；confirm_shop_order 复活；公共回补函数
- `app/api/routes_platform.py`：+ refund 端点；ship_order 挂邮件
- `app/scheduling/scheduler.py`：取消前预检
- `app/static/js/shop.js`：国家下拉 + 继续支付/取消按钮
- `tests/test_shop.py`：新增用例
