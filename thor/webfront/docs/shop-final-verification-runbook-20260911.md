# Shop 最终本地发布准备验证 Runbook

日期：2026-09-11

## 1. 目的、范围与证据规则

本 Runbook 只描述本地/隔离环境的最终发布准备验证顺序。它不构成生产部署、生产备份、真实支付、真实退款、真实物流/税务 provider 或生产 SLA 的证明。

本文只根据仓库内 `README.md`、T02-T17 执行报告及其明确引用的机器证据整理。报告中已经出现的 `passed` 数字只作为历史工件索引，不是下一次运行的预期结果。每次重跑都必须以本次命令退出码、完整输出和本次新证据为准。

判定约定：

| 标记 | 含义 | 放行要求 |
| --- | --- | --- |
| `C` | 源码、类型、组件或接口契约 | 命令退出 0，且没有失败断言 |
| `S` | 本地隔离服务、SQLite/PostgreSQL、真实 Chrome Playwright | 命令退出 0；证据完整；没有未解释的 blocked、runtime error 或 console error |
| `P` | 已部署环境真实入口、生产数据/账号/provider 验证 | 本 Runbook 不执行；当前不能由 `C/S` 推导为 `P` |

任一门禁失败、证据缺失、命令无法在当前仓库定位、服务未 ready、权限/租户串读、旧数据被错误显示、真实 provider 响应不完整，均停止后续发布准备。历史 `not_run`、`blocked` 或旧失败记录不得改写为通过。

## 2. 环境前置检查

工作目录固定为 `/Users/feifei/MAP`。按报告中实际使用的命令选择对应 Python：常规后端回归使用 `/tmp/map-shop-delivery-20260910-venv/bin/python`；T17 迁移报告使用仓库内 `./.venv-test/bin/python`。两者不能未经确认互换。

### 2.1 解释器与 Node

```bash
cd /Users/feifei/MAP
test -x /tmp/map-shop-delivery-20260910-venv/bin/python
test -x ./.venv-test/bin/python
node --version
/tmp/map-shop-delivery-20260910-venv/bin/python --version
```

规划要求 Node `22.6+`。若任一解释器不存在，或版本不满足报告要求，停止；替代 venv 命令在现有报告中未定义，记为“待解析”，不得自行换环境。

### 2.2 本地 PostgreSQL 边界

所有本地 PG 专项必须显式使用 loopback `127.0.0.1:55439/postgres`，不得从通用 `DATABASE_URL` 回退，不得使用生产地址或真实 secret。报告使用的无 secret 连接形状为：

```text
postgresql+asyncpg://map_test@127.0.0.1:55439/postgres
postgresql+psycopg2://map_test@127.0.0.1:55439/postgres
postgresql://map_test@127.0.0.1:55439/postgres
```

PG 连接探活命令在现有 T02-T17 报告中没有统一、可复用的固定 invocation，记为“待解析”。实际专项命令必须自行验证其 URL、schema 隔离和清理逻辑；连接权限被 sandbox 拒绝时，不得把重试前的错误算作业务失败，也不得把未重试结果算作通过。

## 3. 验证顺序总览

先执行不依赖服务的 `C` 门禁，再执行可并行的本地服务/数据库 `S` 门禁，最后执行需要多服务和浏览器的真实旅程。T17 迁移与备份恢复是发布流程硬门，必须在数据库专项完成后单独执行，并在失败时阻止后续发布审批。

推荐顺序：

1. 环境、Python、Node、loopback PG 边界。
2. 统一前端 runner、两端 typecheck/build 和已登记纯本地契约。
3. T02 Shopfront 双视口与 ERP 桌面真实 Playwright。
4. T03 搜索、PDP、consent、客服入口、购物车抽屉、ERP buyer 预览专项。
5. 后端 SQLite/API 152 清单、T13 交易/履约/退款、T14 运营审计。
6. T09/T10/T12/T15/T16 的专项 PostgreSQL、真实服务和浏览器证据。
7. T17 安全/可观测性、性能/build、迁移、备份恢复和 fail-closed 负向检查。
8. 汇总本次新证据，输出 `C/S/P`，不把本地结果标成生产完成。

