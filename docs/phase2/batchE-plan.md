# 二期批次 E · 客户渠道与亚太（任务级实施计划）

日期：2026-08-15
周期：**8 周**
上游：`docs/phase2/plan.md` §5.2 · `docs/phase2/dev/commerce.md` §4.5

## 0. 现状（实测）

| 领域 | 现状 | E 要补的缺口 |
|---|---|---|
| 通知 | `shop_mail.py` 有邮件能力，站内通知有限 | 多通道：LINE/KakaoTalk/WhatsApp + 偏好中心 |
| 客户 | `CrmContact` 有基础客户档案；无分层/积分/储值/订阅 | 会员主档、tier、points、store credit、订阅复购 |
| B2B | `ProductZonePrice` 有分区价；无报价单/MOQ/账期 | 阶梯价、报价、MOQ、账期 |
| 支付 | `PaymentProvider` 已抽象，Stripe/Waffo；通道配置可热加载 | 亚太支付与 COD 前置状态 |
| 税务 | `TaxRule` 国家级，US/JP 部分逻辑 | JP JCT、AU GST、SG GST、KR VAT、MY SST |
| 物流 | `CarrierAdapter` 抽象；国内仓/海外仓 | JP/SG/KR/MY/IN 承运商适配 |

## 1. 准入判据

E 的主题是「**欧美之外的市场能真实成交、触达与服务**」。

优先级：

| 类 | 判据 | 任务 |
|---|---|---|
| 触达 | 没有本地渠道，营销/客服在亚太等于零 | E1 |
| 复购 | 会员与订阅决定 LTV | E2 |
| B2B | 中大客户能不能搬进来 | E3 |
| 成交 | 亚太支付/税务/物流 | E4 |

## 2. 任务分解

### E1 · 通知中心多通道

| ID | 内容 |
|---|---|
| E1-1 | `notification_providers` + `notification_preferences` + `notification_messages` |
| E1-2 | 通道抽象：email / in_app / line / kakaotalk / whatsapp |
| E1-3 | 发送幂等、失败重试、死信 |
| E1-4 | 测试：渠道偏好、幂等、重试 |

### E2 · 客户与会员

| ID | 内容 |
|---|---|
| E2-1 | `customer_profiles` 主档与 tier |
| E2-2 | `customer_points_ledgers` + `customer_store_credits` |
| E2-3 | 订阅复购：`customer_subscriptions` |
| E2-4 | 测试：积分流水、储值、订阅状态 |

### E3 · B2B 批发

| ID | 内容 |
|---|---|
| E3-1 | `b2b_price_tiers` / `b2b_quote_requests` / `b2b_quote_lines` |
| E3-2 | MOQ、账期、阶梯价 |
| E3-3 | 测试：阶梯价、报价审批、账期校验 |

### E4 · 亚太支付/税务/物流与 COD

| ID | 内容 |
|---|---|
| E4-1 | 支付方式注册表：alipay/wechat/paypay/konbini/kakaopay/paynow/grabpay/upi/cod |
| E4-2 | `PaymentProvider` 扩展与 COD 状态占位 |
| E4-3 | 税务规则：JP/AU/SG/KR/MY 字段与边界 |
| E4-4 | 物流承运商适配器骨架 |
| E4-5 | 测试：支付方式、税率边界、承运商路由 |

## 2.5 一键配置接口（Frontend / Agent）

前端和 Agent 不需要分别调用 E1-E4 的多个管理接口，统一使用：

- `GET /v1/erp/apac/setup/schema`：返回版本化字段、枚举、secret 字段和幂等语义。
- `POST /v1/erp/apac/setup`：提交同一份 JSON 配置；`mode=preview` 只校验并返回计划，`mode=apply` 执行配置。

请求使用 `request_id` 作为调用方幂等标识。各资源采用租户内 upsert，重复提交不会重复创建 provider、偏好、会员档案、价阶、支付方式、税规或承运商路由。通知 provider 的 `secret` 只接受 HTTPS 请求中的明文，服务端使用 `SecretBox` 加密后保存，响应永不回传。

