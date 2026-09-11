# 二期开发文档 · 电商

面向：在 MAP 上开发电商基础设施与出海能力的工程师
配套：`docs/phase2/plan.md` §4.B3（能力清单）· `docs/phase2/batch0-plan.md`（批次 A 任务）· `docs/phase1/summary.md`（一期已交付什么）

> **批次提示**：批次 A（3 周）只做支付抽象与埋点扩展；批次 B–E（36 周）是电商基础设施主攻。**动手前先确认自己在哪个批次**，不要提前做后面批次的模块。

---

## 1. 服务边界与代码地图

### 1.1 微服务与端口

| 服务 | 端口 | 主要前缀 | 代码 |
|---|---|---|---|
| 总后端 | 8000 | `/v1/auth` `/v1/platform` `/v1/runs` … | `backend/app/` |
| `shop_catalog` | 8010 | `/v1/shop/products` `categories` `reviews` `images` `collections` `blog` `wishlist` | `services/shop_catalog/` |
| `shop_order` | 8011 | `/v1/shop/orders` `coupons` `quote` `returns` `addresses` | `services/shop_order/` |
| `shop_support` | 8020 | `/v1/support/tickets` · guest tickets · `/v1/shop/contact` | `services/shop_support/` |
| `shop_erp` | 8040 | `/v1/erp/*` | `services/shop_erp/`（**api.py 6299 行，二期要拆**） |

共享代码：`services/shop_common.py`（定价/汇率/zone 折算等跨服务逻辑）

### 1.2 三端入口

| 端 | 路径 | 前端代码 | 使用者 |
|---|---|---|---|
| 平台管理端 | `/admin/` | `webfront/apps/console` | 平台管理员 |
| 商家 ERP | `/erp/` | `webfront/apps/erp` | 租户 admin/operator |
| 买家商城 | `/shopfront/` | `webfront/apps/shopfront` | 海外买家（可游客下单） |

**边界铁律**：平台 Admin 只做平台治理，**不承载租户卖货日常操作**；商家日常经营全在 ERP。二期新增的商家侧功能一律进 ERP，不要往 Admin 加。

---

## 2. 铁律：表归属与跨库

一期做了垂直分库（platform / catalog / order / support 四逻辑库），以下三条**违反即 CI 红**：

### 2.1 新表必须登记表归属

```python
# backend/app/infra/db_bindings.py
TABLE_DB = {
    "shop_funnel_events": ORDER,     # 转化漏斗，跟随交易域
    "shop_wishlist_items": CATALOG,  # 与商品同库连查
    # 你的新表写在这里
}
```

`tests/test_db_boundaries.py` 会拦漏登。**建表迁移和 db_bindings 登记必须同一个 PR。**

### 2.2 跨库取数只经 `service_client`

```python
# ✅ 正确
from app.infra.service_client import get_product
product = await get_product(db, tenant_id, product_id)

# ❌ 禁止：在 order 服务里直查 catalog 表
product = await db.scalar(select(Product).where(...))
```

`service_client` 双态：同库时直查复用调用方会话；配了 `*_SERVICE_URL` 则走 `/internal/*` HTTP RPC（`X-Internal-Token` 鉴权，不进 Ingress）。

**边界测试白名单只减不增。** 当前残留耦合：order/shop_common → catalog 的 `Product` / `ProductVariant` / `ProductReview` / `ShopCategory` / `ProductZonePrice` / `FxRate`。**拆完库存 reserve RPC 前，CATALOG 与 ORDER 必须同物理库。**

### 2.3 新表必须启用 RLS

建表后重跑 `RLS_SQL`。一期出过事故：迁移 0063–0075 创建的表漏启 RLS，后来专门补迁移修复。**全业务表必须有 `tenant_id` + RLS 双重兜底。**

---

## 3. 必须复用、不许重造的既有机制

二期最容易犯的错是「不知道已经有了，又写一遍」。下面这些都已存在且被测试覆盖：