## 4. 统一前端 runner

工作目录：`/Users/feifei/MAP/MAPstore/webfront`。

```bash
cd /Users/feifei/MAP/MAPstore/webfront
npm run verify:shop-development -- --scope unit --output /tmp/map-shop-final-unit-20260911.json
npm run verify:shop-development -- --scope typecheck --output /tmp/map-shop-final-typecheck-20260911.json
npm run verify:shop-development -- --scope build --output /tmp/map-shop-final-build-20260911.json
npm run verify:shop-development -- --output /tmp/map-shop-final-frontend-20260911.json
```

以上 `--scope` 和 `--output` 形式来自 README；输出文件必须是本次新路径且运行前不存在。runner 失败即停止，后续组应保持 `not_run`。当前代码曾演进到 `56` 个 unit、`60` 个总组，历史运行曾在 `8/60`、`41/60` 停止；这些数字不是本次预期。通过条件是本次完整报告退出 0、没有失败组，且报告中的未执行组为空。

预期证据：

- `/tmp/map-shop-final-unit-20260911.json`
- `/tmp/map-shop-final-typecheck-20260911.json`
- `/tmp/map-shop-final-build-20260911.json`
- `/tmp/map-shop-final-frontend-20260911.json`

证据状态：本次 Runbook 不运行命令；上述为建议的新输出路径。历史参考包括 `/tmp/map-shop-luna-full-47-20260911.json`、`/tmp/map-shop-luna-unit-clean-v5-20260911.json`，不能替代本次报告。

## 5. T02 真实关键旅程

ERP 只验收桌面浏览器 `1440px`。Shopfront 验收 `1440px` 与 `390px`；装修器内 `390px` 是 buyer Shopfront 移动预览，不是 ERP 手机版。

### 5.1 T02 主 runner

```bash
cd /Users/feifei/MAP
node MAPstore/webfront/apps/shopfront/acceptance/t02-key-journeys-a11y.runner.mjs
```

runner 应自动申请动态 loopback 端口并启动真实隔离服务；不得预设固定端口，不得写入 `localStorage` 伪造登录，不得使用 `route.fulfill` 或业务 mock。通过条件是 Shopfront `1440/390`、ERP `1440` 均执行，`blocked=0`，runtime/console error 均为 0，且证据包含每个视口的失败/通过明细。

预期证据：

- `/private/tmp/map-t02-key-journeys-a11y-final4-20260911/evidence.json` 是历史参考路径；本次 runner 新证据目录由脚本决定，若输出位置不能从脚本/报告解析，标记为“待解析”。
- 历史专项参考：`/tmp/map-t02-cart-provider-focus-20260911/evidence.json`、`/tmp/map-t02-merchant-directory-pagination-1789134277038/evidence.json`。

### 5.2 T02 已登记专项命令

```bash
cd /Users/feifei/MAP/MAPstore/webfront/apps/shopfront
node acceptance/t02-cart-provider-focus.runner.mjs
node acceptance/t02-merchant-directory-pagination.playwright.mjs
```

第一条覆盖 CartProvider、抽屉关闭和触发器焦点回归；第二条使用真实隔离商家记录验证目录分页、键盘翻页、44px 控件和 `1440/390` 无横向溢出。第二条不是 ERP 验收。两条命令的本次新证据目录未在报告中提供固定可写路径，记为“待解析”；历史路径只用于比对。

契约命令：

```bash
cd /Users/feifei/MAP
node MAPstore/webfront/apps/erp/src/lib/t02-erp-auth-bootstrap.contract.mjs
node MAPstore/webfront/apps/erp/src/lib/t02-erp-page-accessibility.contract.mjs
```

契约通过不能替代真实登录和桌面浏览器页面验收。

## 6. T03 专项

以下命令均来自对应报告。各 runner 使用真实隔离 API/SQLite/Chrome；故障态只能通过报告允许的网络中断或真实服务错误验证，不能用合成 API 响应代替。

### 6.1 搜索结果语义