```json
{
  "mode": "apply",
  "request_id": "apac-store-sg-v1",
  "providers": [{"code": "line-main", "channel": "line"}],
  "preferences": [{"user_id": "u1", "channel": "line"}],
  "customer_profiles": [{"contact_id": "c1", "tier": "silver"}],
  "price_tiers": [{"product_id": "p1", "min_qty": 10, "unit_price_cents": 900}],
  "payment_methods": [{"code": "paynow", "countries": ["SG"]}],
  "tax_rules": [{"country": "SG", "regime": "sg_gst", "rate_bps": 900}],
  "carrier_routes": [{"country": "SG", "carrier_code": "ninja"}]
}
```

跨 SUPPORT/CATALOG/ORDER 三个逻辑库无法使用单一数据库事务，因此 apply 返回每个 section 的计数和错误；Agent 应在收到错误后按 `request_id` 重试，已经成功的 section 会幂等 upsert。

## 3. 🪝 Agent 钩子

- 通知/会员/B2B 的写入均发领域事件；agent 后续做召回、报价与触达时直接消费。
- 支付方式与税率必须程序化可配置，不能只写 UI。

## 4. 出口验收

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | 多通道通知 | 同一通知可按用户偏好发到 LINE/WhatsApp 等 |
| 2 | 会员积分/储值 | 流水不可变，余额与流水一致 |
| 3 | 订阅复购 | 订阅状态机合法迁移 |
| 4 | B2B 报价 | 阶梯价与 MOQ 生效，报价审批 |
| 5 | 亚太支付/税务/物流 | 支付方式注册、税率边界、承运商路由测试 |
| 6 | 边界 | `test_db_boundaries.py` 绿；新表在 `db_bindings` + RLS |

## 5. 明确不做（顺延）

| 项 | 去向 | 理由 |
|---|---|---|
| 完整本地支付网关对接 | 接一个加一个 | 先注册通道与接口 |
| 完整 COD 资金链路 | 后续批次 | 先留状态与校验 |
| 多语言通知模板全量 | 随运营补充 | 接口先行 |

## 6. 批次 E 严格收口（补验收，2026-08-17）

批次 E 代码已随 `ec75148`（及迁移 `0105`-`0108`、`backend/tests/test_apac_market.py`、
`app/domain/e1_notifications.py` / `e2_customers.py` / `e3_b2b.py` / `e4_apac.py`、
`services/shop_erp/apac_market.py` / `apac_market_api.py`）合入 `main`，但 §4 出口验
收表此前从未逐项执行过。本节是本次的书面收口记录，只读代码 + 实测，未修改任何
业务代码。

### 6.1 §4 逐项结论

