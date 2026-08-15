# D4 OpenAPI and Webhook Closeout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 完成 D4 的商户业务 API、Redis 分布式限流和 outbox Webhook 投递闭环。

**Architecture:** 复用现有 `MerchantApiKey`、`ErpOutboxEvent`、`SecretBox` 和 service client。商户 API 使用独立依赖解析 key/scope/tenant；Webhook dispatcher 只消费已发布 outbox，不改业务写事务。

**Tech Stack:** FastAPI, SQLAlchemy async, Redis, httpx, pytest, Alembic.

---

## 文件地图

- Create: `services/shop_erp/merchant_api.py` - 商户 key 认证依赖和版本化业务路由。
- Modify: `services/shop_erp/openapi.py` - scope 解析、key 验证和 Redis 限流入口。
- Modify: `backend/app/platform_services/ratelimit.py` - Redis 滑动窗口/令牌桶实现。
- Modify: `services/shop_erp/webhooks.py` - outbox 事件映射和 dispatcher。
- Modify: `services/shop_erp/main.py` - 注册 merchant API 和 dispatcher 生命周期任务。
- Modify: `backend/tests/test_openapi_webhooks.py` - D4 单元和 HTTP 集成验收。
- Modify: `backend/tests/test_db_boundaries.py` - 新增 D4 表边界检查。
- Modify: `docs/phase2/batchD-plan.md` - 回填 D4 状态和证据。

### Task 1: 商户 API 鉴权和业务路由

- [ ] 写失败测试：无 key 返回 `401`，错误 scope 返回 `403`，跨 tenant 的商品/订单不可读。
- [ ] 实现 `get_merchant_context()`：解析 Bearer key，加载 key 所属 tenant 和 scopes，成功请求更新 `last_used_at`。
- [ ] 新增 `/v1/merchant/products`、`/v1/merchant/orders` 和库存写入接口，分别声明 `product.read`、`order.read`、`inventory.write` scope。
- [ ] 将租户过滤写入 SQL 条件；禁止使用请求参数覆盖 key tenant。
- [ ] 运行 `pytest tests/test_openapi_webhooks.py -q`，预期 HTTP 鉴权和 scope 测试全绿。

### Task 2: Redis 分布式限流

- [ ] 写失败测试：同一 tenant/key/path 跨两个 limiter 实例共享计数，达到上限返回 `429`，并有 `Retry-After`。
- [ ] 用 Redis `INCR` + `EXPIRE` 或 Lua 原子脚本实现固定窗口；Redis 不可用时返回明确的 `503`。
- [ ] 在 merchant API 依赖中调用限流，key 组合为 tenant、merchant key id、请求路径。
- [ ] 运行限流单测和现有 ratelimit 测试，确认原有单实例调用方行为不回退。

### Task 3: Webhook outbox dispatcher

- [ ] 写失败测试：已发布匹配事件投递一次，成功事件重复扫描不重复投递；失败事件按时间重试并在 `MAX_ATTEMPTS` 后进入 `dead`。
- [ ] 实现事件类型匹配：订阅 `events` 为空表示订阅全部，非空只投递匹配类型；每个 tenant 只访问自己的订阅。
- [ ] dispatcher 查询 `ErpOutboxEvent.status == "published"`，以事件 id 作为 `WebhookDelivery.event_id`，调用已有 `deliver_webhook`。
- [ ] 在 shop-erp lifespan 启动受配置开关控制的 dispatcher loop，单次异常只记录日志并继续下一轮。
- [ ] 运行 webhook 单测、mock HTTP 投递和 dispatcher 集成测试。

### Task 4: D4 迁移、边界和文档

- [ ] 验证 `0101` 的 merchant key/subscription/delivery 表均在 `db_bindings`、带 tenant_id 且 RLS 覆盖。
- [ ] 运行 `pytest tests/test_openapi_webhooks.py tests/test_db_boundaries.py tests/test_migrations.py -q`。
- [ ] 更新 `docs/phase2/batchD-plan.md`：D4-1 至 D4-5 只在对应自动化证据通过后标记完成。
- [ ] 运行完整后端测试和部署前 smoke，记录 D4 验收结果。
