# T13 后端交易、履约与售后一致性收口

日期：2026-09-11

本次只收口后端事实与验收记录，不触碰 Shopfront/ERP 前端，不部署，不真实扣款，不提交 Git。

## 结论

现有后端实现已满足本轮约定的最小收口范围，本轮没有发现需要继续改写的业务缺陷，因此没有修改后端源码或后端测试。支付、退款、库存与履约逻辑已经存在于 Order/Catalog owner 边界内，按以下回归与 PostgreSQL 隔离验收通过。

## 已验证的不变量

- 支付 webhook：已验签事件以 `(provider, event_id)` 持久幂等；重复投递只增加交付证据，不重复确认支付；同一事件不同 payload 记录 mismatch，不执行第二次业务效果；处理失败保留可重试状态，未知或无支付引用 fail-closed。
- 支付金额：Checkout webhook 的 provider 金额与币种必须逐分、逐币种匹配持久订单，客户端金额不参与支付事实；支付状态未确认时不消费购物车或推进订单。
- 库存：SKU 并发预占不超卖；履约释放已占库存、取消回补和重复操作均按稳定幂等键处理；库存服务失败不伪造成功。
- 部分发货：`ShipmentItem` 以订单行和数量为事实，允许多个包裹；超发拒绝，订单只在所有实物行发完后进入完整发货/签收状态。
- 部分退款/退货：退款申请与 provider 已确认退款分开；退款按累计已退金额计算增量，重复 provider 回执不重复冲账，累计退款不得超过订单实付；provider 状态未知、失败、币种/金额/PaymentIntent 不一致时保持本地金额和库存状态不变。退货状态机按真实订单和卖家范围校验，重复或非法状态变更拒绝。
- 多商家隔离：订单、退款、退货、履约和交易事实按 seller tenant/订单所有者过滤；商家 A 的支付、库存、退款回执和指标不会被商家 B 读取或计入。

## 验收命令与结果

本地 SQLite/真实服务契约回归：

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_stripe_webhook_reliability.py backend/tests/test_refund_money_safety.py backend/tests/test_shipment_items.py backend/tests/test_order_transaction_status_api.py backend/tests/test_shop_order_return_requests.py
47 passed in 171.50s

PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t16_content_order_attribution.py
2 passed in 9.69s
```

隔离本机 PostgreSQL `127.0.0.1:55439/postgres`，随机 schema/数据库并在清理阶段删除：

```text
COMMERCE_RECEIPT_TEST_URL='postgresql+asyncpg://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_sku_stock_pg.py
1 passed in 0.42s

COMMERCE_RECEIPT_TEST_URL='postgresql+asyncpg://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_transaction_facts_postgres.py
1 passed in 0.36s

COMMERCE_RECEIPT_TEST_URL='postgresql://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_commerce_delivery_receipts_pg.py
1 passed in 0.39s
```

首次尝试使用了不匹配的 DSN/沙箱网络权限，分别得到驱动解析错误和 `PermissionError`，不是业务断言失败；改用测试要求的 `postgresql+asyncpg`/`postgresql` DSN 并在受控回环权限下复验后全部通过。没有把这次环境失败计入业务通过数。

## 既有真实浏览器证据

- 支付五态、真实 404/503/重试/paid、仅 confirmed 消费购物车：`/private/tmp/map-t13-pending-checkout-real-browser-1789121694468/evidence.json`
- 结账前价格/币种/SKU/库存快照一致性：`/private/tmp/map-t13-pending-checkout-real-browser-1789121971994/evidence.json`
- 多包裹部分发货、部分签收、异常、无追踪、跨买家隔离：`/private/tmp/map-order-fulfillment-1789122258238/evidence.json`
- 内容来源到真实订单归因及 consent fail-closed：`/tmp/map-t16-content-order-1789126668205/evidence.json`

这些均为本机隔离服务或数据库证据，不代表真实支付提供商扣款、承运商生产回调、生产部署或生产 SLA 已验证。

## 修改范围

- 新增本记录文件：`docs/shop-development-t13-backend-consistency-20260911.md`
- 同步：`README.md`
- 未修改：后端服务源码、后端测试、Shopfront、ERP、迁移、配置和部署文件
