# 二期批次 B · 交易与资金正确性（任务级实施计划）

日期：2026-08-12
周期：**8 周** · 工作量约 **88 人日** · 需约 **2.2 人并行**
上游：`docs/phase2/plan.md` · `docs/phase2/dev/commerce.md` §4.2 · `docs/phase2/batch0-plan.md` §12（「每个批次开工前重做一次任务级细化，输入是上一批次的实测结论」）

> 本文档的输入是**批次 A 结束时对现网代码的实测**，不是对上游文档的转述。凡与上游文档冲突处以本文档为准，冲突项列在 §0。

---

## 0. 本次细化推翻了什么

三处上游文档与代码不符，**照文档排期会做错事**：

| 上游文档说 | 实测 | 影响 |
|---|---|---|
| 「**部分退款**（一期明确未做）」<br>`dev/commerce.md` §4.2 | **已经做了。** `_execute_order_refund`（`routes_platform.py:1506`）支持部分退，`Order.refunded_cents`（`models.py:910`）累计多次部分退，且有测试 `test_partial_refunds_accumulate_and_block_overdraw`（`test_shop_round6.py:241`） | 「实现部分退款」这个任务**不存在**。真正的任务是修分摊口径（§5） |
| 「`tax_rules` 已有国家级 `vat_rate`/`duty_rate_bps`」 | **没有 `vat_rate` 这个列**，VAT 税率是 `rate_bps`（基点整数，`models.py:1097`） | 按 `vat_rate` 写代码会 AttributeError |
| 「`RefundRequest`/`ReturnRequest` 已有（`models.py:874/932`）」 | 行号全错。`models.py:874` 是 `FxRate.rate_to_usd`，`:932` 是 `OrderItem.variant_id`。实际 `RefundRequest`=**1068**、`TaxRule`=**1086**、`ReturnRequest`=**1126** | 按行号找会找错文件位置 |

🔴 按 batch0-plan §8 的纪律**契约文档不改**；上述是 `dev/commerce.md` 的事实性勘误，不是契约变更，应直接改正。

---

## 1. 准入判据

批次 B 的主题是「**钱算得对**」。任务分三类，优先级严格递减：

| 类 | 判据 | 任务 |
|---|---|---|
| **正在漏钱** | 现网每天都在产生错账，越晚修损失越大 | **B0**（五项，前置） |
| **结构性阻塞** | 不先改，后面的功能做不出来或要返工 | B1 · B2 |
| **功能补齐** | 文档列的批次 B 交付物 | B3–B8 |

**B0 必须先做完再开 B1**，理由见 §2 结尾。

---

## 2. B0 · 资损止血（前置，9 人日）

调研查出**五个正在漏钱或错账的点**。它们不是「批次 B 要新建的功能」，是现网既有缺陷。

### B0-1 🔴 EU 卖家在自己吃 VAT（3d）

`TaxRule.price_includes_tax=True` 时 `payable_cents()`（`shop_tax.py:66-69`）认定「税已在价里」不再追加。但**前台展示的是净价**——`services/shop_catalog/api.py` 全文从不 import `TaxRule`，`compute_tax` 全库只有两个调用点（`shop_order/api.py:587`、`:752`），都在下单侧。而 `backend/scripts/seed_shop.py:56-66` 给所有 EU 国家设了 `price_includes_tax=True`。

**后果**：既不合规（EU B2C 法律要求展示含税价），又少收了 VAT。

> **口径更正（实施时按代码复核）**：本条原写「卖家从净价里垫付了这笔税」，不确。结算基数 `settlement_base_cents = subtotal - discount` 取的是**含 VAT 的全额**，商家照全额入账；这笔价内税平台仍要向税务申报缴纳。所以**今天垫付方是平台**，不是卖家。按价内税的法定口径本应由卖家承担，但那要改结算基数，会直接改变商家的收入预期——不能静默切换，必须先通知商家并给过渡期。

**B0 阶段只止血**：下单侧对该配置加告警 + 出一张「受影响订单与金额」报表，先确认损失面。展示改造是 B4，但**必须先知道漏了多少**。

**已交付**：`services/shop_order/api.py::_warn_inclusive_price_tax_gap`（每笔留痕）+ `backend/scripts/inclusive_tax_exposure_report.py`（只读敞口报表，按目的国汇总未扣除的价内税）。

### B0-2 🔴 Stripe 后台发起的部分退款被当成全额（2d）

`services/shop_order/api.py:1480-1485`：

```python
if amount_total and amount_refunded and amount_refunded < amount_total:
    log.warning("partial refund on shop order %s (%s/%s), "
                "marking refunded anyway", ...)
was_unshipped = order.status == "paid"
order.status = "refunded"
```

打个 warning 就把订单置全额 `refunded`，**不写 `refunded_cents`、不调 `refund_settlement` 冲回商家分账**。

**修法**：走 `_execute_order_refund` 的同一套记账（写 `refunded_cents`、调 `refund_settlement`、只有退满才改状态）。

### B0-3 🔴 缺货自动退款绕过执行器（1d）

`services/shop_order/api.py:1576-1584`：置 `refunded` + 全额退，**无 `refunded_cents` 写入、无分账冲回**。同 B0-2 修法。

### B0-4 🔴 分账冲回比例的分母口径不一致（2d）

`shop_settlement.py:141-147`：

```python
total = max(1, int(order.total_cents or 0))   # 含税 + 含运费
ratio = min(1.0, refunded_cents / total)
base  = settlement_base_cents(order)          # subtotal - discount，不含税不含运费
back_base = int(round(base * ratio))
```

**分母含税含运费，分子基数不含**。19% VAT 的订单全额退货，只冲回商家约 84% 的已计提销售额——**差额由平台承担**。

**修法**：`ratio` 分母改为可退商品净额，或按实际退的商品金额直接算。需同时校验既有幂等键（`event_key=str(order.refunded_cents)`）语义不破。

⚠️ 此改动会改变历史订单的重算结果，**上线前必须先跑存量对账差异报表**。

### B0-5 🔴 RMA 对折扣订单超额退款（1d）