| 机制 | 位置 | 说明 |
|---|---|---|
| **原子扣库存** | 下单路径 | `stock >= qty` 条件更新防超卖。**不要用「先查再改」** |
| `atomic_adjust_stock` | `services/shop_erp/stock_ops.py` | ERP 侧库存调整，禁止静默截断为 0 |
| **`ship_batch` 单事务** | `shop_erp` | 扣库存与订单状态同提交，消除跨会话半成功 |
| **多币种 zone 定价** | `services/shop_common.py:446` | `ProductZonePrice` 本地标价**优先于**汇率折算；catalog/详情/试算接受 `country`/`zone_id` |
| **多仓与调拨** | `ErpWarehouse`（`erp_models.py:62`）+ `from/to_warehouse_id` | 调拨锁序：**先扣源仓、后增目标仓** |
| **CarrierAdapter** | 物流 | 承运商统一注册/轮询；未知承运商手工降级；状态**只前向转换** |
| **出金抽象** | `platform_services/payout_gateway.py:37` | `PayoutGateway` 基类 + Stub/Stripe/Wise/Paypal。**新支付抽象照这个模式写** |
| **超时取消预检** | `scheduling/scheduler.py` | 取消前查支付网关，已付则置 paid 而非取消 |
| **webhook 复活** | 支付回调 | 已 cancelled 后付款 → 原子重扣库存成功则复活 paid；不足则全额退款 |
| 幂等 webhook | 支付回调 | `SHOP-` 订单号前缀与订阅支付分流 |

**改任何一处前先读现有实现。** 这些逻辑都是一期踩过资损坑之后加固的。

---

## 4. 各批次的技术约定

### 4.1 批次 A · 支付抽象（唯一的电商任务）

**核实结论：Stripe 耦合是两层，处理方式不同。**

| 层 | 形态 | 文件 | 批次 A 怎么做 |
|---|---|---|---|
| ① 商城收单 | **已有薄封装 `StripeShopClient`** | `routes_platform.py`(4)、`scheduler.py:212`、`shop_erp/api.py`(2)、`shop_order/api.py`(3) | **提升为 `PaymentProvider` 接口** |
| ② 订阅计费 | `import stripe` + 模块级 `stripe.api_key` | `routes_billing.py:8`、`billing.py:3+9`、`billing_reporter.py:3+10`、`seats.py:2` | **只做卫生整改**，保持 Stripe 专用 |
| ③ 出金 | 已有 `PayoutGateway` 抽象 | `payout_gateway.py` | **不动** |

**②为什么不抽**：它是平台向商家收 SaaS 订阅费，不是买家付款。Adyen/Airwallex 是为**买家侧本地支付**引入的，与订阅计费无关。不碰它 = 不碰收入链路。

**接口签名**（照 `PayoutGateway` 模式，新建 `backend/app/platform_services/payment/`）：

```python
class PaymentProvider:
    provider: str = "stub"
    env_required: tuple[str, ...] = ()

    def available(self) -> bool: ...
    async def create_checkout(self, *, order_no: str, currency: str,
                              items: list[dict], success_url: str,
                              cancel_url: str, country: str = "",
                              method: str = "") -> CheckoutResult: ...
    async def retrieve(self, provider_ref: str) -> dict: ...       # 取消前预检
    async def refund(self, provider_ref: str, amount_cents: int) -> dict: ...
    def verify_webhook(self, payload: bytes, sig: str) -> dict: ...
    def supported_methods(self, country: str) -> list[str]: ...    # 批次 B/E 的本地支付入口
```

**`supported_methods(country)` 是关键预留**——欧美的 iDEAL/Klarna、亚太的 PayPay/GrabPay 都从这里暴露给前台。

**未配置凭据的 provider**：`available()=False`，调用返回 `ok=False` **且不抛异常**（与 `PayoutGateway` 现有行为一致）。

**验收**：全部现有支付测试通过、**行为零变化**；`grep -rn "stripe_shop" backend/app services` 只剩 `payment/stripe.py`；`grep -rn "^stripe.api_key" backend/app` → 0。

---