| # | 验收项 | 结论 | 依据 |
|---|---|---|---|
| 1 | 多通道通知 | **通过（原不通过，已修复，见 6.2 更新）** | 首次核验时：单通道（如仅启用 line）路径通过；同一用户**同时启用 ≥2 个通道**（如 line + whatsapp）时，`enqueue_notification` 在 `db.flush()` 抛 `sqlite3.IntegrityError`。收口当天已修复并回归验证，见 6.2 |
| 2 | 会员积分/储值 | 通过 | `test_points_and_store_credit_ledgers` 通过；流水不可变（`CustomerPointsLedger`/`CustomerStoreCredit` 只增不改）、余额=流水求和已验证，负余额被拒绝 |
| 3 | 订阅复购 | 通过 | `test_subscription_transition` 通过：`active→paused` 合法、`paused→expire` 非法转移被拒绝；`_SUB_ALLOWED` 状态机（`services/shop_erp/apac_market.py:411-416`）逐路径代码复核一致，白名单以外的迁移一律 `ValueError` |
| 4 | B2B 报价 | 通过 | `test_b2b_quote_moq_and_approval` 通过：阶梯价按 `min_qty` 命中生效（900 分 × 10 = 9000）、低于 MOQ 的行拒绝、`draft→submitted→approved` 状态机生效；`decline_quote`/`expire_quotes`/`credit_terms_days` 白名单校验有实现但仓库测试未覆盖（见 6.3） |
| 5 | 亚太支付/税务/物流 | 通过 | `test_apac_payment_tax_carrier` 通过：支付方式按国家过滤、`SG/sg_gst/900bps` 税率生效、承运商按 COD 能力过滤；`de_minimis_cents` 边界（低于起征点税率降为 0，等于/高于生效）额外用手工脚本验证通过（见 6.4），仓库测试未覆盖该边界 |
| 6 | 边界 | 通过 | `test_db_boundaries.py` 7 项全绿；12 张批次 E 新表（`notification_providers/preferences/messages`、`customer_profiles/points_ledgers/store_credits/subscriptions`、`b2b_price_tiers/quote_requests/quote_lines`、`payment_methods/apac_tax_rules/apac_carrier_routes`）均已登记 `app/infra/db_bindings.py::TABLE_DB`；RLS 走 `app/infra/db.py::RLS_SQL` 的通用规则（对所有带 `tenant_id` 列的基表自动 `ENABLE/FORCE ROW LEVEL SECURITY` + `tenant_isolation` 策略），四个迁移文件（`0105`-`0108`）末尾均在 `postgresql` 分支执行了该 SQL |

### 6.2 不通过项根因（#1 多通道通知）

- 复现：`app/domain/e1_notifications.py:69-71` 的 `notification_messages` 表唯一约束
  是 `UniqueConstraint("tenant_id", "idempotency_key")`（未含 `channel`）；而
  `services/shop_erp/apac_market.py:264-291` 的 `enqueue_notification` 对
  `_preferred_channels()` 返回的每个已启用通道复用**同一个** `idempotency_key`
  （第 287 行 `idempotency_key=key`），逐通道 `db.add()` 后统一 `flush()`。当一个
  用户同时启用 2 个及以上通道时，第 2 条 `NotificationMessage` insert 必然与第 1
  条撞同一个 `(tenant_id, idempotency_key)`，触发唯一约束冲突，整次 `enqueue_notification`
  失败（未 catch，异常上抛）。
- 复现脚本（临时，未落仓库）：注册 `line` + `whatsapp` 两个 provider，对同一
  `user_id` 打开两个偏好，调用一次 `enqueue_notification`；第二条 insert 报
  `sqlite3.IntegrityError`。仓库自带的 `test_notification_preferences_and_idempotent_enqueue`
  从未触发此路径，因为该测试只注册并启用了一个通道（`line`）。
- 影响面：批次 E 的头号验收句「同一通知可按用户偏好发到 LINE/WhatsApp 等」在
  用户同时订阅多个通道时**实测不成立**；单通道（含默认回落 `email`）路径不受影响。
- **已修复（2026-08-17，B-E-1，commit `8f82f0a`）**：唯一约束改为
  `(tenant_id, idempotency_key, channel)`（迁移 `0110`），幂等语义从「整个事件
  一行」改为「每通道各自幂等」；`enqueue_notification` 相应改为按已存在的通道
  集合补齐缺失通道，而不是「有任何一行就整批短路」（否则某通道首次失败后重试会
  永久漏发其余通道）。回归测试
  `test_multi_channel_enqueue_fans_out_and_stays_idempotent`（`backend/tests/
  test_apac_market.py`）覆盖：两通道各落一行、重放不重复。

### 6.3 手工验证（补仓库测试空白，非仓库用例）

以下路径仓库无自动化测试覆盖，本次用临时脚本（未写入仓库、已随收口结束丢弃）
直接调用 `services/shop_erp/apac_market.py` 的服务函数，在内存 SQLite 上验证：