```bash
cd /Users/feifei/MAP
node MAPstore/webfront/apps/shopfront/src/lib/discovery.contract.mjs
npm run typecheck --workspace @map/shopfront --prefix MAPstore/webfront
T03_SEARCH_ARTIFACT_DIR=/tmp/map-t03-search-results-final-20260911 \
  node MAPstore/webfront/apps/shopfront/acceptance/t03-search-results.runner.mjs
```

证据：`/tmp/map-t03-search-results-final-20260911/evidence.json` 及 runner 生成的 1440/390 截图。失败即停；精确 SKU 零结果不得被相关推荐冒充命中。

### 6.2 PDP 主图、缺图与长标题

```bash
cd /Users/feifei/MAP
node MAPstore/webfront/apps/shopfront/src/components/pdp-visual-hierarchy.behavior.test.mjs
cd MAPstore/webfront
npm run typecheck --workspace @map/shopfront
cd /Users/feifei/MAP
SHOPFRONT_T06_VERTICAL_ARTIFACT_DIR=/tmp/map-t03-pdp-visual-hierarchy-final-20260911 \
  node MAPstore/webfront/apps/shopfront/acceptance/t06-complete-vertical.runner.mjs
```

证据：`/tmp/map-t03-pdp-visual-hierarchy-final-20260911/evidence.json`。有图必须来自真实静态资源；缺图只能显示明确占位，不生成商品事实。

### 6.3 Consent 非遮挡、客服安全区、购物车抽屉

```bash
cd /Users/feifei/MAP
node MAPstore/webfront/apps/shopfront/src/components/analytics-consent-ui.contract.mjs
node MAPstore/webfront/apps/shopfront/src/components/support-floating-layout.contract.mjs
node MAPstore/webfront/apps/shopfront/src/lib/cart-drawer-visual.contract.mjs
node MAPstore/webfront/apps/shopfront/acceptance/t03-consent-ui.runner.mjs
node MAPstore/webfront/apps/shopfront/acceptance/t03-support-floating-layout.runner.mjs
node MAPstore/webfront/apps/shopfront/acceptance/t03-cart-drawer-visual.runner.mjs
```

证据路径：

- consent：本次新目录由 `T03_CONSENT_ARTIFACT_DIR` 是否被 runner 支持决定；报告只固定了 `/tmp/map-t03-consent-ui-<timestamp>/evidence.json`，固定新路径能力“待解析”。历史参考 `/tmp/map-t03-consent-ui-focus-final-20260911/evidence.json`。
- support：`/tmp/map-t03-support-floating-layout-final-20260911/evidence.json` 是历史参考；报告未规定本次新输出环境变量，固定新路径“待解析”。
- cart drawer：`/tmp/map-t03-cart-drawer-visual-final-20260911/evidence.json` 是历史参考；本次新输出目录“待解析”。

通过条件包括：Shopfront `1440/390`、页面没有遮挡/横向溢出，入口和操作控件满足触控/焦点要求；consent 未同意、拒绝、撤回或服务失败时 analytics 关闭；明确同意后才记录当前页面；抽屉 scrim 在后、面板不透明且关闭焦点回归。

### 6.4 ERP buyer `390px` 预览

```bash
cd /Users/feifei/MAP/MAPstore/webfront
npm run verify:storefront-preview --workspace=@map/erp
npm run typecheck --workspace=@map/erp
cd /Users/feifei/MAP
node MAPstore/webfront/apps/erp/src/storefront/storefront-preview-reliability.playwright.cjs
```

证据：本次新 `/private/tmp/map-t03-erp-preview-*.json`，具体文件名由脚本生成；历史参考 `/private/tmp/map-t03-erp-preview-fix-final-20260911.json`。必须验证真实 preview POST、snapshot/data URL、frame ready/error/超时、撤回后的失败态和切页清理。ERP 仍只按桌面入口验收。

## 7. 后端整合与分组命令

### 7.1 SQLite/API 152 清单