### 4.2 批次 B · 交易与资金正确性（8 周）

> 📋 **任务级细化见 [`../batchB-plan.md`](../batchB-plan.md)**（2026-08-12，基于实测）。下表若与之冲突，以细化文档为准。

| 模块 | 关键约定 |
|---|---|
| **订单完整性** | 部分发货 + 订单状态机。一期是单一状态流（`pending_payment → paid → shipped → delivered`），**要引入行级（order_item）状态**才能表达部分发货。⚠️ 部分发货被 `Shipment.order_id` 的 **unique 约束**结构性堵死，须先拆 `ShipmentItem`。**拆单/合单/改址改品/补发顺延批次 D** |
| **价税展示合规** | **EU B2C 必须含税展示（法律要求）**，US 结算时加税，JP 含税。这是**展示引擎**不是税率计算——`tax_rules` 已有国家级 `rate_bps`（**不是 `vat_rate`**）/`duty_rate_bps`，缺的是展示策略。⚠️ 现网 `price_includes_tax=True` 但前台展示净价，**卖家在自吃 VAT** |
| **逆向 RMA** | `RefundRequest`（`models.py:1068`）/`ReturnRequest`（`models.py:1126`）已有，补退货标签、入库质检、换货。⚠️ **部分退款一期已经做了**（`_execute_order_refund` + `Order.refunded_cents` 累计），缺的是折扣/税费的**行级分摊依据** |
| **支付通道** | **由平台管理端配置，密钥在 UI 里录入、免重新部署即可加通道**（2026-08-12 产品决策）。不做商户自助接入——钱仍进平台账户，结算/出金/抽成体系原样不动。批次 B 做的是**选路打通**（`Order.payment_provider` 列 + `payment_channels` 配置表 + webhook normalizer），具体通道（Adyen/PayPal/Airwallex…）**接一个加一个**。<br>⚠️ 这条**有意突破**了 `ErpChannelConnection` 的「密钥不落普通业务表」纪律，因此密钥必须走 `SecretBox` 加密入库：**明文永不出 API**（只回掩码）、主密钥缺失时拒绝存储而非存明文、读写记审计。**主密钥泄露 = 全部通道密钥泄露**，其保管等级要高于任何单个通道密钥 |
| **汇率锁定** | 下单时锁汇率并落单，不能结算时再取——否则汇率波动造成对账差异 |

⚠️ **部分退款要特别小心**：涉及库存回补、优惠券分摊、税费按比例退。一期是全额退，改成部分退时**每一项都要重新推导分摊逻辑**，不能简单按比例。

---

### 4.3 批次 C · 转化（10 周）

| 模块 | 关键约定 |
|---|---|
| **站内搜索** | ⚠️ 勘误：前台已有 `GET /products?q=`（`LOWER LIKE`）+ `/search` 页，不是从零。缺 tsvector/分面/同义词/零结果兜底。先上 PG `tsvector` + `pg_trgm`；**20 语种相关性**不达标再评估 Meilisearch/Typesense。任务级计划见 `docs/phase2/batchC-plan.md` |
| | 🪝 **搜索词必须落表**（见 §5） |
| **促销引擎** | 现只有 percent/fixed 券。要做满减/阶梯/买赠/捆绑/限时/会员价 + **叠加与互斥规则** |
| | 🪝 **规则必须可程序化创建**，不能只有 UI 配置路径（见 §5） |
| **商品模型** | 补 `slug`（一期无此字段，前台回落 `p.slug \|\| p.id`）+ 类目属性模板 + 捆绑商品 + 商品关系 |
| **店铺装修** | 可配置页面模块/主题/落地页 + 版本 A/B |
| **评价 UGC** | 评价邀请、图文评价、Q&A。**保持「已购才能评」约束**（`order_item_id` 属于本人已妥投订单、每行限评一次、先落 `pending` 待审） |
| **SSR/预渲染** | 解决 SPA 社交分享卡片与非 Google 爬虫抓不到运行时 meta（`phase1/backend-api-gaps.md` 已列遗留）。切换时需同步 `routes_seo.py` 的 canonical/sitemap/llms.txt，并删除前端 `public/robots.txt`、`sitemap.xml` |

