# 商城第四轮完善设计（管理端运营效率）

日期：2026-08-04
背景：三轮已上线支付履约闭环、退款/争议对账、低库存、CSV 导出、购物车、
下单邮件、售后审批、看板、优惠券、确认收货、地址簿。买家侧功能已齐，
本轮补齐管理端运营效率缺口。

## 1. 订单搜索

- `GET /v1/platform/orders` 新增 `q` 参数：
  - 匹配 `Order.order_no LIKE %q%`（大写归一）
  - 或买家邮箱匹配（先查 `User.email LIKE %q%` 的 user_id 集合，再 `Order.user_id IN (...)`）
  - 两者 OR 组合，与既有 `status` 过滤并存
- 前端订单工具栏加搜索框（回车/按钮触发 refresh）

## 2. 订单详情弹窗

- 后端不新增端点：`/platform/orders` 列表响应补字段
  `subtotal_cents / shipping_fee_cents / discount_cents / coupon_code / paid_at`
- 前端点击订单行弹详情：订单号/状态/时间线（下单/支付）、
  商品行表格、金额拆解（小计/运费/折扣/总额）、完整收货地址、
  物流信息（承运商/单号/状态）

## 3. 优惠券使用明细

- 新增 `GET /v1/platform/coupons/{coupon_id}/usages`：
  按 `Order.coupon_code == coupon.code` 且状态非 cancelled 反查订单，
  返回 `order_no / status / total_cents / discount_cents / buyer_email / created_at`
- 前端优惠券视图每行加「明细」按钮，弹窗列出使用订单

## 4. 商品图片上传

api 容器无持久卷，图片存 DB：
- 模型 `ShopImage(id, mime, data LargeBinary, size, created_at)`，表 `shop_images`
- 0013 迁移建表
- `POST /v1/platform/products/upload-image`（multipart `file`）：
  限 2MB、仅 png/jpeg/webp/gif，写入 DB，返回 `{id, url}`
- `GET /v1/shop/images/{image_id}` 公开（免登录）返回图片字节，
  `Cache-Control: public, max-age=86400`
- 前端商品表单「图片 URL」旁加「上传」按钮，成功后回填 image_url

## 5. 销售趋势图

- `overview.shop` 新增 `trend`：近 7 日数组
  `[{date, orders, gmv_cents}]`（GMV 计 paid/shipped/delivered，按 paid_at 或
  created_at 归属当日；用 created_at 简化，订单状态计入有效集合）
- 前端看板新增纯 CSS 柱状图卡片（7 根柱，高度按最大值归一，
  hover 显示日期/单量/GMV），无第三方依赖

## 测试计划

- `test_orders_search_q`：订单号搜、邮箱搜、无结果
- `test_coupon_usages`：用券订单出现在明细、取消订单不出现、404
- `test_upload_image_and_fetch`：上传 200 返 url、公开 GET 返回正确 mime、
  超大/错误类型拒绝、非管理员 403
- `test_overview_trend`：返回 7 天数组且当日数据正确

## 部署

- 服务器需手动 `alembic upgrade head`（容器启动不自动迁移）
- build api → up -d --force-recreate api scheduler