`shop_rma.py:99-102` 的 `suggested_refund_cents` 用**毛单价**求和，完全不减 `discount_cents` 的分摊份额，只被 `min(..., order.total_cents)` 兜底（`shop_order/api.py:1327`）。折扣订单退货即超退。

**修法**：完整解依赖 B3 的行级分摊落库。B0 阶段先收紧上限（按行摊完折扣后的净额），避免继续超退。

### 为什么 B0 必须在 B1 之前

B1 要收敛 13 处散落的 `order.status = "..."` 进状态机。**先做 B1 会把 B0-2/B0-3 的错误记账逻辑一并固化进新状态机**，之后再修就要动状态机本身。先把记账修对，再收敛状态。

---

## 3. B1 · 订单状态机与行级状态（12 人日）

### 3.1 现状（实测）

- `Order.status` 只有 6 个值：`pending_payment / paid / shipped / delivered / cancelled / refunded`（由 `test_shop_i18n.py:155` 的标签契约测试锁定）。**没有 `partially_shipped`、没有 `partially_refunded`**。
- **没有中央状态机。** Run 有 `run_statemachine.py`（含 CAS + `StaleTransition`），退货有 `shop_rma.py`（`TRANSITIONS` 表），工单有 `support_flow.py`——**订单是唯一没有的主聚合**。
- **13 处散落的 `order.status = "..."`**，分布在 5 个文件，每处配一个临时 `if order.status != X: raise 409`。
- 其中 `services/shop_erp/api.py:4019`（`ship_batch`）**完全没有状态 guard**：批次创建时校验了 `status == "paid"`，但创建到发货之间订单可被取消/退款，`ship_batch` 仍会覆写成 `shipped`。
- `OrderItem` **零状态列**：无 `shipped_qty`/`refunded_qty`/`returned_qty`/`line_status`，也无 `discount_cents`/`tax_cents`。全库 grep `shipped_qty|fulfilled_qty|line_status` = 0 命中。
- 部分退款后订单**保持原状态**（`routes_platform.py:1535` 提前 return），「已部分退款」在状态上不可见。

### 3.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B1-1 | 新建 `services/shop_order/order_statemachine.py`：照 `run_statemachine.py` 的模式（`ALLOWED` 表 + CAS 条件更新 + `StaleTransition`），**不要照 `shop_rma.py`**（那个没有 CAS） | 2d |
| B1-2 | 13 处 `order.status = "..."` 全改走 `transition()`；`ship_batch:4019` 补 guard | 3d |
| B1-3 | `OrderItem` 加行级列：`shipped_qty` / `refunded_qty` / `returned_qty` / `cancelled_qty` / `discount_cents` / `tax_cents`（均默认 0） | 2d |
| B1-4 | 订单状态由行级状态**派生**：全发=`shipped`，部分发=`partially_shipped`，全退=`refunded`，部分退=`partially_refunded` | 3d |
| B1-5 | 更新 `test_shop_i18n.py:155` 的标签契约 + 20 语种文案 | 1d |
| B1-6 | 状态机测试（照 Run 版 `test_statemachine.py`，含非法跃迁与并发 CAS） | 1d |

### 3.3 关键约定

- **行级列必须有默认值**，存量订单不回填——`shipped_qty=0` 对已发货的历史订单是「未知」而非「未发」。B1-4 的派生逻辑要能容忍这批数据，或用一次性迁移把历史 `shipped` 订单的 `shipped_qty` 补成 `qty`。**二选一并写进迁移注释**，不要留给运行时猜。
- `Order` 无乐观锁列。B1-1 的 CAS 用 `WHERE status == from_status` 即可（与 Run 一致），**不要引入 `version` 列**——那会影响所有既有写路径。
- **加状态值必须同步状态集合**（实施 B1-4 时踩过，记在这里给 B2）。除了 11 处 `order.status = "..."` 直赋，全库还有 **11 处 `status in ("paid", "shipped", "delivered")` 白名单**，分布在 5 个文件：退款守卫 ×4、发货守卫 ×2、营收/体检聚合 ×5。B1-4 加 `partially_refunded` 时只改了写入侧、没改白名单，后果是：订单一旦部分退款，**后续退款与 RMA 审批全被 409 挡死**，Stripe 侧的第二次部分退款**不再记账**（钱退了、账没记），该订单还会从营收聚合里**整笔消失**。现已收敛到 `order_statemachine` 的 `PAID_STATUSES` / `REFUNDABLE_STATUSES` / `SHIPPABLE_STATUSES`，并由 `test_order_statemachine.py` 里的集合契约 + 全库扫描测试锁死。B2 写入 `partially_shipped` 前先确认它在这三个集合里的归类。

---

## 4. B2 · 部分发货（10 人日）

### 4.1 结构性阻塞（实测）

**`Shipment.order_id` 是 `unique=True`**（`models.py:940`），一单一发货记录由 DB 约束锁死。`ship_batch` 遇到已有 shipment 时是**覆写** carrier/tracking（`shop_erp/api.py:4015-4018`），不是新建第二条。

`ErpFulfillmentItem`（`erp_models.py:732`）是**一行一订单**（有 `order_id`，无 `order_item_id`、无 `qty`），也表达不了行级发货。`ShipIn.tracking` 的键是 `order_id`（`:3957`）。`ship_batch:3998-4027` 加载订单**全部** OrderItem 并扣**每行全部 qty**，无子集选择参数。

> `batch.status` 那个 `"partial"`（`:4029`）是**批次级**的（批内有 item 没发），不是订单级部分发货，且实际不可达——`items` 已按 `pending/printed` 预筛，循环里全置 `shipped`。

### 4.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B2-1 | 新建 `ShipmentItem` 表（`shipment_id` / `order_item_id` / `qty`）；`Shipment.order_id` **去掉 unique 约束**改普通索引 | 2d |
| B2-2 | `ShipIn` 改为 `{order_id: {tracking_no, items: [{order_item_id, qty}]}}`，兼容旧形状（缺 `items` 即整单） | 2d |
| B2-3 | `ship_batch` 支持行级子集：只扣所选行的 qty，回写 `OrderItem.shipped_qty` | 3d |
| B2-4 | `ErpFulfillmentItem` 加 `order_item_id` / `qty`（可空，空=整单，兼容存量） | 1d |
| B2-5 | 测试：部分发货→`partially_shipped`；补发剩余→`shipped`；超发被拒 | 2d |