- `dispatch_pending` 重试退避 + 死信：三次失败投递后 `attempts=3=max_attempts`、
  状态转 `dead`、`next_retry_at` 清空且不再被拾取；`next_retry_at` 未到期前不会被
  提前拾取；成功投递转 `sent` 并写 `sent_at`。全部断言通过。
- 单通道多次调用下的多通道**串行**路由本身（分别单独启用 line/whatsapp）工作正常，
  问题只在同一次调用内**并发多通道**（见 6.2）。
- `apac_tax_rules.de_minimis_cents` 边界：`amount_cents` 等于/高于起征点时按
  `rate_bps` 计税，低于起征点时税率降为 0。全部断言通过。

### 6.4 遗留清单

| 项 | 说明 | 去向 |
|---|---|---|
| **US 州级销售税顺延未做** | `TaxRule`（`backend/app/domain/models.py:1293-1317`）与批次 E 新增的 `ApacTaxRule`（`app/domain/e4_apac.py`）均只有 `country` 粒度（`UniqueConstraint("tenant_id", "country")` / `("tenant_id","country","regime")`），无 state/province 列；美国各州税率差异无法表达。本属批次 E 承接（batchC-plan §15、batchD-plan §14 都写明「US 州级税 → 批次 E」），本次收口确认仍未做，继续顺延 | 后续批次 |
| ~~多通道并发 fan-out 唯一约束冲突（6.2）~~ | 已修复（B-E-1，commit `8f82f0a`），不再是遗留项 | 已闭环 |
| `registration_threshold_cents` 未接入计算 | `ApacTaxRule.registration_threshold_cents` 只在 `upsert_apac_tax_rule` 写入（`services/shop_erp/apac_market.py:657`），`effective_tax_rate`/`tax_due_cents` 从未读取该字段，起征点注册门槛目前是纯展示/记录字段 | 后续批次视合规需求决定是否接入 |
| E1-E4 单项 REST 端点缺 HTTP 层测试 | `notifications_router`/`customers_router`/`b2b_router`/`payments_router`/`tax_router`/`carriers_router` 共 15 个端点（`services/shop_erp/apac_market_api.py`）均无仓库 HTTP 测试；仅 `/v1/erp/apac/setup` 聚合端点的 `preview` 模式有 HTTP 测试（`test_apac_setup_http_contract_is_previewable`），`apply` 模式与三库分会话提交（`support_db`/`catalog_db`/`order_db`）也只在服务层直调下测过，未走真实 HTTP 请求 | 后续补测试，非本次收口范围 |
| `decline_quote`/`expire_quotes`/`credit_terms_days` 白名单 | 均有实现（`services/shop_erp/apac_market.py:506-507,564-588`），仓库测试未覆盖，本次未单独手工验证（低复杂度，代码走读认为逻辑正确） | 可选补测试 |
| `db_bindings.py::TABLE_DB` 存在重复键声明 | `notification_providers/preferences/messages`、`customer_*`、`b2b_*` 在同一 dict 字面量中各被声明 2-3 次（`backend/app/infra/db_bindings.py:127-150` 与 `226-229`），Python 以最后一次声明为准，最终值与 `apac_market.py` 实际使用的会话（`support_db`/`catalog_db`）一致，**不影响功能**，但属于代码整洁问题，建议后续清理为单一声明 | 可选清理，不阻塞验收 |

### 6.5 明确不做 / 搁置项对照

- §5「明确不做（顺延）」三项（完整本地支付网关对接、完整 COD 资金链路、多语言通知
  模板全量）本次按原样确认为设计边界，不计入不通过。
- 真实 LINE/KakaoTalk/WhatsApp 网关鉴权、真实亚太支付渠道商户资质、真实承运商
  API 对接均需要外部资质/真实通道，标记**搁置（外部依赖）**——本次收口只验证到
  「通道/支付方式/承运商注册表 + 路由骨架」层，与 §5 的既定范围一致，未额外
  展开验证。
