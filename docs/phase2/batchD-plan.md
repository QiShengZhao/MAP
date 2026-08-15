# 二期批次 D · 履约与平台化（任务级实施计划）

日期：2026-08-15
周期：**10 周**
上游：`docs/phase2/plan.md` §5.2 · `docs/phase2/dev/commerce.md` §4.4 ·
`docs/phase2/batchB-plan.md` §15 · `docs/phase2/batchC-plan.md` §15

> 本计划只列批次 D 的交付物。批次 C 收口与本批并行时，两个批次的共享文件
> 边界仍按 batchB-plan §14 执行：迁移号先声明、`models.py` 只改声明到的类、
> `backend/app/engine/**` 不碰。

## 0. 现状（实测）

| 领域 | 现状 | D 要补的缺口 |
|---|---|---|
| 订单结构 | `Order` 无 `parent_order_id`；`OrderItem` 建单后除 `tenant_id` 外不更新；无拆单/合单/改址/改品/补发单据 | 先加订单关系与操作审计，再谈业务规则 |
| 履约 | `Shipment`/`ShipmentItem` 支持一单多包裹；`ErpWarehouse`/`ErpInventory`/`ErpStockMovement` 有多仓数据 | 缺「这单从哪个仓发」的路由决策 |
| 库存 | 主档 `stock/reserved_stock` + 多仓 `qty/locked_qty`；有原子扣减 | 缺预售、缺货登记、批次/效期、路由后仓库级锁定 |
| 权限 | 租户内仅 `owner/admin/operator/manager`；`require_role` 只做粗粒度 | 需运营/客服/财务/仓管 + 商家侧审计 + agent 服务账号 |
| 开放能力 | `ApiKey` 只服务 new-api 网关；无对外业务 API Key、限流、Webhook | 开放 API + Webhook 订阅/重投/版本化 |
| 数据迁移 | 有 `ErpMigrationTask`、采集/刊登任务；无 Shopify/Amazon 批量导入或全量导出 | 迁移/导出作为独立批处理能力 |
| 多店铺 | `SellerShop` 是租户级单一门面；`ErpWebsiteSite` 有 site 维度 | 一租户多店/多站点数据与配置分离 |

## 1. 准入判据

批次 D 的主题是「**平台能接住多店铺、多仓、复杂履约与可集成**」。优先级：

| 类 | 判据 | 任务 |
|---|---|---|
| 结构性阻塞 | 不改订单/库存模型，后面全要返工 | D1 · D2 |
| Agent 钩子 | D5 的 agent 服务账号必须在细粒度权限落地时一起做 | D5 |
| 平台化能力 | 开放 API/Webhook 决定 SaaS 能否签中大客户 | D4 |
| 数据迁移 | Shopify/Amazon 迁入是获客摩擦点 | D6 |

## 2. D0 · 批次 D 地基（2 周）

### 2.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D0-1 | 订单模型地基：`Order.parent_order_id`、`Order.change_reason`、`OrderItem.original_item_id`、订单操作审计表 | 3d |
| D0-2 | 状态机扩展：拆单/合单/改址/改品/补发都在 `Order`/`OrderItem` 状态机上表达，不直改字段 | 2d |
| D0-3 | 迁移 `0099`：新增列与审计表；`db_bindings` 登记；RLS 覆盖 | 1d |
| D0-4 | 测试：迁移升级、边界、租户隔离、状态机白名单 | 2d |

### 2.2 关键约定

- 拆单不复制订单行金额；原单行拆出数量后，原行 `qty` 语义保持为原始订购量，
  新增 `allocated_qty`/子单引用记录已拆分数量。
- 改址改品必须走状态机并写审计，不允许 `order.address = ...` 散落。
- 所有 D 批次新表必须登记 `db_bindings` 并执行 `RLS_SQL`。

## 3. D1 · 拆单/合单/改址/改品/补发（3 周）

### 3.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D1-1 | 服务层 `split_order`：按行数量拆分，子单继承优惠/税费分摊 | 3d |
| D1-2 | 服务层 `merge_orders`：同买家同店铺待支付/待发货订单合并 | 2d |
| D1-3 | 改址 `change_order_address`、改品 `replace_order_item`、补发 `reship_order_item` | 3d |
| D1-4 | HTTP 薄封装 + 商家审计 | 2d |
| D1-5 | 资损测试：部分退款与拆分后的行级折扣/税额/库存回补一致性 | 2d |

### 3.2 关键约定

