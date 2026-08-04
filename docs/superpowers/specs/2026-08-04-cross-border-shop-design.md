# 跨境商城与物流履约（子项目一：卖货闭环）设计

日期：2026-08-04
状态：已确认（方案 A：平台原生实现）

## 背景与目标

MAP 为多租户 AI Agent 平台，已通过 Waffo Pancake 售卖数字订阅。本期新增
**平台自营实体商品**售卖能力：平台方上架商品，平台用户购买，Waffo 收款，
管理端手动发货录运单，17TRACK 提供跨境物流轨迹查询。

范围（子项目一）：商品/库存、下单+收货地址、一次性收款、手动发货、
轨迹展示、运费分区模板、用户订单页（官网与客户端双端）。

不在本期（子项目二另行设计）：优惠码、多币种定价、地址簿、退款/售后、
发货提醒邮件。

约束：Waffo 不支持 CNY 定价，商城以 USD 定价、面向海外买家（跨境出口场景）。

## 架构方案

选定方案 A：平台原生实现。复用现有 FastAPI + SQLAlchemy async + 原生 JS
模块模式与 Waffo 集成，不引入独立电商系统（Medusa/Saleor 方案因运维与
支付桥接成本被否）。

## 数据模型（Alembic 迁移 0008，6 张新表）

所有表带 `tenant_id`（兼容现有体系）。"平台租户"为启动时 bootstrap 的固定
id 租户（与 `bootstrap_platform_admins` 同模式），承载自营商品与运费模板。

| 表 | 关键字段 | 归属 |
|----|---------|------|
| `products` | name/description/image_url/price_cents/currency(USD)/stock/weight_g/zone_id/active | 平台租户 |
| `shipping_zones` | name/countries[]/base_fee_cents/addl_item_fee_cents | 平台租户 |
| `orders` | user_id/order_no/line_items(JSON 快照)/subtotal/shipping_fee/total_cents/currency/status/address(JSON 快照) | 买家租户 |
| `order_items` | order_id/product_id/qty/unit_price_cents/快照名称 | 买家租户 |
| `shipments` | order_id/carrier/tracking_no/track17_num/status/shipped_at | 买家租户 |
| `tracking_events` | shipment_id/occurred_at/location/description | 买家租户 |

设计要点：

1. 订单存 JSON 快照（商品名/单价/地址），后续改价不影响历史订单。
2. 商城表不进 RLS 强制清单：买家侧按 `user_id` 过滤，管理侧按 padm
   全平台可见（与 `routes_platform` 权限模式一致）。

订单状态机：`pending_payment → paid → shipped → delivered`；
分支 `pending_payment → cancelled`（超时/放弃）、`paid → refunded`（预留）。
Shipment 状态：`shipped → in_transit → delivered | exception`。

## 下单与支付流程

```
浏览商品 → 填收货地址 → POST /v1/shop/orders（单商品 qty≥1，原子扣库存）
→ order(pending_payment) + Waffo 一次性 Checkout Session
→ 返回 checkout_url → 用户支付 → webhook(order.completed)
→ SHOP- 前缀分流 → 订单 paid
```

> MVP 只支持单商品下单（qty≥1），避免多商品跨分区的运费歧义；
> 多商品购物车归入子项目二（orders/order_items 结构已兼容）。

1. **支付分流**：下单时将 `order_no`（`SHOP-` 前缀）写入 Waffo
   `orderMerchantExternalId`；`_handle_waffo_event` 按前缀分流到订单确认，
   不影响现有订阅激活逻辑。
2. **库存防超卖**：
   `UPDATE products SET stock = stock - :qty WHERE id = :id AND stock >= :qty`，
   影响行数为 0 即拒绝。
3. **超时取消**：scheduler 每轮扫描 30 分钟未支付的 pending 订单 →
   cancelled 并回补库存。
4. **幂等**：沿用 `_SEEN_EVENTS` delivery id 去重。
5. **运费**：`GET /v1/shop/quote?product_id=&country=&qty=` 按商品所属
   `zone_id` 分区试算；下单后端复算 `base_fee + (件数-1) × addl_fee`，
   不一致拒绝下单；国家不在任何分区内 → 提示"暂不支持配送到该地区"。

## 发货与 17TRACK 轨迹

**发货**：管理端对 paid 订单填承运商+运单号 → 创建 shipment + 订单 shipped
→ 调 17TRACK register 注册（失败不阻塞，记录标记下轮重试）。

**轮询**：scheduler 每 30 分钟取未妥投 shipment，分批（≤40 单/批）调
`gettrackinfo`，增量写 `tracking_events`（occurred_at+description 去重）；
终态更新 shipment.status，妥投后订单 delivered；已妥投停轮询。

**配置**：`TRACK17_API_KEY`、`TRACK17_POLL_MINUTES=30`。
未配 key 降级：可录运单、轨迹显示"暂无轨迹"。

**用户查询**：订单详情读本地 tracking_events 渲染时间线，不实时打 17TRACK。

**错误处理**：限流/超时指数退避；register 无效运单管理端标红人工核对。

## API 清单

`app/api/routes_shop.py`（买家侧；商品列表免登录，下单/订单需 get_auth）：

- `GET /v1/shop/products` 上架商品列表
- `GET /v1/shop/quote?product_id=&country=&qty=` 运费试算
- `POST /v1/shop/orders` 下单（地址+商品 → checkout_url）
- `GET /v1/shop/orders` 我的订单
- `GET /v1/shop/orders/{id}` 订单详情+轨迹

`app/api/routes_platform.py` 扩展（require_platform_admin）：

- 商品 CRUD：`GET/POST /platform/products`、`PUT/DELETE /platform/products/{id}`
- 运费分区 CRUD：`GET/POST /platform/shipping-zones`、`PUT/DELETE /{id}`
- `GET /platform/orders`（status 过滤）
- `POST /platform/orders/{id}/ship` 发货录运单
- `GET /platform/shipments/{id}/tracking`

## 前端

- 新建 `app/static/js/shop.js`：商城页（商品卡片网格）、结算页（地址表单+
  运费试算+跳收银台）、订单页（列表+详情轨迹时间线）。
- 官网 `site/index.html` 与客户端 `desktop/index.html` 各加 `#/shop`、
  `#/orders` 视图与导航入口；HTML 只引用原始文件名（构建期指纹化）。
- `platform.js` 新增"商品""订单"两个视图（表格+编辑/发货弹窗）与导航。

## 测试

- 下单扣库存原子性（并发不超卖）；库存不足拒绝。
- 运费分区匹配与下单复算一致性。
- webhook `SHOP-` 前缀分流正确且不影响订阅；幂等重放。
- 30 分钟未支付取消回补库存（scheduler 单测）。
- 17TRACK client mock：register/批量查询/增量去重/终态停轮询/降级无 key。
- 权限：非 padm 访问管理端点 403；买家仅可见自己的订单。

## 交付物

Alembic 0008、`routes_shop.py`、`routes_platform.py` 扩展、
`app/platform_services/tracking17.py`、scheduler 任务、models 扩展、
shop.js、两端入口 HTML、platform.js 视图、测试。
