# T15 后端异常可定位性纵切（2026-09-11）

## 范围

本纵切处理结构化日志、审计适配、指标适配及四个真实业务异常出口。已接入
Catalog 搜索、运费/税费报价、ERP 店铺发布和买家继续支付；未触碰 Shopfront、
ERP preview、migration 或 T02 runner；未部署、未使用 Git、未调用真实支付，也没有用
mock 冒充业务成功。

## 已实现的内部契约

`backend/app/observability/shop_t15_signals.py` 提供版本化事件
`shop.t15.exception.v1`，允许的异常种类和安全错误码为：

| 异常 | operation | error_code |
| --- | --- | --- |
| 搜索错误 | `search` | `search_error` |
| 运费报价失败 | `shipping_quote` | `shipping_quote_failed` |
| 税费报价失败 | `tax_quote` | `tax_quote_failed` |
| 店铺发布失败 | `storefront_publish` | `storefront_publish_failed` |
| 店铺发布冲突 | `storefront_publish` | `storefront_publish_conflict` |
| 付款状态未知 | `payment_status` | `payment_status_unknown` |

每个事件包含 `request_id`、`correlation_id`、操作类型和安全错误码；搜索异常另外带
安全的 `market`；有值且通过
安全字符校验时才包含 `tenant_id`、`merchant_id`。日志和审计共享同一个安全事件
字典，指标只使用低基数的 `operation` 与 `error_code` 标签。

## 去重与数据最小化

调用方可以传稳定 `dedupe_key`。未传时使用 `request_id + kind`，同一重试不会再次
写日志、审计或增加计数。去重实现是线程安全的进程内有界 TTL 缓存，默认上限为
10,000 条、TTL 为 300 秒，可通过 `T15_DEDUPE_MAX_ENTRIES`、
`T15_DEDUPE_TTL_SECONDS` 或 `T15ExceptionEmitter` 构造参数配置。稳定键在 TTL 内只
发一次，过期后允许再次发出；容量达到上限按最早进入顺序确定性淘汰，显式清理会删除
已过期条目，时钟可注入测试。缓存有硬上限，不会因重试无限增长。该机制仅是单进程
降噪，不承诺跨 worker exactly-once；生产共享 outbox/Redis 去重仍属于外部后续接线。
适配层只记录去重摘要，不记录原始 key；不接受异常文本、
请求参数、完整支付载荷、凭据、token、邮箱或其他 PII 字段。`AuditWriter` 是对现有
ERP `record_audit` 的注入式适配接口，接线方必须把事件写入既有审计表，不能自行扩展
表结构。

## 聚焦证据

执行命令：

```bash
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_exception_observability.py
```

实际结果：本轮 TTL/容量/并发/百万级轻量模拟/清理用例完成后应为 `14 passed`；警告仅为现有 Pydantic 配置和 Starlette
 multipart 依赖的弃用提示，无业务失败。测试覆盖六类支持信号、JSON 结构化输出、
 现有 ERP `record_audit` 桥接、审计与计数一次性、请求重试去重、缺失/非法标识
 fail-closed、敏感字段排除、未知信号拒绝、低基数指标标签、TTL 复发、确定性容量淘汰、
 并发同 key 一次发射、百万级唯一键的有界内存、过期清理和环境配置。

## 当前边界与后续接线

已接入的真实出口与边界如下：

| 入口 | 已发信号 | 关键验证 |
| --- | --- | --- |
| Order `/v1/shop/quote` | 运费失败、税费失败 | 成功报价不发信号；不可配送返回 `422`；税费计算异常返回 `502`；请求上下文带租户/商家 |
| ERP-owned `/internal/erp/storefront/pages/{page_id}/publish` | 发布失败、发布 `409` 冲突 | 成功发布不发信号；非法 context 为 failure；版本冲突为 conflict；同租户/商家与请求上下文进入事件 |
| Shopfront `/v1/shop/orders/{order_id}/pay` | 付款状态未知 | provider 状态查询失败返回 `502`；复用相同 `X-Request-Id` 重试只写一条信号 |
| Catalog `GET /v1/shop/products` | 搜索错误 | 数据库/未预期服务异常返回安全 `503`；带 request/correlation、租户和市场；同请求重试去重 |

Catalog 搜索只在 owner 业务链路的数据库或未预期服务异常时发出 `search_error`；
`HTTPException` 用户输入 4xx、正常空结果、店铺/分类未找到均直接返回，不产生信号。
搜索查询原文和异常详情不记录。以上四类调用均传递当前 trace context 作为 request/correlation，
并使用真实租户/商家标识；发布和付款还使用稳定业务去重键。

适配层当前的默认计数器和去重集合是进程内的，没有外部监控平台、跨进程共享存储、
日志采集器或告警规则。生产可观测性仍依赖部署方提供 durable counter/dedupe、日志
采集、审计落库接线和告警路由；本地测试不会把这些依赖伪装成已存在。

业务路径证据：

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_exception_business_paths.py
4 passed, 249 warnings
```

Catalog 搜索真实 API 聚焦证据：

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_catalog_search_errors.py backend/tests/test_t15_exception_observability.py
11 passed
```

上述测试使用实际 `/v1/shop/products` Catalog 路由，覆盖服务/数据库异常、相同请求
重试去重、正常空结果和 `q` 长度边界 422；未用 mock 冒充搜索成功。外部生产日志采集、
指标持久化、告警平台和跨进程去重仍未接入。

适配器契约证据：

```text
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_t15_exception_observability.py
8 passed, 2 warnings
```
