# 二期批次 D4 收口设计

## 目标

把 D4 从“API Key/Webhook 底层函数存在”补齐为可供商户真实调用的版本化业务 API，并让 Webhook 从既有 outbox 可靠发布链路进入可重试投递链路。

## 设计

- 商户 API Key 继续只存 SHA-256，明文仅创建响应返回一次；业务请求从 `Authorization: Bearer map_live_*` 解析 key，校验 tenant、enabled 和 scope。
- 新增 `/v1/merchant/*` 业务路由，首批提供商品读取、订单读取和库存读取/写入示例；每个路由显式声明 scope，未知或不足权限返回 `403`。
- 限流键保持 `tenant + key + endpoint`，存储迁移到 Redis；Redis 不可用时拒绝业务请求，不降级为进程内计数，避免多 worker 绕过限制。
- Webhook dispatcher 扫描已发布且匹配订阅事件的 `ErpOutboxEvent`，用 `event.id` 作为幂等键调用 `deliver_webhook`；失败按 `next_retry_at` 重试，达到上限进入 `dead`。
- Webhook 投递记录不重复发送成功事件；订阅 secret 使用现有 `SecretBox`，响应永不回传密文或明文。

## 错误和安全

- 缺少 key、key 无效、disabled 或 scope 不足：`401/403`，不泄露 key 是否存在。
- 超限：`429`，返回 `Retry-After`。
- Webhook 目标失败：记录错误和下次重试时间，不影响业务 outbox。
- 所有业务查询带 key 所属 tenant，不能通过参数切换租户。

## 验收

1. `/v1/merchant/*` 至少一个读接口和一个写接口真实经过 key/scope/tenant 校验。
2. Redis 限流在不同 worker 间共享，并有超限回归。
3. outbox 事件可投递、签名可验、失败重试、达到上限进入 dead，成功事件幂等。
4. 迁移、RLS、db binding、HTTP 集成测试全绿。