- 金额分摊只能来自 B3 的 `allocate_discount` / `allocate_tax`，不另写分摊。
- 补发扣真实库存，扣不到则 `409`，不静默建零库存单。
- 合单只能合并同租户、同买家、同币种、同卖家且都未发货的订单。

## 4. D2 · 分仓路由（2 周）

### 4.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D2-1 | `ErpWarehouse` 增加路由能力字段：region、优先级、是否可用、承运商关系 | 2d |
| D2-2 | `warehouse_routing.py`：按成本/时效/库存综合打分，返回每行发货仓 | 3d |
| D2-3 | 下单/发货时把选定仓库写入 `Shipment`/`ShipmentItem` | 2d |
| D2-4 | 仓库级 `locked_qty` 锁定与释放；库存不足回退候选仓 | 3d |
| D2-5 | 测试：单仓、多仓、缺货回退、同订单多仓、租户隔离 | 2d |

### 4.2 关键约定

- 路由只读，不改库存主档；真正锁库走 `stock_ops.py` 原子路径。
- 分仓路由必须发 `inventory.routed`/`shipment.routed` 领域事件，给 agent 信号。

## 5. D3 · 库存完整性（3 周）

### 5.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D3-1 | 预售库存：`available_on`、可售/锁定窗口 | 2d |
| D3-2 | 缺货登记：`backorder` 记录、到货通知 | 2d |
| D3-3 | 批次/效期：`erp_inventory_lots`，按批次出库 | 3d |
| D3-4 | 库存领域事件：adjust/route/backorder/expiry 全发事件 | 2d |
| D3-5 | 测试：预售不超卖、缺货登记、批次 FIFO、事件幂等 | 3d |

### 5.2 关键约定

- 预售不占用 `reserved_stock` 的语义，用独立可售窗口，避免主档库存被错误回补。
- 批次/效期不替代现有 `ErpInventory`，作为其扩展明细。

## 6. D4 · 开放 API + Webhook（2 周）

### 6.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D4-1 | 业务 API Key：`merchant_api_keys`，密钥加密存储，权限 scope | 2d |
| D4-2 | 业务 API 限流：按租户 + key + 端点桶 | 2d |
| D4-3 | Webhook 订阅、签名、重试、死信 | 3d |
| D4-4 | API 版本化：`/v1/merchant/*` 服务层封装 | 2d |
| D4-5 | 测试：密钥不可读回、限流、重投幂等、签名防伪 | 3d |

### 6.2 关键约定

- 密钥只回 `secret_masked`；主密钥缺失时拒绝存储，不落明文。
- Webhook 用 `ErpOutboxEvent` 复用现有可靠发布与重试，不另造一套消息系统。

> **D4 收口状态（2026-08-15）**：D4-1 至 D4-4 已落地。商户 API Key 通过 `/v1/merchant/*` 校验 tenant/scope；限流使用 Redis 共享桶；Webhook dispatcher 扫描已发布 outbox，按订阅匹配投递、签名、重试和 dead；D4 测试集覆盖 HTTP 鉴权、scope、租户隔离、Redis 限流、签名、双订阅投递幂等和迁移边界。D4-5 的自动化证据已补齐，待在远端环境执行一次完整 Redis/PostgreSQL 验收。

## 7. D5 · 细粒度权限与 agent 服务账号（2 周）

### 7.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D5-1 | 租户角色：`operations`/`support`/`finance`/`warehouse` | 2d |
| D5-2 | `agent service account` 身份：独立账号、scope、审计区分人/agent | 2d |
| D5-3 | 商家侧操作审计：所有高风险写路径写 `erp_audit_events` | 2d |
| D5-4 | 权限测试：越权 403、agent 账号可收窄、审计可区分 | 2d |

### 7.2 关键约定

- Agent 服务账号不能拥有 owner/admin 的隐含能力；默认最小权限。
- 审计 `actor_kind` 必须区分 `user` / `agent`。

## 8. D6 · 数据迁入迁出与多店铺/多站点（3 周）

### 8.1 任务

| ID | 内容 | 预估 |
|---|---|---|
| D6-1 | Shopify/Amazon 批量导入：模板、校验、幂等、错误报告 | 3d |
| D6-2 | 全量导出：商品/订单/客户，格式版本化 | 2d |
| D6-3 | 一租户多 `SellerShop`：数据与配置按 `shop_id` 分离 | 3d |
| D6-4 | 多站点：`ErpWebsiteSite` 与店铺绑定，前台按站点取数 | 2d |
| D6-5 | 测试：导入幂等、跨店隔离、站点配置不串 | 2d |

### 8.2 关键约定