### 4.3 关键约定

- **去 unique 约束的迁移必须可 downgrade**，且 downgrade 前检查是否已存在一单多发货记录（有则拒绝降级，不静默丢数据）。
- `ship_batch` 的单事务语义（service 会话 + `FOR UPDATE` + `atomic_adjust_stock`）**不能破**。一期专门改成单事务是为消除「已发货未扣库存」的半成品（`test_ship_rolls_back_on_failure`）。行级化只改扣减范围，不改事务边界。

---

## 5. B3 · 部分退款的分摊正确性（10 人日）

### 5.1 现状（实测）

**部分退款的钱已经能退对**，缺的是**分摊依据**：

- 折扣分摊是**内存临时计算**：`_stripe_items_with_discount`（`shop_order/api.py:405-426`）按行比例摊折扣并用 `divmod(cut, q)` 按件铺平，算完扔掉——**只有订单级 `discount_cents` 落库**，`OrderItem` 无 `discount_cents` 列。
- 税同样只有订单级（`tax_cents`/`duty_cents`/`tax_rate_bps`/`incoterm`）。
- 部分退款**不回补任何库存**（`routes_platform.py:1535` 提前 return）；已发货订单退款也不回补。
- 全库**唯一**的按行按量回补是 RMA 的 `_restock_return_items`（`routes_platform.py:865-881`），且**不动 `reserved_stock`**。
- 资金链路有**两套舍入约定**：`shop_settlement.py:67-71` 用 `round()`（银行家舍入），`shop_tax.py:30-34` 用 `_round_div` 半值进位。

### 5.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B3-1 | 下单时把 `_stripe_items_with_discount` 的分摊结果**落库**到 `OrderItem.discount_cents`；同理按行摊 `tax_cents` | 3d |
| B3-2 | 统一舍入：全链路改用 `_round_div` 半值进位，`shop_settlement` 的 `round()` 一并换 | 1d |
| B3-3 | 部分退款按行推导：退款额 = Σ(行净额 + 行税额)；对应回补 `OrderItem.refunded_qty` 与库存 | 3d |
| B3-4 | 修 B0-5：`suggested_refund_cents` 改用行净额 | 1d |
| B3-5 | 资损测试：折扣订单部分退、含税订单部分退、多次部分退累计不超退、并发部分退 | 2d |
| **B3-6** | 🔴 **含税报价订单重复退税**（`decisions/refund-tax.md` §4 差距 1，实测正在漏钱）：`_goods_share_of_tax` 加 `tax_included_in_price` 分支返回 0 + 三条回归 | 1d |
| B3-7 | `Order.refunded_tax_cents` 落库 + `scripts/refund_tax_ledger.py` 只读台账（退税额按目的国汇总供销项冲减，顺带统计 duty 敞口） | 2d |

> **B3-6 / B3-7 已交付**（2026-08-14）：修复 + 迁移 `0086` + `shop_tax.creditable_tax_cents` + 退税台账脚本，回归见 `test_refund_money_safety.py` 与 `test_shop_tax.py`。落地细节记在 `decisions/refund-tax.md` §5。

### 5.3 ⚠️ 分摊不能「简单按比例」

`dev/commerce.md` §4.2 的警告是对的，实测确认了三处不能等比例：

1. **折扣**：`_stripe_items_with_discount` 的余数**全部甩给最后一行**（`:417` `cut = remaining if i == len(rows)-1`）。退这一行和退别的行，能退的折扣份额不同。**必须用落库的实际分摊值，不能重算。**
2. **税**：含税/不含税是两个公式（`base*r/(BPS+r)` vs `base*r/BPS`），且 duty 基数排除运费而 VAT 基数包含。按比例摊税会在 de minimis 边界上错。
3. **运费**：`suggested_refund_cents` 明确不退运费。部分退时运费**一分不退**还是**按比例退**是业务决策——**本计划定为不退**（与现状一致），在 B3-3 里显式写死并注释，不留给调用方传参。

### 5.4 退税口径已定案（2026-08-14）

**退货退税**，参照各大平台（Amazon / eBay / Shopify / Etsy / Stripe Tax）的通行做法。完整决策见 **`docs/phase2/decisions/refund-tax.md`（B-TAX1）**，此处只列对实施有约束的五条不变量：

1. **税跟货走**——退哪一行退哪一行**落库的**分摊税额，不按订单级等比例重算。
2. **含税报价不二次退税**——`price_includes_tax=True` 时行净额本身已含税，退款额就是行净额。**这条现网没做到，是 B3-6。**
3. **运费与运费税不退**（承 §5.3 第 3 条）。
4. **没代收就无从退**——DDU 行级税额恒 0。
5. **代收税不进商家结算**——分账冲回只用行净额。

> 「退税等于平台自掏腰包」的顾虑不成立：货退了成交额下降，销项税本就应冲减。但**前提是账上有退税记录**——现在没有（B3-7）。这是 B0-1 的镜像缺陷：B0-1 是价内税没从结算里扣，这次是退出去的税没从销项里冲。

---

## 6. B4 · 价税展示合规（8 人日）

### 6.1 现状（实测）

- `TaxRule.price_includes_tax`（`models.py:1104`）存在且**正确驱动算术**（`shop_tax.py:128-132`、`:66-69`），但**零展示代码读它**。
- `resolve_product_pricing`（`shop_common.py:442-503`）是唯一的展示价函数，完全税盲：只做 `ProductZonePrice` 覆盖 → FX 折算 → 基础价。
- 商品 JSON（`shop_catalog/api.py:226-274`）**没有承载含税/不含税/税率/标签的字段**。
- 前端直接渲染 `price_cents`（`ui.tsx:151`、`shop.tsx:219`），JSON-LD 也用它（`seo/schema.ts:22`）。
- `TaxRule` 无州/省粒度（唯一约束 `(tenant_id, country)`），**US 目的地销售税表达不了**。

