# 商城二轮完善设计：资金对账 / 低库存预警 / CSV 导出 / 购物车 / 下单邮件

日期：2026-08-04（五轮迭代第二批次，用户确认全部五项）

## 1. Stripe 侧退款 / 争议对账（资金安全）

现状：商城 webhook 只处理 `checkout.session.completed`。买家若在 Stripe 侧
发起退款或争议（dispute），平台订单状态不同步，可能"已退款仍发货"。

方案（`/v1/billing/stripe-shop-webhook` 扩展事件分支）：
- `charge.refunded`：从 `data.object.payment_intent` 反查订单
  （`orders.waffo_order_id` 存 `pi_*`）。命中且状态为 paid/shipped/delivered：
  置 `refunded`；未发货（paid）回补库存。部分退款同样置 refunded 并记
  warning（本期不支持部分退款语义）。
- `charge.dispute.created`：同样反查订单，记 error 日志并邮件通知
  `PLATFORM_ADMIN_EMAILS`（不改订单状态，人工介入）。
- 部署后用 Stripe API 更新既有 webhook endpoint 的 enabled_events，
  追加 `charge.refunded` 与 `charge.dispute.created`。

## 2. 低库存预警

- 新配置 `SHOP_LOW_STOCK_THRESHOLD`（默认 5）。
- 触发点：`create_order` 原子扣库存后，若扣前 ≥ 阈值且扣后 < 阈值，
  邮件通知 `PLATFORM_ADMIN_EMAILS`（穿越阈值才发，天然去重）。
- 管理端商品列表接口已返回 stock；前端加「低库存」红色徽标。
- 邮件发送失败仅日志，不阻塞下单。

## 3. 订单 CSV 导出

- `GET /platform/orders/export.csv`（平台管理员）：导出全部商城订单
  （SHOP- 前缀），列：订单号/状态/币种/小计/运费/总额/下单时间/支付时间/
  商品清单/收件人/电话/国家/地址。
- UTF-8 with BOM（Excel 中文兼容），`StreamingResponse`。

## 4. 购物车（多商品合并下单）

后端（`routes_shop.py`）：
- `CreateOrderIn` 增加 `items: list[{product_id, qty}]`，与原
  `product_id+qty` 互斥兼容（传 product_id 等价单行 items）。
- 分区规则：目标国家必须命中每个商品的可达分区；绑定 zone_id 的商品
  必须同属一个分区（与无绑定商品混买时以绑定分区为准），否则 422。
- 运费公式不变：首件 base + (总件数-1) × 加件费。
- 渠道约束：多行订单必须全部 stripe 渠道；含 waffo 商品且多行 → 400。
  （waffo 会话需单一商品 ID，数字商品维持单件直购）
- 扣库存逐行原子扣；任一行不足 → 全部回滚已扣部分并 409。
- `GET /shop/quote` 扩展 `items=A:2,B:1` 参数（product_id/qty 保留兼容）。
- `pay_order` 重建会话解除「仅单行」限制：按订单行重建多行 line items。

前端（`shop.js`）：
- 商品卡片加「加入购物车」；localStorage `shop_cart` 存
  `[{product_id, name, price_cents, currency, image_url, qty}]`。
- 商城工具栏加购物车入口（带数量角标）→ 购物车弹窗（改数量/删除/去结算）。
- 购物车结算：地址表单复用现有 checkout 结构 → 提交 items。

## 5. 下单确认邮件

`shop_mail.notify_placed`：订单号、商品清单、应付金额、支付指引；
`create_order` commit 后调用，失败仅日志。

## 涉及文件

- app/api/routes_shop.py、app/api/routes_billing.py、app/api/routes_platform.py
- app/platform_services/shop_mail.py、app/config.py
- app/static/js/shop.js、app/static/js/platform.js
- tests/test_shop.py

无数据库 schema 变更。