---

### 4.4 批次 D · 履约与平台化（10 周）

| 模块 | 关键约定 |
|---|---|
| **分仓路由** | 多仓模型已有，缺「这单从哪个仓发」。按成本/时效/库存综合决策 |
| **库存完整性** | 预售、缺货登记、批次/效期 |
| | 🪝 库存变更**必须发领域事件**（见 §5） |
| **开放 API + Webhook** | API Key 体系 + 限流 + Webhook 订阅与**重投** + 版本化。**SaaS 若不能被集成，签不了中大客户** |
| **细粒度权限** | 租户内现仅 admin/operator。要拆运营/客服/财务/仓管 + **商家侧操作审计** |
| | 🪝 必须同时引入 **agent 服务账号身份**（见 §5） |
| **数据迁入迁出** | 从 Shopify/Amazon 批量迁入 + 全量导出。**获客最大摩擦点在「搬不搬得过来」** |
| **多店铺/多站点** | 一租户多店（不同市场/品牌），数据与配置分离。**这条会影响所有既有查询的作用域**，改动面最大，建议单独评估 |

---

### 4.5 批次 E · 客户渠道与亚太（8 周）

| 模块 | 关键约定 |
|---|---|
| **通知中心多通道** | 邮件/站内 + **LINE（日泰）/ KakaoTalk（韩）/ WhatsApp（东南亚·印度）**。在这些市场把营销和客服建在邮件上，触达率低到没有意义 |
| **客户与会员** | 客户主档 + 分层 + 积分/储值 + 订阅复购 |
| **B2B 批发** | 阶梯价 + 报价单 + MOQ + 账期。`ProductZonePrice` 可复用 |
| **亚太支付** | Airwallex/PingPong + Alipay/WeChat、PayPay/Konbini(JP)、KakaoPay(KR)、PayNow(SG)、GrabPay(SEA)、UPI(IN)、**COD** |
| **亚太税务** | 日本 JCT · 澳洲 GST · 新加坡 GST · 韩国 VAT · 马来 SST |
| **亚太物流** | 日本邮政/佐川 · SF · J&T · Ninja Van，走 `CarrierAdapter` |

⚠️ **COD（货到付款）是特殊的**：它没有前置支付，订单状态机要能表达「已发货但未收款」，且需要拒收率与回款对账。**不要套用预付流程。**

---

## 5. 四个 Agent 钩子（🪝 批次 B–D 的 Definition of Done）

批次 F 才做 agent，但这四个钩子**必须在做基础设施时顺手留**。现在几乎免费，以后要改表。

| 钩子 | 落在 | 具体要求 | 不留的代价 |
|---|---|---|---|
| **促销规则可程序化创建** | C · 促销引擎 | 规则的创建/启停必须有**服务层 API**，不能只有 UI 表单直连 DB | 定价 agent 无法发券，要重做写入路径 |
| **Agent 服务账号身份** | D · 细粒度权限 | agent 持**独立服务账号**，可被商家单独收窄；审计能区分「人干的」与「agent 干的」 | 权限模型返工；出事时责任分不清 |
| **变更发领域事件** | B · 订单完整性、D · 库存完整性 | 订单/库存/价格变更发结构化领域事件（复用现有 outbox/Kafka） | agent 的 Signals 无来源，要补埋点 |
| **搜索词落表** | C · 站内搜索 | 每次搜索落 `(tenant, env, query, results_count, clicked_product_id, ts)` | 选品 agent 失去最重要的需求信号——**用户搜了什么而你没有** |

**做法**：写进各批次的 DoD 检查项，不要只留在文档里，否则实施时必被忽略。

---

## 6. API 与响应信封约定

### 6.1 信封由前端适配，不改后端

后端每个资源用**自己的具名信封**：`{products: []}` / `{categories: []}` / `{reviews: []}` / `{posts: []}`，**不是**统一的 `{items: []}`。