### 6.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B4-1 | `resolve_product_pricing` 接受 `country`，加载 `TaxRule`，产出 `{net_cents, gross_cents, tax_rate_bps, display_mode}` | 3d |
| B4-2 | 商品 JSON 契约扩展（**按 `dev/commerce.md` §6.1，务必在前端 `pick()` 里登记新 key**）；JSON-LD 用 gross | 1d |
| B4-3 | 前端 `PriceTag` 按 `display_mode` 渲染 + "incl. VAT" 标签，20 语种文案 | 2d |
| B4-4 | 展示价测试：EU 含税、US 不含税、JP 含税、无规则回落 | 2d |

### 6.3 关键约定

- **展示引擎，不是税率计算。** 税率计算已经对了（`test_shop_tax.py` 19 条单测覆盖含税倒推、de minimis 边界、半值进位）。B4 只做「拿哪个数给用户看」。
- **US 州级税不在批次 B 范围。** 改 `(tenant_id, country)` 唯一约束会影响所有既有查询，且 US 是结算时加税、展示不受影响。记录，留批次 E。
- FX 是**每请求实时查**（`shop_common.py:473`），从不快照。含税展示价在折算币种下**事后不可复现**——B4 依赖 B5 先落地。

---

## 7. B5 · 汇率锁定（5 人日）

### 7.1 现状（实测）

- `FxRate`（`models.py:870-877`）：`currency` 是主键，**全局一行一币种，非租户隔离，无生效期历史，`Float` 类型**。更新即覆盖，旧汇率销毁（`shop_automation.py:177-180`）。
- `_load_fx_rates` 全库**只有一个调用点**（`shop_common.py:473`），在商品展示路径里，每请求重查。
- **`Order` 没有任何汇率列**。26 个列里有 `currency`，但无 `fx_rate` / `amount_usd_cents`。
- 结算（`shop_settlement.py`）跨币种直接加总 `amount_cents`，只按行带一个 `currency` 标签。

### 7.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B5-1 | `Order` 加 `fx_rate_to_usd`（Float）+ `base_amount_usd_cents`（Integer），下单时快照 | 2d |
| B5-2 | 新建 `fx_rate_history`（生效期历史），保留旧值供对账回溯 | 2d |
| B5-3 | 结算按快照汇率折算，跨币种加总前统一到 USD | 1d |

> **B5 已交付**（2026-08-14，迁移 `0087`）。三处与计划的偏差，都是实施时才暴露的：
>
> 1. **`balance_cents` 的口径没改。** 计划说「跨币种加总前统一到 USD」，但那会直接改变商家看到的可提现金额——B0-1 的教训是这种切换不能静默做。改为**把真相加出来而不是改出来**：`currencies` 逐币种明细 + `mixed_currency` 标记 + `balance_usd_cents`（任一流水缺快照即为 `None`，不拿当前汇率凑数）。真要切换口径，先通知商家再改。
> 2. **台账折算用订单快照汇率，不是记账当刻的。** 入账在支付时、冲回在退款时，两头各取当前汇率就永远冲不平。
> 3. **写历史的代码在 `app/platform_services/shop_fx.py`，不在 `shop_common`。** 第一版写在后者，被 `test_db_boundaries` 拦下——`fx_rate_history` 属 CATALOG 域，而 `shop_common` 的跨库引用是**只减不增**的燃尽清单。加白名单能让测试变绿，但那是把债越背越多。已补 `test_history_writer_lives_on_the_platform_side` 钉住这一点。

⚠️ `FxRate.rate_to_usd` 是 `Float`。资金计算用浮点会累积误差——**`base_amount_usd_cents` 必须是整数分**，折算后立即取整落库，不要让浮点在链路里继续传递。

---

## 8. B6 · 平台管理端支付通道配置（多通道 + 密钥 UI 录入，13 人日）

> **2026-08-12 产品决策**：支付通道由**平台管理端**（`/admin/`，`webfront/apps/console`）配置，**不做商户自助接入**。批次 B **不实现 Adyen/PayPal 具体通道**——要做的是把 `PaymentProvider` 的选路与配置打通，让通道变成**接一个加一个**的增量。
>
> **这个决策的最大价值是它没有引入任何东西**：钱仍进平台账户，`shop_settlement.py` 的分账、`payout_gateway.py` 的出金、`commission_rate_bps` 的抽成**全部原样不动**；平台不托管商户密钥，因此不需要新建加密基建。对比商户自助接入的方案，省掉的不只是工时，是一整套反向资金流程。

### 8.1 现状（实测）

**接口就绪度比预期高**：`PaymentProvider` 六个方法都有安全桩，`create_checkout` 签名里**已经有 `country=` 和 `method=`**（当前无人传、Stripe 实现也不用），`ProcessedWebhookEvent` 主键 `(provider, event_id)` **已经是多 provider 的**，`/waffo-webhook` 提供了第二个 provider 的路由先例。

**但选路完全没有**：

- 字面量 `"stripe"` 硬编码在**全部 7 个调用点**。无租户级、无国家级配置。
- 唯一的选路是**按商品**的两值开关 `product.payment_provider`（`String(16)`，默认 `waffo`），非 stripe 值会掉进**硬编码的 Waffo 分支**（`shop_order/api.py:816-837`），那条分支根本不走 `PaymentProvider`。**给它填 `"adyen"` 会直接走错分支。**
- `Order` **没有 `payment_provider` 列**，只有 `stripe_session_id` / `waffo_session_id` / `waffo_order_id`。
- 退款硬检查 `pay_id.startswith("pi_")`（`routes_platform.py:1517`），PayPal/Adyen 的支付引用会被 400 拒掉。
- `verify_webhook` 返回 **provider 原生 shape**，handler 直接读 `obj.get("payment_intent")` 等 Stripe 字段。**没有 normalizer。**
- `supported_methods(country)` **零生产调用方**，前台也没有支付方式选择——下单后直接 `window.location.assign(checkout_url)` 跳托管页。

### 8.2 密钥在 UI 里录入 → 必须先建加密保管（产品决策 2026-08-12）

**目标**：管理员在 `/admin/` 粘贴通道密钥，**免重新部署即可加通道**。

这与 `ErpChannelConnection` 的「密钥不落普通业务表」纪律冲突，是**有意识地为运维便利让渡一部分安全边界**，因此必须把让渡的部分补回来——密文入库、明文永不出库。

