# ERP 库存与任务可靠性加固（方案 A：原子 UPDATE + 单事务重构）

日期：2026-08-08

## 背景与问题

对 `services/shop_erp` 深度审查后发现 8 个可靠性问题：

| # | 问题 | 位置 |
|---|---|---|
| 1 | 发货扣库存与订单状态**跨事务**（service 会话先提交，主会话后提交） | `api.py:1596-1632` |
| 2 | `_adjust_stock` 读-改-写**无行锁**，并发扣减丢失更新 | `api.py:99` |
| 3 | 首次建仓**竞态**：并发首次操作同 SKU → 唯一约束冲突 | `api.py:109-122` |
| 4 | `max(0, qty+delta)` **静默截断**超卖，流水却照写 | `api.py:123` |
| 5 | 调拨/收货同样无锁，重复提交重复入账 | `api.py:784, 1162` |
| 6 | 发货对 service 会话与主会话**交错读写**同一批订单 | `api.py:1596-1628` |
| 7 | 采集任务**无幂等**：重复提交重复建商品 | `api.py:1202` |
| 8 | 搬家/刊登任务中途失败**无回滚**，留半成品 | `api.py:1269` |

## 方案

选用**原子 UPDATE + 单事务重构**（对比 FOR UPDATE 行锁 / 事件溯源）：

- 原子 UPDATE 由数据库保证并发安全，无新依赖，天然防丢失更新
- 单事务消除跨会话交错与部分成功
- 幂等用唯一索引 + CAS 状态 + 应用层查重

## 设计

### 1. 新模块 `services/shop_erp/stock_ops.py`

`atomic_adjust_stock(db, tid, warehouse_id, product_id, variant_id, delta, mtype, reason, ref_id="", by="", to_warehouse_id="") -> int`：

1. **原子扣减**：`UPDATE erp_inventory SET qty = qty + :delta WHERE tenant_id=:tid AND warehouse_id=:wid AND product_id=:pid AND variant_id=:vid AND qty + :delta >= 0 RETURNING qty`
   - 超卖防护由 `qty + :delta >= 0` 条件承担：影响 0 行即拒绝，不再静默截断
2. **0 行命中** → 区分两种情形：
   - 记录**不存在** → `INSERT ... ON CONFLICT (tenant_id, warehouse_id, product_id, variant_id) DO UPDATE`（Postgres 分支；SQLite 测试分支直接 insert + flush），首仓初始值取主档 `stock + delta`，消除建仓竞态（#3）
   - 记录**存在但超卖** → 抛 `InsufficientStockError`，调用方整体回滚（#4）
3. **主档同步**：原子 `UPDATE products/variants SET stock = stock + :delta WHERE stock + :delta >= 0`，同样防超卖（#2 主档侧）
4. **写流水** `ErpStockMovement`（全量审计不变）

锁序约定：多仓操作中**调拨固定先扣源仓、后增目标仓**——若先入库会抬高
主档 stock，源仓首建时误读到被抬高后的数量导致超卖静默放行（实现时
实测发现并修正）。并发交叉调拨的死锁由 PG 死锁检测回滚一方，可安全重试。

### 2. `ship_batch` 单事务重构（#1/#6）

单个 service 会话单事务：

```
FOR UPDATE 锁批次 → FOR UPDATE 锁 items → FOR UPDATE 锁订单 →
建/更新 Shipment → 订单置 shipped → stock_ops 原子扣减 →
批次状态 shipped/partial → 单次 commit
```

- 任一步失败整体 rollback，`InsufficientStockError` → HTTP 409
- 不再有主会话/服务会话交错
- service 会话不受 RLS 限制，**必须显式校验 `batch.tenant_id == auth.tenant_id`**（现状主会话校验已隐含，重构后显式化）

### 3. 其余库存端点统一走原子模块（#2/#5）

- `stock_movement` / `stock_transfer` / `receive_purchase` 全部改调 `stock_ops`
- `receive_purchase` 的 `received_qty` 用 CAS：`UPDATE erp_purchase_items SET received_qty = received_qty + :qty WHERE id=:id AND received_qty + :qty <= qty`，影响 0 行 → 409 防重复收货
- 超卖/重复收货一律 HTTP 409 `InsufficientStockError` / `409 duplicate receive`

### 4. 任务幂等（#7/#8）

| 任务 | 方案 |
|---|---|
| 采集 | 应用层查重（同 tenant + source_url 且 status ∈ pending/processing/succeeded → 409）+ 迁移加**部分唯一索引** `(tenant_id, source_url) WHERE source_url != ''`（模型同步声明 `postgresql_where` + `sqlite_where` 双 dialect，测试 create_all 也生效） |
| 搬家 | 整个任务（含复制商品/规格）包进**单事务**；失败 rollback 后重开事务落一条 `status=failed` 任务记录（失败可见），返回 500 |
| 刊登 | 应用层查重（同 tenant + product + action 存在 pending 任务 → 409）+ 单事务创建执行，失败同上落 failed 记录 |

### 5. 数据库迁移 `0031_erp_reliability`

- 清理重复 `source_url`（每个 tenant 保留最新一条），再建部分唯一索引 `ix_erp_collection_tasks_tenant_url`
- 仅 Postgres（迁移用 psycopg2，只跑 PG；SQLite 由 create_all + 模型索引覆盖）

### 6. 错误语义

- 新增 `InsufficientStockError`（`services/shop_erp/stock_ops.py`），API 层映射 HTTP 409 "insufficient stock"
- 发货/调拨/出库超卖一律**显式失败**，不再静默截断
- 重复收货 → 409；重复采集 → 409；重复刊登 → 409

### 7. 测试 `backend/tests/test_erp_reliability.py`

- 并发 10×(-1) 扣减 → 最终 qty 精确，无丢失更新
- 并发首次建仓同 SKU → 不冲突
- 超卖拒绝（409）+ 无流水残留 + 主档不变
- 发货订单缺失/异常 → 回滚后库存不变
- 重复采集任务 → 409 且不重复建商品
- 重复收货 → 409
- 调拨超卖 → 409

## 不改动

- 表结构除新增索引外无变更；API 契约不变（成功路径响应格式一致）
- 不引入 Redis 锁 / 消息队列 / 事件溯源