以下是机器证据中记录的完整 `152` 清单。`152` 只是该历史命令的测试范围标识；本次通过条件不是预填 `152 passed`，而是命令退出 0、报告无失败且每个文件均实际执行。

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_connector_hardening.py \
  backend/tests/test_payment_provider.py \
  backend/tests/test_payment_webhook_normalize.py \
  backend/tests/test_storefront_publishing.py \
  backend/tests/test_storefront_schedules.py \
  backend/tests/test_saved_searches.py \
  backend/tests/test_fulfillment_saga.py \
  backend/tests/test_fulfillment_rules.py \
  backend/tests/test_refund_money_safety.py \
  backend/tests/test_partial_shipping.py \
  backend/tests/test_shop_order_return_requests.py \
  backend/tests/test_platform_review_governance.py \
  backend/tests/test_t15_exception_observability.py \
  backend/tests/test_t15_exception_business_paths.py \
  backend/tests/test_t15_catalog_search_errors.py \
  backend/tests/test_t16_content_order_attribution.py \
  backend/tests/test_t17_security_headers.py \
  backend/tests/test_t17_observability_contract.py \
  backend/tests/test_security_regressions.py \
  backend/tests/test_auth_security.py
```

历史机器证据：`/private/tmp/map-shop-backend-integration-20260911/evidence.json`。报告记录的最终历史结果是 SQLite/API `152 passed, 0 failed, 0 skipped`，但本次新运行不得沿用该数字；若需要新的机器可读输出路径，报告没有定义该 pytest 命令的输出参数，记为“待解析”，可保留完整终端日志作为最低证据。

### 7.2 隔离 PostgreSQL 组

```bash
cd /Users/feifei/MAP
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres \
  PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_saved_searches_pg.py \
  backend/tests/test_t09_pg_scale_final.py \
  backend/tests/test_storefront_schedules_postgres.py \
  backend/tests/test_t12_landed_cost_consistency_postgres.py \
  backend/tests/test_t15_transaction_facts_postgres.py \
  backend/tests/test_buyer_review_scope_pg.py \
  backend/tests/test_t10_storefront_preview_security_postgres.py \
  backend/tests/test_t10_storefront_publish_gate_postgres.py
```

历史机器证据仍在 `/private/tmp/map-shop-backend-integration-20260911/evidence.json`；本次输出文件路径未由 pytest 命令定义，记为“待解析”。PG 连接被环境拒绝时停止 PG 分组并记录环境阻断，不将其改写成业务通过。

### 7.3 安全、租户与 revision 组

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_alembic_revision_scan.py \
  backend/tests/test_connector_test_authority.py \
  backend/tests/test_t17_security_headers.py \
  backend/tests/test_t17_observability_contract.py \
  backend/tests/test_security_regressions.py \
  backend/tests/test_auth_security.py \
  backend/tests/test_api_auth.py \
  backend/tests/test_platform_admin_auth.py \
  backend/tests/test_shop_tenant_resolution_reliability.py
```

证据：终端完整输出；历史整合证据 `/private/tmp/map-shop-backend-integration-20260911/evidence.json`。本次机器报告路径“待解析”。

## 8. T09、T10、T12、T14、T15、T16 专项

### 8.1 T09 发现、规模与查询计划

```bash
cd /Users/feifei/MAP
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres \
  PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_saved_searches_pg.py backend/tests/test_t09_pg_scale_final.py
node backend/tests/buyer_discovery_acceptance_runner.mjs
```

若报告要求的 `buyer_discovery_acceptance_runner.mjs` 仍可从仓库根直接执行，则使用上述命令；它的固定环境变量、若需先启动哪些服务以及本次新证据目录在报告中未完整统一，无法确认时标记为“待解析”，不得猜测启动步骤。

历史证据：`/private/tmp/map-t09-pg-final/catalog-scale.json`、`/private/tmp/map-t09-pg-final/saved-search-rls.json`、`/private/tmp/map-t09-buyer-discovery/evidence.json` 及对应 1440/390 截图。通过条件是租户/账号隔离、`zone_id` 硬条件、过滤排序先于分页、无重复漏项、动态属性索引命中；本地耗时不外推生产 SLA。

### 8.2 T10 装修发布、历史、排期并发

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_storefront_schedules.py \
  backend/tests/test_storefront_publishing.py
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres \
  PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_storefront_schedules_postgres.py \
  backend/tests/test_t10_storefront_publish_gate_postgres.py \
  backend/tests/test_t10_storefront_read_consistency_postgres.py