#### 先认清它换来了什么、没换来什么

加密**不消除根密钥**：`N` 个通道密钥散在 env → `1` 个主密钥在 env。换来的是：

- 加通道不用改代码、不用重新部署
- 主密钥可独立于通道密钥轮换
- 密钥不再出现在部署清单、CI 变量、容器 env 里（那些地方更容易泄露）

**没换来**：拿到主密钥 + 数据库 = 拿到全部通道密钥。所以主密钥的保管等级要高于任何单个通道密钥。

#### 设计

新建 `backend/app/security/secret_box.py`：

```python
class SecretBox:
    """对称加密的密钥保管。主密钥来自 env SECRET_ENCRYPTION_KEYS
    （逗号分隔；第一个用于加密，其余仅用于解密 → 支持轮换）。"""
    def encrypt(self, plaintext: str) -> str: ...   # "v1:<fernet token>"
    def decrypt(self, ciphertext: str) -> str: ...
    def mask(self, plaintext: str) -> str: ...      # "sk_live_••••4242"
```

用 `cryptography` 的 `MultiFernet` 做轮换（新密钥在前，旧密钥仍可解密）。**`cryptography==45.0.6` 已在 `backend/requirements.txt:10`，无需新增依赖**；只需加一个配置项 `SECRET_ENCRYPTION_KEYS`（`app/config.py` 现无任何加密类配置）。

| 规则 | 说明 |
|---|---|
| **主密钥未配置时拒绝存储** | 不是降级存明文。管理端显示「未配置加密主密钥」并禁用录入 |
| **明文永不出库** | 读接口只回 `secret_masked`（`sk_live_••••4242`）与 `key_version`。**没有任何 API 能读回明文** |
| **每次读写记审计** | 复用 `record_audit`；解密取用也记，出事能查谁在什么时候用了哪个通道 |
| **env 兜底** | DB 无密文时回落既有 env 变量（`STRIPE_SHOP_KEY` 等）。现网行为不变，且给存量通道一条不迁移也能跑的路 |
| **生产启动自检** | 存在启用通道但主密钥缺失 → 启动即失败，不要等到第一笔订单 |

#### 对 `get_payment_provider` 的影响

`available()` 现在读 `settings.STRIPE_SHOP_KEY`（同步、无 DB）。密钥入库后必须能读到 DB，因此工厂签名改为：

```python
await get_payment_provider(db, name)      # 加载通道配置 + 解密密钥
```

**不做缓存。** 每次结算多一条按主键的 SELECT，相对 Stripe 的网络往返可以忽略；而缓存会引入跨进程（api / scheduler / shop_erp 三个进程）失效问题——「改了配置为什么没生效」这类 bug 的排查成本远高于那条 SELECT。真需要时再按压测结果加。

### 8.3 任务

| ID | 内容 | 预估 |
|---|---|---|
| B6-1 | `PaymentProvider` 加 `normalize_webhook_event(raw) -> dict`，产出规范事件 `{kind, order_ref, payment_ref, amount_cents, ...}`；Stripe 实现之 | 2d |
| B6-2 | `Order` 加 `payment_provider` + `payment_ref` 列；`_execute_order_refund` 去掉 `pi_` 硬检查改按 provider 路由 | 2d |
| B6-3 | **`SecretBox` 加密保管**：`MultiFernet` 轮换 + 掩码 + 主密钥缺失时拒绝存储 + 生产启动自检 | 2d |
| B6-4 | 新建 `payment_channels` 表（`provider` 唯一 / `enabled` / `countries` / `currencies` / `priority` / `display_name` / `secret_ciphertext` / `secret_masked` / `key_version` / `capabilities` / `last_error`）+ 管理端 CRUD（写入即加密、**读取永不回显明文**、读写记审计） | 2d |
| B6-5 | 选路：工厂改 `await get_payment_provider(db, name)`，按「订单已有 provider → 按国家匹配启用通道 → 默认通道」三级回落；7 处硬编码全改；env 兜底 | 2d |
| B6-6 | 管理端页面：通道列表 / 启停 / 国家币种路由 / 密钥录入（掩码回显）/ 连通性自测按钮 | 2d |
| B6-7 | 主密钥轮换脚本 + 测试（加密往返、轮换后旧密文仍可解、掩码不泄露、主密钥缺失拒绝存储、明文不出 API、审计落库） | 1d |

> **B6-5 / B6-6 / B6-7 已交付**（2026-08-14）：
>
> 1. 工厂改为 `await get_payment_provider(db, name, country=, currency=)`；`instantiate_provider` 只做注册表查找。下单走国家选路，退款/继续支付/超时预检按订单已绑通道加载密钥，**停用也不换家**。`product.payment_provider == "waffo"` 仍是数字商品白名单，其余走 `PaymentProvider`。
> 2. `POST /v1/platform/payment-channels/{provider}/probe` + Console `/payments` 页（列表/启停/密钥录入/自测）。明文永不出 API。
> 3. `scripts/rotate_channel_secrets.py`（默认 dry-run，`--apply` 落盘）；`SecretBox.reencrypt` 把密文滚到新钥。

### 8.4 关键约定

- **选路必须有兜底。** 三级回落的最后一级是「默认通道」，且**任一级都不能返回未配置的通道**——`available()=False` 的通道要在选路阶段就被跳过，而不是等到 `create_checkout` 才失败。现有行为是下单直接 502，商户会以为是自己的问题。
- **`product.payment_provider` 的两值分支必须先拆。** 它是 `String(16)`、默认 `waffo`，非 `stripe` 值会掉进硬编码的 Waffo 分支（`shop_order/api.py:816-837`），那条分支根本不走 `PaymentProvider`。**加通道前先把这里改成「waffo 是一个 provider 实现」或显式白名单**，否则填个新通道名会静默走错分支。
- **`supported_methods` 的前台打通不在批次 B。** 需新建 `GET /payment-methods?country=` + 前台选择 UI，是完整一条产品链路。批次 B 只保证接口返回正确列表，**前台仍走托管收银台**。留批次 E。
- 商务资质（T-BIZ1）周期 4–8 周。**接口先行**，通道未获批时 `enabled=false`，不阻塞开发。
- 新增通道时 `_registry()` 的 `if not _PROVIDERS` **只填充一次**，必须在同一个 block 内一起加，漏加会被永久遮蔽。