- 多店铺改造是最大改动面；先做数据迁移，再动查询作用域。
- 所有既有 `resolve_shop_id` 调用点不能假设一租户只有一个 active 店铺。

## 9. 🪝 Agent 钩子（批次 D 的 Definition of Done）

| 钩子 | 落在 | 完成标准 |
|---|---|---|
| **Agent 服务账号身份** | D5-2 | agent 独立账号，权限可被商家收窄，审计能区分人/agent |
| **库存变更发领域事件** | D3-4 | 所有库存变更经 outbox 发结构化事件，重试幂等 |

## 10. 排期

```
D0（订单/库存模型地基，2 周）
D1（拆合单/改址改品/补发，3 周）  ── 依赖 D0
D2（分仓路由，2 周）               ── 依赖 D0，可与 D1 部分并行
D3（库存完整性，3 周）             ── 依赖 D2 的仓库锁定语义
D4（开放 API + Webhook，2 周）     ── 可提前与 D1 并行
D5（细粒度权限 + agent 账号，2 周）── 可提前与 D4 并行
D6（数据迁移 + 多店铺，3 周）      ── 依赖 D5 的权限与 D1 的订单模型
```

## 11. 出口验收（全绿才进批次 E）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | 拆单/合单/改址/改品/补发 | 真实 API 创建子单，行级金额与库存回补一致 |
| 2 | 分仓路由 | 同商品两仓库存，下单按策略选仓，缺货回退可验 |
| 3 | 预售/缺货/批次 | 预售不超卖，缺货登记可查，批次 FIFO |
| 4 | 开放 API | 商户 key 可调业务 API，密钥不可读回，限流生效 |
| 5 | Webhook | 订阅事件可重投，签名可验，失败进死信可查 |
| 6 | 细粒度权限 | 客服不能碰财务；agent 账号权限可收窄，审计可区分 |
| 7 | 数据迁移 | Shopify 样例导入幂等，导出文件版本化 |
| 8 | 多店铺/多站点 | 同租户两店铺数据隔离，站点配置不串 |
| 9 | 边界 | `test_db_boundaries.py` 绿；新表在 `db_bindings` + RLS |

## 12. 风险

| 风险 | 缓解 |
|---|---|
| 多店铺作用域改造触碰所有查询 | D6 单独排期，先迁移后切查询；每次改作用域跑边界测试 |
| 拆单后行级金额/退款算错 | 分摊只复用 B3；拆分后资损测试作为门禁 |
| 开放 API 密钥泄露 | 主密钥 KMS 注入；明文永不回传；生产启动自检 |
| 分仓路由与库存锁竞争 | 路由只读；锁库仍走原子 SQL，失败整体回滚 |
| 与并行引擎线冲突 | 遵守 batchB-plan §14 文件边界 |

## 13. 与并行引擎线的边界

沿用 batchB-plan §14：

| 文件 | 归属 |
|---|---|
| `backend/app/engine/**`、`backend/tests/test_engine_*.py` | 引擎线独占，批次 D 不动 |
| `services/shop_order/**`、`services/shop_erp/**`、`backend/app/platform_services/shop_*` | 批次 D 主场 |
| `backend/app/domain/models.py` | 共享热点；本批只声明 D0/D1/D3 的类 |
| `backend/alembic/versions/` | 迁移号从 `0099` 起，先声明再占用 |

## 14. 明确不做（顺延）

| 项 | 去向 | 理由 |
|---|---|---|
| 可视化拖拽装修 | 不做 | 批次 C 已定 |
| Meilisearch / Typesense | 批次 E 后评估 | 先 PG 验证 |
| 会员主档 / 积分 | 批次 E | 会员价只读传入 tier |
| 亚太本地支付 | 批次 E | 与亚太税务/物流一并做 |
| 引擎与 Agent 舰队 | 批次 F | 批次 D 只做 agent 服务账号与事件钩子 |

## 15. 批次 D 收口状态

> **D0-D6 已完成（2026-08-15）**。D0/D1 订单操作与拆合单、D2 分仓路由、D3 预售/缺货/批次库存、D4 商户 API/Webhook、D5 细粒度权限与 agent 服务账号、D6 数据迁入迁出与多店铺/多站点均已合入 `origin/main`。迁移 head 为 `0104`；D 专用验收集 `test_order_operations.py`、`test_warehouse_routing.py`、`test_openapi_webhooks.py`、`test_inventory_integrity.py`、`test_roles.py`、`test_data_transfer.py`、`test_db_boundaries.py`、`test_migrations.py` 共 53 项通过。

> D 批次明确顺延项仍按 §14 执行，不把批次 E/F 能力计入 D 的完成范围。