T10_RELEASE_HISTORY_EVIDENCE=/private/tmp/map-t10-release-history-final-20260911 \
  node backend/tests/t10_storefront_release_history_acceptance.mjs
```

证据：本次新目录 `/private/tmp/map-t10-release-history-final-20260911/`（若脚本支持该目录变量）；后端 pytest 无固定机器输出路径，记为“待解析”。历史参考 `/private/tmp/map-t10-release-history-20260911/evidence.json`、`/private/tmp/map-t10-storefront-publish-gate/evidence.json`。任何重复 schedule、旧线上版本被覆盖、跨租户读取、人工发布未返回 `409 conflict`，立即停止。

### 8.3 T12 目的地、税费与 landed cost

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. ./.venv-test/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_shop_tax_api.py \
  backend/tests/test_t12_landed_cost_consistency_postgres.py \
  --disable-warnings
T12_LANDED_COST_EVIDENCE=/private/tmp/map-t12-landed-cost-final-20260911 \
  node backend/tests/t12_landed_cost_real_playwright.mjs
```

证据：`/private/tmp/map-t12-landed-cost-final-20260911/evidence.json`。历史参考 `/private/tmp/map-t12-landed-cost-20260911/evidence.json`。必须保持精确 SKU、数量、目的地、市场和币种一致；不可配送或报价失败时清除旧费用、明确错误并禁用结账，不能将 `not_quoted` 显示成 0 或免费。

### 8.4 T14 运营、售后与审计

T14 报告列出 `backend/tests/test_shop_order_return_requests.py`、`backend/tests/test_t14_governance_contract.py`，但没有给出完整可复用的命令行 invocation，也没有在该报告中固定统一证据输出路径。因此本项命令为：`待解析`。不得根据历史 `11 passed` 或 PostgreSQL `1 passed` 自行拼接未来命令。

现有可确认的检查对象：退款/退货批准与拒绝、申请理由/决定理由、操作者/时间/订单/实体 ID、ERP `ErpAuditEvent`、商家/平台租户隔离、空操作者 fail-closed。现有历史证据路径若要引用，必须以报告或证据清单再次确认；本 Runbook 不把未在 T14 报告中固定的路径伪造为新证据。

### 8.5 T15 异常可定位性与经营事实

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_t15_exception_observability.py
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_t15_exception_business_paths.py
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_t15_catalog_search_errors.py \
  backend/tests/test_t15_exception_observability.py
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres \
  PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_t15_transaction_facts_postgres.py
node backend/tests/t15_storefront_activity_runner.mjs
```

`t15_storefront_activity_runner.mjs` 的动态端口、证据目录和前置服务均由 runner 自己管理时才可执行；若当前文件无法确认这些接口，命令参数记为“待解析”。通过条件是错误信号带安全 request/correlation/租户上下文，敏感信息不落日志，重复请求在进程边界内稳定去重；交易指标按商家、市场、时间和币种隔离，未知不显示为 0。生产日志采集、跨进程 exactly-once、告警平台未在本地命令中完成。

### 8.6 T16 内容归因与 consent 故障恢复

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_t16_content_order_attribution.py
node MAPstore/webfront/apps/shopfront/acceptance/t16-content-order-attribution.runner.mjs
```

证据：本次新输出目录/文件需从 runner 参数或源码确认，报告未规定固定的新变量；历史参考 `/tmp/map-t16-content-order-1789126668205/evidence.json`。通过条件是 Shopfront `1440/390` consent 故障→继续购物→恢复→明确同意→撤回，内容→精确 SKU→购物车→checkout→服务端确认订单；两商家同 slug 不串租户，失败支付不产生成功事实，重复确认幂等，退款与 GMV/净额分口径；ERP 只验收桌面 `1440px`。

## 9. T17 安全、可观测性、性能、迁移与备份恢复