---

## 9. B7 · 逆向 RMA 质检入库（6 人日）

### 9.1 现状（实测）

- `ReturnRequest.items` 是 **JSON 快照**（`models.py:1149`），不是子表。无每行退款额、无每行处置、无每行状态。
- `restock` 是**整单布尔**（`:1151`），非按行。
- **完全没有质检模型**：无实收数量、无品相/等级、无处置方式（转售/报废/翻新）、无质检人、无照片。`receive_return`（`routes_platform.py:849-881`）直接按**申请数量**回补库存。
- `BUYER_TRANSITIONS`（`shop_rma.py:34`）**声明了但全库无人引用**——买家/管理员权限只靠路由鉴权区分。

### 9.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B7-1 | 新建 `return_request_items` 子表（`return_request_id` / `order_item_id` / `requested_qty` / `received_qty` / `condition` / `disposition` / `refund_cents`），迁移时从 JSON 回填 | 2d |
| B7-2 | 质检入库：按行录实收数量与品相，只回补 `disposition=resell` 的量 | 2d |
| B7-3 | ~~`_restock_return_items` 补 `reserved_stock` 处理~~ **本条作废，见表后** | 0d |
| B7-4 | 测试：实收少于申请、部分转售部分报废、质检拒收 | 1d |

> `ReturnRequest.items` JSON **保留不删**——它是申请时的快照，子表是流程状态，职责不同。

> **B7 已交付**（2026-08-14，迁移 `0088`）。两处偏差：
>
> 1. 🔴 **B7-3 作废，照它改会开一个资损口。** 计划说 `_restock_return_items` 要补 `reserved_stock` 处理。实测：退货的货**已经出过库**，下单时占的预留在发货时由 `fulfill_out`（`services/shop_erp/stock_ops.py:117-149`）释放过了——那里 `reserved_stock -= qty`，且只对预留未覆盖的部分扣 `stock`。退货回补时再减一次，预留会被扣成负数，后续下单的可售量随之算多。代码里原本就有一段注释讲清了这件事，是计划漏读了它。已加 `test_restock_never_touches_reserved_stock` 钉住——**勘误文字挡不住下一个照计划办事的人，测试可以**。
> 2. **退款按实收封顶**（计划未列，本次一并做）。退款发生在 `received` 之后，此刻已知实收几件；仍按申请量退，质检就是白做的：买家申请退 3 件、只寄回 1 件，平台赔另外两件的货款。有质检数据才封顶（按件数比例，税与货款同比缩放以保持拆分自洽），没有的（旧单据、未录质检）行为不变。**「没质检」与「质检了但一件没收到」必须分开**——用 `received_qty` 全为 0 判断会把两者混成一个，旧单据的退款会全部变成 0，判据取的是 `disposition` 有没有被填过。

---

## 10. 🪝 Agent 钩子（批次 B 的 Definition of Done，11 人日）

batch0-plan §9 要求批次 B 顺手留下「订单/库存/价格变更发领域事件」。**实测后这条比文档描述的贵得多**，必须单列任务。

### 10.1 现状（实测）

- **有两套互不相通的事件系统**：ERP outbox（`enqueue_event` → `erp_outbox_events` → Redis pub/sub `erp:events:{tenant}`）和 Run bus（`build_run_event` → Kafka/Redis stream）。信封、配置开关、消费者、序列化全不共享。`settings.EVENT_BUS` **对 ERP outbox 完全无效**。
- **订单事件只有两个**：`order.created`、`order.paid`。取消/发货/妥投/退款/争议**全部静默**。
- **前台库存变更完全不发事件**：`shop_order/api.py` 的 4 处裸 SQL（下单扣减 `:718`、回滚 `:704`、`_restock_order` `:875`、`_rededuct_stock` `:891`）都绕过 `atomic_adjust_stock`，不写 `ErpStockMovement` 也不发 `inventory.adjusted`。
- **价格变更零事件**：9 处价格写入（`shop_erp/api.py:1222/1335/1497`、`agent_runtime.py:175/365/382`、`routes_platform_ops.py:284` 等）全部静默。
- **`erp:events:*` 零订阅者**——全库唯一出现该字符串的地方就是发布方自己。今天是 fire-and-forget 打进虚空。
- **outbox 无 DLQ**：`attempts >= max_attempts`（默认 12）后行停止被选中，`status="failed"` 永久滞留，无告警无重投端点。
- **`publish_pending_events` 零测试**：退避公式、陈旧锁回收、Redis 发布、重试耗尽全部无覆盖。

### 10.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| B8-1 | **决策并记录**：新领域事件走 ERP outbox 还是 Run bus。建议 **ERP outbox**（事务性、已有幂等与退避），但需补信封字段 | 1d |
| B8-2 | 信封补 `ts` / `schema_version` / `trace_id`（现 ERP 信封三者皆无） | 1d |
| B8-3 | 订单事件：`order.cancelled` / `shipped` / `delivered` / `refunded`（区分全额/部分）/ `disputed` | 2d |
| B8-4 | 库存事件：前台 4 处裸 SQL 收敛走 `atomic_adjust_stock` | 3d |
| B8-5 | 价格事件：`price.changed`，9 处写入点覆盖 | 2d |
| B8-6 | outbox DLQ + 管理端重投端点；`publish_pending_events` 补测试 | 2d |

