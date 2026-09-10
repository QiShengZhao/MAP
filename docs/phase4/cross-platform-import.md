# 跨平台商品导入（ERP）

日期：2026-09-03 · 状态：**PARTIAL：本地契约与代码门禁通过；真实平台凭据 E2E 未验证**

本文记录 ERP 跨平台商品导入的当前实现边界。它不是平台授权或生产发布证明；没有真实
平台账号、凭据和目标环境响应时，不得把本地测试结果描述为生产导入成功。

## 支持来源与主链路

`source` 支持 `shopify`、`amazon`、`temu`、`tiktok`、`1688`、`alibaba` 和 `csv`。
ERP 页面 `/data-transfer` 提供两种输入方式：

- **连接器拉取**：页面选择已配置的渠道连接，向 Preview 接口提交 `rows: []`；服务端
  按 `source` 调用只读连接器 `pull_products`，不从浏览器接收 secret。
- **粘贴载荷**：用户粘贴商品 JSON 数组（或 `{ "rows": [...] }`）或 CSV。前端只做
  可恢复的语法解析，最多提交 500 行；字段标准化和业务校验仍由服务端完成。

两种输入都遵循同一条不可跳过的链路：

```text
来源连接器/JSON/CSV
    → POST /v1/erp/data-transfer/import/preview（不写 Catalog 商品）
    → 展示逐行事实与 created/updated/skip 计划
    → 用户明确确认
    → POST /v1/erp/data-transfer/import/apply
    → Catalog owner 创建/更新 inactive 草稿
    → 商品管理核对 → 刊登上货
```

## Preview / Apply 契约

Preview 请求的业务字段为：

```json
{
  "shop_id": "optional-shop-id",
  "source": "shopify",
  "rows": [],
  "update_existing": false,
  "operation_key": "stable-preview-operation-key"
}
```

`rows: []` 是连接器拉取的明确信号；手工 JSON/CSV 则提交标准化前的商品行。Preview
返回 `batch_id`、`input_digest`、本次预览的随机 `preview_token`、`status`、`source`、`rows`
和计数。逐行结果包含来源 ID、标准化后的商品字段（可用时包括名称、价格/币种、规格、
图片）、状态及错误/警告。Preview 成功只冻结待审核快照，不创建商品。

Apply 请求主路径严格使用：

```json
{
  "batch_id": "preview-batch-id",
  "preview_token": "preview-token-from-preview",
  "input_digest": "optional-digest-from-preview",
  "operation_key": "stable-apply-operation-key"
}
```

Apply 必须拥有匹配的 `batch_id` 和 `preview_token`，并提供 apply 幂等 `operation_key`；
过期、篡改、重复使用或不匹配的预览会失败关闭。Apply 返回 `status`、`succeeded`、
`failed`、`errors`、`created` 和 `updated`。`GET /v1/erp/data-transfer/imports/{batch_id}`
用于刷新批次状态和逐行错误。

前端只在 Preview 成功、有 batch/token 且用户确认后启用 Apply。页面不发送
`input_mode`、`format`、`connection_id` 等非契约字段，连接器模式只使用 `rows: []`。
预览或应用失败不会用本地数据、随机结果或 toast 冒充成功。

## 安全与数据边界

- Preview token 使用密码学随机值返回给本次会话，ERP 数据库只保存 `preview_token_hash`；
  预览有效期为 30 分钟。`input_digest`、preview `operation_key` 和 apply
  `operation_key` 在租户范围内幂等，所有批次查询带 `tenant_id`。
- `0181` 为增量迁移，为 `data_import_batches` 增加 token hash、过期时间、输入摘要、
  规范化快照、操作键和更新选项，并建立租户级操作键索引；它不把 secret 或平台响应
  凭据写进 ERP 批次。
- 来源库存、reservation、active 状态和可售性均是不可信输入；Catalog owner 会剥离
  来源库存字段，并强制导入结果为 inactive draft。导入不会写入可售库存，运营必须在
  库存管理中另行核对和分仓。
- 已有 `ProductImportRef`（Catalog owner）按租户、来源和外部商品 ID 维护幂等引用。
  命中 active product 且请求没有显式 `update_existing=true` 时返回 conflict，不覆盖
  active 商品。当前 ERP 页面默认 `update_existing=false`。
- Catalog/ERP owner RPC 失败时返回真实错误；批次允许 partial/failed，并保留逐行错误。
  Preview 与 Apply 写入 ERP 审计；UI 不展示或收集平台 secret。