### 9.1 安全与可观测性

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_t17_security_headers.py \
  backend/tests/test_t17_observability_contract.py
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  backend/tests/t17_observability_real_harness.py
```

证据：`/private/tmp/map-t17-observability/evidence.json`。必须验证 `/healthz`、真实依赖失败时 `/readyz=503`、request/correlation ID、安全响应头、CORS 白名单、错误脱敏、限流依赖故障 fail-closed，以及 Shopfront `1440/390`、ERP 桌面 `1440`。本地 HTTP 不应伪造 HSTS；不得泄漏 DSN、JWT、secret、堆栈或内部路径。

### 9.2 性能与构建

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  backend/tests/t17_performance_real_harness.py
```

该 harness 会调用真实 build、preview 和 `backend/tests/t17_performance_gate.mjs`；报告未给出可单独复用的参数清单，若入口或输出参数不匹配，标记“待解析”并停止，不手工拆成未经确认的替代命令。历史证据：`/private/tmp/map-t17-performance/evidence.json`。门禁应检查无 source map/重复 chunk、JS/CSS/图片阈值、可获得时 LCP/CLS/长任务、首页 hero 优先级；这些是本地阈值，不是生产 SLA。

### 9.3 Revision 扫描与迁移链

```bash
cd /Users/feifei/MAP
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  backend/scripts/check_alembic_revisions.py backend/alembic/versions
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  -m pytest -q -o addopts='' backend/tests/test_alembic_revision_scan.py
```

T17 迁移 gate：

```bash
cd /Users/feifei/MAP
PGCLIENTENCODING=UTF8 \
T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' \
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python \
  backend/scripts/t17_migration_release_gate.py \
  --output /private/tmp/map-t17-migration-final-20260911
```

报告另有 `./.venv-test/bin/python` 版本的同一脚本命令；本地执行时必须先确认使用哪个已存在 venv，不得静默替换。T17 gate 必须从报告规定的真实前置 revision 运行，验证 `0198 -> ... -> 0204`、唯一 head、`0203/0203b/0204s` 合并、历史 `0191` 升级、适用 downgrade、不可安全 downgrade 的拒绝、关键对象、审计不可变性和临时 schema 清理。任一失败保持 fail-closed，不进入发布审批。

证据：

- `/private/tmp/map-t17-migration-final-20260911/release-manifest.json`：本次建议的新目录。
- `/private/tmp/map-t17-migration-reverify-pass-20260911/release-manifest.json`：历史参考。
- `/private/tmp/map-t17-migration-reverify-pass-20260911/cleanup-and-summary.json`
- `/private/tmp/map-t17-migration-reverify-pass-20260911/restore-schema-check.json`

### 9.4 备份、恢复与负向 gate

备份/恢复由 `t17_migration_release_gate.py` 内部使用 `pg_dump --format=custom --no-owner --no-acl --schema=<random-schema>`、`pg_restore --list`、显式恢复 schema 和 `pg_restore --clean --if-exists` 完成；报告未提供可脱离该 gate 的安全独立命令，因此不得自行拆出生产备份命令。

必须额外执行同一 gate 的缺 URL 负向检查，命令参数与报告未给出一条完整、可复制的 shell invocation；应使用报告已确认的 `T17_MIGRATION_DATABASE_URL` 缺失场景，具体命令记为“待解析”。预期是退出非零、manifest `gate_passed=false`，并且不连接通用或生产 URL。

本地 evidence 必须包含 dump、restore list、restore log、恢复后 revision/关键表检查和 `t17_* schema count=0`。任何“dump 成功但 restore 复验失败”、临时 schema 未清理、缺 URL 仍继续、或 `production_backup_completed` 被写成 true，都立即停止。

## 10. 可并行与必须串行

可并行：

- 统一前端 `unit/typecheck/build` 三个 scope 可分别运行，但同一工作树只允许一个完整 runner 写同一输出路径；更稳妥的做法是 unit、typecheck、build 串行后再跑全量。
- 后端 SQLite/API 152 组、T13 纯 SQLite、T15 纯契约可与前端 `C` runner 并行。
- T02/T03/T16 的真实浏览器 runner 仅在各自自动申请动态端口、使用独立证据目录且不会共享固定端口时并行；任一端口或临时数据库冲突就改串行。
- T09/T10/T12/T15 的 PG 专项可在各自明确创建随机 schema、角色和清理边界时并行；同一输出目录不得并写。

必须串行：