旧版静态商城、管理端与大量测试都依赖这套形状。**不要为了迁就前端去改后端信封**——归一化在 `webfront/apps/shopfront/src/api/client.ts` 的 `pick()` 里做。

> **历史教训**：前端早期的 `normList` 只认 `items`/`data`，解析 `{products: [...]}` 得到空数组却不抛异常，页面静默空白，连 mock 兜底都不触发。
> **新增列表接口时，务必在 `pick()` 里登记对应 key。**

### 6.2 其它既有约定

| 约定 | 说明 |
|---|---|
| 合集未知 handle | 返回**空合集而非 404**——handle 由前端路由写死，404 会让整页报错 |
| 标签匹配 | 用带引号的整词片段（`%"kits"%`），避免 `kits` 命中 `kits-pro` |
| 心愿单双态 | 登录走服务端表，游客走 localStorage；**首次登录时合并上传**，否则登录前挑的东西会凭空消失 |
| 已下架商品 | 只从展示里消失、**不删收藏行**（下架可能只是暂时的） |
| 联系表单 | 落 `SupportTicket`（`order_id=None`），与售后同队列排 SLA；访问控制靠「同邮箱未关闭咨询数 ≤ 5」 |
| 生产环境接口失败 | **显式报错**，不用假数据盖住故障。mock 只在 `import.meta.env.DEV && VITE_USE_MOCK=1` 启用 |

---

## 7. 一期踩过的坑

| 坑 | 教训 |
|---|---|
| 新表漏登记表归属 / 漏启 RLS | 迁移 0063–0075 建的表漏启 RLS，后来专门补迁移。**建表 PR 必须同时改 `db_bindings.py` 并重跑 RLS_SQL** |
| 前端 `normList` 静默返回空数组 | 解析失败不抛异常 = 页面空白且无告警。**解析失败必须报错** |
| 库存「先查再改」 | 并发下超卖。一律用条件更新 |
| 跨会话半成功 | 扣库存与订单状态分两事务提交，中间失败留脏数据。`ship_batch` 已改单事务 |
| 直查外域表 | 分库后成为跨库耦合，燃尽成本极高 |
| ANSI 写坏 UTF-8 | Windows 下 `Set-Content` 不带 `-Encoding utf8` 会写坏中文文件。**用 Write 工具或显式指定 utf8** |
| 商品无 slug | 前台链接只能回落 id，可读 URL 与 SEO 受损。批次 C 补 |

---

## 8. 测试要求

| 类型 | 要求 |
|---|---|
| 边界 | `tests/test_db_boundaries.py` 必过 |
| RLS | 跨租户查询返回空；CI 有专门的 RLS 校验 job |
| **资损相关** | 超卖、重复扣款、重复退款、部分退款分摊，**每条都要有测试**——一期这些都是踩坑后补的 |
| 幂等 | 支付 webhook 重复投递只生效一次 |
| 迁移 | `tests/test_migrations.py`；迁移必须可 downgrade |
| 冒烟 | `docker compose` 起服务后主路径可跑通 |

测试栈：`pytest` + `httpx` + `fakeredis` + `aiosqlite`。

---

## 9. 本地开发

```bash
cp .env.example .env          # 设 JWT_SECRET(≥32B)
docker compose up -d          # 60 秒起（local 沙箱 + Redis 事件总线）
alembic upgrade head          # 建表 + 启用 RLS
# 商城前台：http://127.0.0.1:8000/shopfront/
# 商家 ERP：http://127.0.0.1:8000/erp/
# 平台管理：http://127.0.0.1:8000/admin/
```

**分库灰度**：`CATALOG/ORDER/SUPPORT_DATABASE_URL` 留空则回落 `DATABASE_URL` 单库。切库用 `backend/scripts/split_databases.py`（plan/migrate/copy/verify/prune-sql）。

**前端**：`webfront/` 是 Vite + React + TS + Tailwind monorepo，产物发布到 `/admin/`、`/erp/`、`/shopfront/`。