## 平台授权与部署变量

以下变量由部署配置或 secret manager 注入，不能在 ERP 导入页面填写。具体授权仍须由各
平台账号授予对应商品读取权限；缺失时连接器失败关闭。

| 来源 | 所需授权/关键变量 | 说明 |
|---|---|---|
| Shopify | Admin API 商品读取权限；`SHOPIFY_STORE_DOMAIN`、`SHOPIFY_ACCESS_TOKEN`（兼容 `SHOPIFY_ADMIN_ACCESS_TOKEN`） | `SHOPIFY_STORE_DOMAIN` 必须是 host-only 的 `*.myshopify.com` 域名；可选 `SHOPIFY_API_VERSION`。 |
| Amazon | Selling Partner API + LWA 授权；`AMAZON_CLIENT_ID`、`AMAZON_CLIENT_SECRET`、`AMAZON_REFRESH_TOKEN`、`AMAZON_MARKETPLACE_ID`、`AMAZON_SP_API_REGION`、`AMAZON_SELLER_ID` | 商品枚举必须有明确的 `AMAZON_SELLER_ID`；不能用公共 Catalog 搜索替代卖家 listing。 |
| Temu | Partner/Open API 商品读取授权；`TEMU_APP_KEY`、`TEMU_APP_SECRET`、`TEMU_ACCESS_TOKEN` | 可选 `TEMU_API_HOST`，只允许代码中的 Temu host 白名单；默认全球 host。 |
| TikTok Shop | Open Platform 商品读取授权；`TIKTOK_SHOP_APP_KEY`、`TIKTOK_SHOP_APP_SECRET`、`TIKTOK_SHOP_ACCESS_TOKEN`、`TIKTOK_SHOP_CIPHER` | 跨境商品读取必须有 `shop_cipher`；可选 `TIKTOK_SHOP_SHOP_ID`。 |
| 1688 / Alibaba | 对应开放平台商品/供货源读取授权；`SUPPLY_1688_APP_KEY`、`SUPPLY_1688_API_SECRET` | 可选 `SUPPLY_1688_ACCESS_TOKEN`、`SUPPLY_1688_GATEWAY`；Alibaba 使用同一连接器的 Alibaba 来源分支。 |
| CSV | 无平台授权 | 只接受页面粘贴的 CSV；不触发平台请求，服务端仍按同一标准化、Preview、Apply 和 Catalog owner 边界处理。 |

连接器的 URL、签名和错误会按 provider 白名单与脱敏规则处理；secret 不进入商品行、
Preview 响应、批次错误摘要或前端显示。

## 迁移、回滚与运维

迁移 `backend/alembic/versions/20260902_0181_import_preview_apply.py` 从 `0180` 进入，
只为既有 `data_import_batches` 增加两阶段状态所需列和索引，并带有表/列/索引存在性保护。
使用数据库 migration/admin 账号执行：

```bash
cd backend
alembic upgrade 0181
python scripts/check_alembic_revisions.py  # 应报告单一 head 0181
```

若需要回滚本次 schema 变更，在确认没有依赖两阶段字段的运行中批次后执行：

```bash
cd backend
alembic downgrade 0180
```

回滚只移除 `0181` 增加的列和索引，不删除 Catalog 已创建的商品草稿，也不会撤销审计或
平台侧授权；业务回滚须通过现有商品/批量操作 authority 单独处理。生产 PostgreSQL
升级、回滚演练和真实平台凭据 E2E 尚未在本轮验证。

## 验收与未完成项

本地可复核以下门禁（不替代真实平台验收）：

```bash
cd MAPstore/webfront
npm run verify:data-transfer --workspace @map/erp
npm run typecheck --workspace @map/erp
npm run build --workspace @map/erp

cd ../..
cd backend
../.venv-test/bin/pytest -q tests/test_data_transfer.py tests/test_connector_product_import.py
python scripts/check_alembic_revisions.py
```

真实平台账号、授权和网络响应尚未用于本轮端到端验证，因此当前不能宣称 Shopify、Amazon、
Temu、TikTok、1688 或 Alibaba 的生产商品导入已完成。后续验收必须保存各平台真实
Preview/Apply 响应、租户边界、Catalog inactive 状态、库存未被写入、审计记录、部分失败
重试和 30 分钟过期证据；缺少任一 authority 时保持失败关闭。