- 环境和 PG 连接边界必须先通过。
- 统一前端全量 runner 失败后，不得把后续未执行组标绿。
- T17 迁移、downgrade、dump/restore 与任何可能共享 schema/角色/数据库级资源的 PG 迁移操作串行。
- 迁移 gate、备份恢复和负向缺 URL gate 结束并清理后，才可汇总本地发布准备结论。

## 11. ERP 与 Shopfront 验收边界

| 产品 | 支持视口 | 必验内容 | 明确禁止的推断 |
| --- | --- | --- | --- |
| ERP | 桌面 `1440px`；业务壳保留桌面最小宽度 | 登录、装修器、活动、售后、发布/恢复/排期、运营展示、权限和错误态 | 不开发、不验收、不统计 ERP 手机版；历史 ERP 390 截图不算支持证据 |
| ERP 内 buyer 预览 | 宿主仍为 ERP 桌面；预览内容可为 buyer `390px` | 真实 snapshot/frame、ready/error/重试、切页清理 | 不把 buyer 预览称为 ERP mobile |
| Shopfront | 桌面 `1440px`、手机 `390px` | 搜索、类目、PDP、店铺、购物车、checkout、consent、归因、横向溢出、触控和焦点 | 不把隔离商品/订单/provider 结果当生产事实 |

## 12. 本轮禁止项

- 禁止修改 README、状态总表、代码、测试、迁移、配置或部署文件；本 Runbook 本轮只新增自身。
- 禁止运行真实生产部署、迁移、备份或回滚；禁止真实支付、退款、物流/税务 provider 调用。
- 禁止 `route.fulfill`、业务 mock、假商品、假订单、假 provider 回执、用平台总量补商家归属。
- 禁止把历史 `passed`、历史截图、历史 `not_run` 或历史局部契约通过当成本次新通过。
- 禁止把 ERP buyer `390px` 预览或历史 ERP 移动验收写成 ERP 手机版支持。
- 禁止输出 secret、token、真实连接凭据或生产 URL；本文只使用无 secret 的 loopback 连接形状。
- 禁止在命令未被报告或仓库入口确认时自行创造参数；统一标记“待解析”。

## 13. 最终 C/S/P 判定模板

本地验证结束后只填写本次新命令和新证据：

| 范围 | C | S | P | 结论 |
| --- | --- | --- | --- | --- |
| T02/T03 Shopfront 与 ERP 桌面 |  |  | 0 | 仅 C/S 通过才可记本地收口 |
| T04/T09/T10/T12/T13/T14/T15/T16 后端与真实旅程 |  |  | 0 | PG/服务/浏览器证据缺一不可按范围判断 |
| T17 安全、性能、迁移、备份恢复 |  |  | 0 | 任一 release gate 失败即停止 |
| T00 本地发布准备总门禁 |  |  | 0 | `P=0`，不得写生产放行 |

本 Runbook 本身不执行上述命令；它只定义准确命令、证据位置、串并行关系和失败即停规则。

## 14. 2026-09-11 当前 head `0206` 终验补充

本地隔离 PostgreSQL 最终 gate 已执行并通过，manifest 为 `/private/tmp/map-t17-migration-release-0206-final3-20260911/release-manifest.json`。该 manifest 记录唯一 head `0206`、fresh/旧 `0191` 升级、`0203/0203b/0204s -> 0204 -> 0205 -> 0206` 合并、`0205 -> 0206` 双次升级、`0206 -> 0205`、适用旧链 downgrade、关键表/列/版本、custom dump/restore、恢复后复验及临时 schema 清理。缺 URL fail-closed manifest 为 `/private/tmp/map-t17-migration-release-0206-no-url-20260911/release-manifest.json`。

本次发现并修复的均为 T17 gate 验证实现缺口：旧 head `0204` 硬编码、多个临时 schema 导致旧 `pg_trgm` operator class 归属冲突、以及 head downgrade 安全拒绝文案匹配落后。业务 migration `0206` 未修改。全链 SQLite Alembic 不作为生产门禁；若复现既有 `0203` SQLite `ALTER COLUMN ... DROP DEFAULT`，只记录为测试后端限制，不改变 PostgreSQL 结论。
