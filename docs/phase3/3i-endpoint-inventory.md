# 3I 统计端点迁移清单

本清单对应 `backend/tests/test_3i_endpoint_migration_inventory.py`，以路由
装饰器和 Data API/ReportService 调用为准，不以存在一个 SQL helper 为完成
依据。请求默认走 Registry-backed Data API；旧 PG 实现只在
`ANALYTICS_PG_FALLBACK_ENABLED=true` 时启用。

| 路由 | Registry / adapter |
| --- | --- |
| `/v1/erp/stats/overview` | `sales_by_product` |
| `/v1/erp/stats/trend` | `sales_trend` |
| `/v1/erp/analytics/overview` | `analytics_overview_erp` |
| `/v1/erp/stats/ask` | `sales_by_product` |
| `/v1/erp/commerce/overview` | `commerce_overview` |
| `/v1/erp/crm/overview` | `crm_overview` |
| `/v1/erp/settlement/report` | `settlement_report` |
| `/v1/erp/agent/metrics` | `agent_metrics` |
| `/v1/platform/overview` | `platform_overview` |
| `/v1/usage/summary` | `usage_summary` |
| `/v1/erp/reports/daily` | `ReportService.daily` |
| `/v1/erp/reports/funnel` | `ReportService.funnel` |

最后两项是对路由 AST 扫描得到的、原清单未点名的高价值统计文档；它们
通过标准 `ReportService` 统一读取 Registry 指标，不在路由内保留直查。
`/v1/erp/reports/inventory-turnover` 也使用同一 ReportService，但不占用
本轮“12 个计划点名端点”名额。

六个 ERP 应用端点的历史 JSON 契约由 response shaper 校验。若 ADS/DWS
只返回不足以重建契约的聚合行，默认路径会 fail-loud；不会用空字段伪造
结果，迁移期只有显式 PG fallback 才会返回旧实现。