> **B8 已交付**（2026-08-14，迁移 `0089`）。四处与计划不同：
>
> 1. 🔴 **B8-4 无需再做——§10.1 的实测结论已过期。** 计划说「前台库存变更完全不发事件」，实测 `_enqueue_order_stock_events_after_commit`（`services/shop_order/api.py:2261`）已在 5 处调用，`inventory.adjusted` 照发，`ErpStockMovement` 也在订单事务内写。这是计划里标为 3 人日、风险最高（「改错会双重扣减」）的一项，实际不用动。
> 2. **B8-1 的决策要补一条计划没考虑的约束**：outbox 表属 CATALOG 库、订单属 ORDER 库，而事务性 outbox 要求事件与业务改动**同事务**——跨库做不到。沿用既有做法（提交后经独立 CATALOG 会话补写），代价是「提交成功但补写前进程死掉」会丢事件。事件是尽力而为，业务数据不受影响。要真正的一致性，得给 ORDER 库单开一张 outbox 表——留批次 F 与「两套事件系统合一」一并考虑。
> 3. **订单事件的补写点在 `get_db_for`/`session_for` 的 `finally`**，不是 14 个 `transition()` 调用点。逐点补一行「记得发事件」，漏掉一处就是一类事件永远不发、且不会报错——这一批已经因为同样的散落判据踩过四次。登记在状态机内部（唯一收口），补写在会话出口（必经之路）。
> 4. **改 `dead` 终态必须同步改健康检查。** `ops_health` 原本把 `status == "failed"` 计为 critical；重试耗尽的行改成 `dead` 之后，若不同步加 `outbox_dead`，`outbox_failed` 会归零、告警反而变绿——**事件永久丢失的那一刻，告警恰好熄灭**。这正是本批次的招牌缺陷模式：加一个状态枚举值，散落的判据不报错、只静默做错事。
> 5. **收尾（2026-08-14）：§10.1 的「零订阅者」已关闭。** 第一个消费者落在 `app/packs/commerce/event_signal_feed.py`：轮询 outbox 表（status=published，断点续读）而非订阅 Redis pub/sub——pub/sub 对没在听的消费者是丢失语义，表里的事件已经持久化，白给的 at-least-once 不用是浪费。把 `order.refunded`/`order.cancelled`/`price.changed` 折进三个契约信号（`commerce.order.refunded_cents` 等），供 agent Signals 消费；`EVENT_SIGNAL_FEED_ENABLED`（默认关）门控 main.py 常驻任务。⚠️ 消费口径的坑：`order.refunded` payload 里的 `refunded_cents` 是**订单累计值**（部分退款多条递增），聚合必须按订单取时间最新一条再跨订单求和——按事件求和会把同一笔退款重复计入。

⚠️ **B8-4 有两个选项，成本差很多**：收敛走 `atomic_adjust_stock` 更正确（前台库存变更从此有审计流水），但它涉及 `reserved_stock` 的释放语义（`stock_ops.py:117-149` 对 `fulfill_out` 有专门处理），**改错会双重扣减**。并行补发事件更快但留下两套库存写路径。**建议选收敛**，并把 `test_erp_reliability.py` 的库存原子性测试扩展到前台路径。

---

## 11. 排期与依赖

### 依赖链

```
B0（资损止血，前置）
 └─► B1（状态机 + 行级列）
      ├─► B2（部分发货）    ── 依赖 B1-3 行级列
      ├─► B3（分摊正确性）  ── 依赖 B1-3；B3-4 修 B0-5
      └─► B7（RMA 质检）    ── 依赖 B1-3

B3-6（含税退税口径）──► B4（展示口径与退款口径必须同源，先修退款侧）
B5（汇率锁定）    ──► B4（价税展示，折算币种下的含税价要可复现）
B6（平台端支付通道配置） ── 无依赖，全程可并行；受 T-BIZ1 资质影响但接口先行
B8（领域事件） ── B8-3 依赖 B1（状态收敛后一处发事件）；B8-4/B8-5 无依赖
```

### 周计划

| 周 | 内容 |
|---|---|
| **W1** | B0 全部五项（**本周清零，不得跨周**）· B6-1/B6-2 并行 · B8-1 决策 |
| **W2** | B1-1/B1-2 状态机 · B5 汇率锁定 · B6-3 `SecretBox` |
| **W3** | B1-3/B1-4 行级状态 · **B3-6 含税退税口径（B4 的前置，不得延后）** · B4-1 展示价 · B6-4 通道表与 CRUD |
| **W4** | B2-1/B2-2/B2-3 部分发货 · B4-2/B4-3 · B6-5 选路 · B6-6 管理端页面 · B6-7 轮换与测试 |
| **W5** | B3-1/B3-2/B3-3 分摊 · B8-3 订单事件 |
| **W6** | B3-4/B3-5 · B3-7 退税台账 · B7 RMA 质检 · B8-4 库存事件收敛 |
| **W7** | B8-5/B8-6 · B2-5/B4-4 测试补齐 |
| **W8** | 收口验收 · 存量对账差异报表 · 批次 C 任务级细化 |

### 工作量

| 组 | 人日 |
|---|---|
| B0 资损止血 | 9 |
| B1 状态机与行级状态 | 12 |
| B2 部分发货 | 10 |
| B3 分摊正确性（含 B3-6/B3-7 退税口径，+3） | 13 |
| B4 价税展示 | 8 |
| B5 汇率锁定 | 5 |
| B6 平台端支付通道配置（含密钥加密） | 13 |
| B7 RMA 质检 | 6 |
| B8 领域事件 | 11 |
| 缓冲 | 5 |
| **合计** | **92** |

> 92 人日 / 8 周 = 每周 11.5 人日 → **约 2.3 人并行**。若只有 1.5 人，建议把 B6-6 管理端页面挪到批次 E 与亚太支付一并做（后端接口先行，短期用 env 兜底配置），剩余 87 人日 ≈ 2.2 人——**B0 与 B1 不可压缩**，要压只能压 B6/B7。

---

