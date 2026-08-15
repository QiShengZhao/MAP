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