## 12. 出口验收（全绿才进批次 C）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | 五个资损点全修 | 每项一条资损回归测试；存量对账差异报表归零 |
| 2 | 订单状态机集中且有 CAS | `grep -rn 'order.status = ' backend services` → 只剩状态机内部 |
| 3 | 部分发货可用 | 一单两次发货，状态 `partially_shipped → shipped`；`Shipment` 两条 |
| 4 | 部分退款分摊正确 | 折扣+含税订单退一行，退款额 = 该行净额+行税额；分账冲回口径一致 |
| 4b | 含税订单不重复退税 | `price_includes_tax=True` 的订单退一行，退款额 = 该行含税净额，**不多出一笔 VAT** |
| 4c | 含税订单退整单不退运费 | 退款额 = `total_cents - shipping_fee_cents`（现在被 cap 顶成 `total_cents`） |
| 4d | 退税可追溯 | `order.refunded_tax_cents` 与逐笔退款的税额之和相等；台账脚本能按目的国出应冲减税额 |
| 5 | EU 展示含税 | `price_includes_tax=True` 的国家，商品列表/详情/JSON-LD 均为含税价 |
| 6 | 汇率已锁定 | 下单后改 `FxRate`，订单结算金额不变 |
| 7 | 支付通道可在管理端配置与选路 | **UI 粘贴密钥后无需重新部署即可下单**；停用某通道自动走下一优先级；未配置凭据的通道**不参与选路**（不是下单才 502）；新增通道无需改下单代码 |
| 7b | 密钥不外泄 | 管理端任何响应体都不含 `sk_`/`whsec_` 前缀（有测试断言）；DB 里是密文；主密钥缺失时拒绝存储而非存明文；轮换后旧密文仍可解 |
| 8 | RMA 质检生效 | 实收少于申请时只回补实收量；报废件不回补 |
| 9 | 🪝 领域事件齐全 | 订单/库存/价格三类变更各有事件；outbox 有 DLQ 与重投 |
| 10 | 资损测试全绿 | 超卖/重复扣款/重复退款/部分退款分摊/并发部分退，每条有测试 |

---

## 13. 风险

| 风险 | 缓解 |
|---|---|
| **B0-4 改分账口径会改变历史重算结果** | 上线前先跑存量对账差异报表，确认差异面与金额；必要时只对新订单生效 |
| 🔴 **含税报价订单已按错口径退过货**（B3-6 之前的 EU 退货单每退一行多退约 15.97%） | B3-6 修的是「今后」；存量差额出**只读差异报表**（复用 `settlement_variance_report.py` 形状）量出来再定是否追讨，**不自动生成补收** |
| **B8-4 收敛库存写路径可能双重扣减** | `reserved_stock` 的 `fulfill_out` 释放语义是一期踩坑加固的；改前先读 `stock_ops.py:117-149`，并扩展既有原子性测试到前台路径 |
| **B2 去 `Shipment.order_id` unique 约束不可逆** | 迁移 downgrade 前检查是否已有一单多发货；有则拒绝降级 |
| B1 行级列的存量数据语义模糊 | 二选一（不回填 / 一次性回填）并写进迁移注释，不留给运行时猜 |
| B6 商务资质超期 | 接口先行；通道未获批时 `enabled=false`，选路自动跳过 |
| 🔴 **主密钥泄露 = 全部通道密钥泄露** | 主密钥保管等级必须高于任何单个通道密钥：不进 CI 变量、不进镜像、不进日志；生产用 KMS/Vault 注入而非明文 env；B6-7 的轮换脚本要能定期演练 |
| 🔴 **明文密钥从 API 泄回** | 读接口只回 `secret_masked`；**加一条测试断言任何管理端响应体都不含 `sk_`/`whsec_` 前缀**，而不是靠 code review 保证 |
| 主密钥缺失时静默降级存明文 | `SecretBox` 在主密钥未配置时**拒绝存储并报错**；生产启动自检（有启用通道但无主密钥 → 启动失败） |
| 解密失败导致全站不能下单 | 单个通道解密失败只把该通道置 `last_error` + 选路跳过，不抛到下单主路径 |
| 状态机改造触发 20 语种文案返工 | B1-5 单列任务，`test_shop_i18n.py` 的标签契约测试会拦住漏译 |
| **与并行引擎线（批次 F）冲突** | 见 §14 |

---

## 14. 与并行引擎线的边界

现工作树中已存在批次 F 的在建代码（`backend/app/engine/{env,eval,graph,harness,loop,rsi}/` 等），而 batch0-plan §8 将这些明确顺延至批次 F。两条线并行推进**已经产生过一次实际冲突**：`EvalCase` 的 `decision_id` 同时声明 `index=True` 与同名显式 `Index(...)`，重名索引导致整套测试无法收集。

**批次 B 开工前必须约定**：

| 文件 | 归属 |
|---|---|
| `backend/app/domain/models.py` | **共享热点**。改动前声明改哪个类；禁止同时改同一个类 |
| `backend/alembic/versions/` | 迁移号先声明再占用，避免同号 |
| `backend/app/engine/**`、`backend/tests/test_engine_*.py` | 引擎线独占，批次 B 不动 |
| `services/shop_order/**`、`services/shop_erp/**`、`backend/app/platform_services/shop_*` | 批次 B 独占 |

**每次改 `models.py` 后跑一次测试收集**（`pytest --co -q`）——重名索引/重复表名这类冲突只有收集期才暴露。

---

## 15. 明确不做（顺延）

| 项 | 顺延到 | 理由 |
|---|---|---|
| 拆单 / 合单 | 批次 D | 零基础（无 `parent_order_id`，全库 grep 0 命中），且与「多店铺多站点」的作用域改造强相关，一并做更省 |
| 改址 / 改品 / 补发 | 批次 D | 同上；`Order.address` 目前只在创建时写一次，`OrderItem` 创建后除 `tenant_id` 外从不更新 |
| US 州级销售税 | 批次 E | `TaxRule` 唯一约束 `(tenant_id, country)` 改含州影响所有既有查询；且 US 是结算时加税，不影响展示合规 |
| `supported_methods` 前台打通 | 批次 E | 需新建方法查询端点 + 前台选择 UI，与亚太本地支付一并做 |
| 两套事件系统合一 | 批次 F | 属引擎架构决策，批次 B 只在 ERP outbox 上补事件 |
| 关税（duty）退还 | 待 B3-7 量出敞口 | 收回依赖 drawback，链路远长于 VAT；先确认是不是纸面问题（B-TAX1 §4 差距 4） |
| EU 撤回权的去程运费退还 | 批次 D | 是退货政策问题不是税问题，需先有「无理由撤回」单据类型（B-TAX1 §4 差距 5） |
| 贷记单编号 / 税务系统对接 | 批次 E | 属申报链路；B3-7 先把退税数据攒下来 |

🔴 批次 B 若发现契约表达不了某类东西，**记录，不改**（batch0-plan §8）。
