# MAP · 多租户 AI Agent 基座 + 垂直 X 应用

<div align="center">

**先 Agent 基座 · 再落地应用 · 首个 X App：跨境多商家电商**

[![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)]()
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688.svg)]()
[![CI](https://github.com/QiShengZhao/MAP/actions/workflows/ci.yml/badge.svg)](https://github.com/QiShengZhao/MAP/actions/workflows/ci.yml)
[![Compose](https://img.shields.io/badge/Compose-VPS%20分服务-2496ED.svg)]()
[![License](https://img.shields.io/badge/License-MIT-green.svg)]()
[![Tests](https://img.shields.io/badge/tests-255%20files-0A9EDC.svg)]()

> 可隔离 / 可审批 / 可计量 / 可观测的 Agent 运行时 · 其上挂载电商等垂直应用 · 三端协同（平台 / 商家 / 买家）

> **当前交付快照（2026-08）**：Agent 基座与二期四引擎位于 `agent/`；商城四个业务微服务位于
> `MAPstore/services/`，各自使用独立 PostgreSQL；线上商城运行在 VPS，Agent 运行在本地并通过
> FRP 受控调用。本文以仓库当前 `main` 和现网 Compose 为准，历史规划章节仅记录决策背景。

[快速开始](#-快速开始) · [这是什么](#-这是什么) · [核心能力](#-核心能力) · [商城前台](#-map-shop-商城前台) · [架构](#-架构总览) · [一期/二期/三期](#-一期说明与二期三期规划) · [部署](#-部署) · [API](#-api-速查)

</div>

---

## 📌 这是什么

一个**生产级的多租户 AI Agent 平台**：内核是可隔离、可审批、可计量、可观测的 Agent 运行时（Run / 沙箱 / 记忆 / Skill / 预算 / 风控）。**电商不是底座**，而是基座上的首个垂直 **X 应用**（Shopify 式：多商家开店、买家跨店采购；经营动作可升级为可治理的 Agent Run）。

**两层关系**：

| 层 | 是什么 | 交付物 |
|---|---|---|
| **Agent 基座** | 平台内核：鉴权租户、Run 编排、工具沙箱、HITL、成本与审计 | `/v1/runs` · Worker · 审批 · 记忆 · Skill · Agent Client / Desktop |
| **X 应用（电商）** | 挂在基座上的经营面：商品 / 订单 / 履约 / 支付 / ERP / 客服 | `/store/` · `/erp/` · `/admin/` + `shop-*` 微服务 |

**电商三端**（X App 入口）：

| 端 | 角色 | 入口 |
|---|---|---|
| 🛠 平台管理端（Admin / Console） | 商家审核/管理、资金提现、支付通道、Token 计费、平台运维、日志管理、用户管理 | `/admin/` |
| 🏪 商家后台（ERP） | 商家开店运营；平台账号额外获得平台级运营能力（双角色） | `/erp/` |
| 🛒 买家商城前台（Storefront） | 跨境商品浏览、加购、下单、支付、工单 | `/store/` |

**适合谁**：需要**可治理 Agent 自动化底座**，并要在其上挂载垂直业务（当前以跨境多商家电商为例）的团队——硬性要求含多租户隔离、合规审计、预算熔断与高风险动作审批。

**平台解决的核心问题**：

| 痛点 | 本平台的答案 |
|---|---|
| 高风险自动化操作不可控 | HITL 人工审批闸门 + 声明式风控引擎 + gVisor 沙箱 |
| 模型/运营成本失控 | 三级预算硬熔断 + EWMA 烧钱预测 + 成本选路 |
| 出问题无法追溯 | RunEvent 全链路审计 + OTel Tracing + 审计回放 |
| 长任务崩溃丢进度 | RunState 检查点 + 崩溃续跑 + pause/resume |
| Agent 无长期记忆 | 会话摘要 + 分级长期记忆 + 检索注入 + memory 工具 |
| 多商家数据串台（X App） | 应用层过滤 + PostgreSQL RLS 双重兜底 |
| 商家/商品/订单耦合（X App） | 微服务拆分：catalog / erp / order / support 独立部署 |

---

## 🛒 MAP Shop 商城前台（Storefront）

面向跨境买家的**游客免登录也可下单**的商品商城，由后端当作静态资源统一托管。源码是 **React SPA**（`MAPstore/webfront/apps/shopfront`），vite `base=/store/`，构建产物落入 `MAPstore/static/store/`；原 `webfront/apps/shopfront` 与 `backend/app/static/store` 目录已经删除。视觉为青花瓷主题（釉白 `#FBF9F3` + 钴蓝 `#2E5C9E`）。旧 URL `/shopfront/` 仍 **301** 到 `/store/`。

- **入口**：`/store/`；生产裸域 `metaflowing.com` 以固定 `308` 保留路径和查询参数跳转到 `https://www.metaflowing.com`，不反射 Host；商城、Admin 与 ERP 的入口/SPA 深链显式支持无响应体的 `HEAD` 探测
- **技术**：React + react-router + TanStack Query + Tailwind；SEO（JSON-LD / sitemap / SSR 兜底）。`/store/*` 由 Platform 网关转发给 Catalog，Catalog 镜像显式携带 `MAPstore/static/store`，避免服务健康但买家入口因缺构建产物返回 `404`
- **SEO / AI 索引**：`/llms.txt` 保持纯文本五段结构，品牌简介稳定在 100–150 字符合同内，分类、商品、指南和内容页均从真实数据动态生成
- **品牌图标**：页头、页脚、favicon 与社交分享图统一使用原创四色 `M` 几何标，替代旧“青”字印章；四色分别表达发现、选择、交易与履约
- **i18n**：22 语种字典在 `MAPstore/webfront/apps/shopfront/src/i18n/`；导航、商品、购物车、结账、DDU/DAP、配送披露以及加载失败/重试等上线关键键均逐语种本地化，门禁会校验 22 个 locale、占位符一致性并拒绝 worldwide/190+/220+ 或未经验证的累计订单量承诺；首页信任条只陈述 22 语种、安全托管结账与支持地区的追踪配送，非关键缺词才回退英文；`ms` / `he` 已完成完整字典，不再是英文占位
- **真实数据**：商品/分类来自电商微服务 `GET /v1/shop/products`、`/v1/shop/categories`；支付用 Stripe + Waffo；履约/工单接入 `shop_support`
- **商品优先买家路径**：首页只保留 Banner、搜索/导购、新品、一级分类、热卖、促销与信任信息，不再把官网式视频/编辑/社交长页放在进店首屏；无效分类明确显示空状态。商品详情的价格、库存、图片、规格和吸底加购统一绑定当前 SKU，购物车提示跨店隔离，结账在无有效运费报价时禁止提交并保留真实错误。
- **支付方式展示**：`GET /v1/shop/payment-methods` 合并店铺配置的 APAC 方式与 PaymentChannel 选中的在线收单方式（例如 Stripe card），并分别按国家/币种过滤，避免结算页遗漏实际可用的收单渠道
- **问答身份真实性**：买家可对目标店铺的商品提问和回答，店铺租户从商品/问题事实解析而不误用买家账号租户；公开回答端点始终写入 `buyer` 身份，忽略客户端伪造的商家角色。
- **配送 SLA 与计价**：运费分区由 Order 服务持有并可在 Admin 的“运费分区”中配置；写入契约会规范化并校验 ISO-2 国家码、ISO-4217 币种、金额/重量和 SLA 区间。每个分区返回 tracked standard、处理/运输工作日 ETA 区间、计重费率、满额免邮门槛及可选的免邮最大重量。当前可重复执行的 `backend/scripts/seed_shop.py` 默认配置为 `United States · Tracked Standard`、US/USD、$14.99 首件（500g 内）、$6.00/kg、满 $125 且不超过 2kg 免邮、处理 2 天 + 运输 11–20 天（买家 ETA 13–22 天）。经营参数参考 Shopify 的分区/固定费率/免邮门槛模型与 eBay 的跨境标准时效、≤2 天处理建议；美国进口披露按 CBP 已取消全球 de minimis 免税的现行口径，因此不伪造 $800 豁免。
- **垂直库约束演进**：`backend/scripts/split_databases.py migrate` 除了幂等补齐归属表、列和索引，还会为 PostgreSQL 既有表补齐模型中命名的 `CHECK` 约束；新增唯一键/外键仍走显式迁移，避免自动清洗或误改生产数据。Order 库因此与 `0154` 的运费非负及 SLA 区间约束保持一致。ERP 营销控制面的 11 张 Segment/Template/Campaign/Flow/Delivery/Event/Consent/Provider 回执表已全部显式登记为 ERP owner，并由拆库脚本导入模型元数据；支付成功事件不会再因目标物理库缺表返回 `500`，边界测试会同时阻止漏登记与 bootstrap 元数据遗漏。
- **上线配送与税费口径**：launch 配送区覆盖 `US/CA/GB/DE/JP/SG/AU/BR/ZA/AE`，商城界面支持的 22 种语言与配送国家分开治理，不能由语言自动推断物流可用性；每个目的地都在结账时以真实 Quote 确认。结算税规为 DDU/DAP，未接入关税/税费计算时不虚构税率或 de minimis 豁免，买家应被明确告知承运商可能在交付时收取进口关税、税费及报关费。Quote 返回 `tax.collected`、`due_on_delivery_cents` 与 `incoterm`，结算页仅在实际代收时显示已收税额，否则展示交付时可能收取的 DDU/DAP 说明，不把零显示为预付。上线关键配送/SEO 文案逐语种本地化，门禁拒绝旧的 worldwide/190+/220+ 或 prepaid claims。
- **生产配置边界**：`backend/scripts/seed_shop.py` 的默认 ORM 路径仅用于非生产演示；`ENV=production` 下无 `--production-config` 会 fail closed。生产路径通过 Order owner HTTP API 幂等核对/写入美国专属区、跨区域 launch 市场区及 DDU 税务规则，并通过 Catalog owner 的分页接口把跨区域销售商品从单一区域绑定中安全解绑；未知旧分区会先阻断，不能靠自然顺序命中。先运行 dry-run，实际写入必须同时传 `--apply` 与 `SHOP_CONFIG_APPLY=1`，写入后脚本重新 GET 校验批准的 10 个 launch 市场、分区无重叠、DDU、无 de-minimis waiver 及商品无残留单区绑定。
- **结算失败关闭与端到端幂等**：结算失败会保留购物车并展示真实错误，不再生成前端伪订单；每次结算使用稳定 `Idempotency-Key`，Order 在库存、优惠与支付副作用前预占并校验请求摘要，同键同请求重放原响应、同键异请求返回 `409`。Stripe 继续透传同一幂等键，Waffo 使用稳定外部流水号，支付或优惠失败会补偿已扣库存。
- **获客与转化闭环**：首页和页脚 Newsletter 均调用真实订阅接口，公开退订端点以非枚举响应同步本地 suppression 与 ERP email consent；买家可从页脚进入 `/store/email-preferences`，直接启用或停用营销邮件，页面不从 URL 读取邮箱，保持 `noindex` 并随商城 22 语种本地化。推荐有礼使用登录邮箱或用户输入邮箱并展示服务端稳定邀请码，不再使用硬编码邀请人或本地随机链接。页面行为、漏斗与下单统一复用同一匿名 session；Order 把 session 快照写入订单，只有支付服务端回调可产生 `payment_success`，并回填 `ShopSession.user_id/converted_order_id`、首末触点与收入。公开埋点拒绝客户端伪造支付成功，支付事实同时以幂等内部事件进入 ERP 营销域。Order 常驻任务会把超过 `SHOP_ABANDONED_CHECKOUT_MINUTES`（默认 60 分钟）的未支付订单以租户/订单幂等键发布为弃购事件，成功后才写本域 marker，ERP 不可用时留待下轮重试；扫描间隔由 `SHOP_ABANDONED_CHECKOUT_POLL_SECONDS`（默认 300 秒）控制。
- **促销与会员定价**：自动促销支持 threshold / step / BOGO / bundle / flash / member，非空 `stack_group` 内只取优先级最高的首个命中规则，exclusive 规则与其他自动规则互斥；优惠券使用次数按卖家租户更新。登录买家的会员等级由 Order 通过内部 RPC 读取 ERP `CustomerProfile`，不接受浏览器自报等级；ERP 不可用时 fail-safe 为不授予会员折扣，不阻断普通结算。
- **Stripe 收货国约束**：Stripe Checkout 只接收订单已校验的单一目的国，不再把整个分区列表传入后静默截断前 20 个；国家码会标准化、去重并按 Stripe Checkout 的地址枚举 fail closed，避免运费报价成功但托管收银台无法选择实际目的国。
- **库存副作用键边界**：Order 对“结账键 + 商品 + SKU”的完整业务身份做 SHA-256 后生成 Catalog 库存幂等键，稳定重放且始终满足 128 字符接口上限；不会因 UUID 组合过长让规格商品结账在库存扣减前返回 `422`。
- **多店铺上下文**：商家店铺 slug 从商品卡、详情、评价/问答、购物车、试算、支付一路传到订单；购物车只允许同一店铺商品并给出明确换店提示，后端再次校验目标店铺，避免跨租户串单。登录买家和持游客查单凭证的买家均可在 `/store/orders` 查看订单。
- **SPU/SKU 交易链路**：ERP 以商品主档（SPU）维护标题、图册、主价格和规格维度；无 SKU 时 SPU 库存生效，有 active SKU 时库存、安全库存和预警以 SKU 为权威，SPU 库存不重复累计。每个 SKU 独立维护规格组合、售价、库存、安全库存、图片与商城启用状态。商城商品页必须选中可售 SKU，购物车、运费试算和下单请求都会携带 `variant_id`，同一 SPU 的不同 SKU 分行结算并由 Catalog 原子扣减对应库存。
- **可见的 SPU/SKU 商品中心**：电商工作台商品列表直接显示每个 SPU 的 SKU 总数、可售 SKU、SKU 库存和商城就绪状态，并提供“管理 SPU / SKU”入口；规格矩阵支持按“维度=选项”批量生成最多 100 个 SKU，同时写回 SPU 规格维度，避免逐条建 SKU。
- **搜索兜底**：自然语言导购查询复用真实 `/search` 与商品 API；无精确命中时展示新品/热门/优惠/礼物路径和热门商品，不把用户丢进空白结果页
- **商品目录维护**：`MAPstore/scripts/maintain_platform_catalog.py` 幂等维护平台自营商城目录；当前采用 Amazon Departments 式综合零售结构，视觉装修不参与业务分类，执行前默认仅预览，设置 `CATALOG_APPLY=1` 才写入
- **目录多语言**：`MAPstore/scripts/localize_platform_catalog.py` 补齐 22 语目录名；默认只审计缺失项，`CATALOG_LOCALIZE_APPLY=1` 时先在内存中生成并校验完整矩阵、全部批次成功后才持久化。所有译名均通过受治理内部模型路由并以 `catalog_translation` 记账，不调用公共翻译服务；线上展示始终读取已持久化结果
- **生产目录直写**：`MAPstore/scripts/direct_localize_platform_catalog.py` 使用本地静态电商词典生成缺失 20 语，完全不调用模型路由或公共翻译服务；通过 Catalog 内部 API 幂等写入、失效树缓存，并在写入后审计 135×22 完整性。可用 `CATALOG_LOCALIZE_ONLY=zh-TW` 对单一语言做窄范围修订
- **平台自营商品铺货**：`MAPstore/scripts/seed_luna_catalog_products.py` 从 19 个一级类目和 116 个子类目生成可审计的 135 行白牌商品清单（`MAPstore/ops/luna-catalog-products.json` / `.csv`）。脚本以 `source + external_id` 和稳定 slug 幂等调用 Catalog import/update API，每个分类直挂一个 active SPU、一个有库存的 active SKU，图片统一引用 `/store/products/catalog/<category-slug>.png`；设置 `CATALOG_APPLY=1` 并传 `--apply` 才会写入，完成后自动失效商品/分类缓存并逐类审计。图片分批交付时可用 `--category-slugs` 仅发布已有正式商品图的品类，防止无图商品提前上架。Catalog import/create 只接受显式 `stripe` / `waffo` 支付渠道；若历史 Luna 商品曾因导入旧逻辑落成 `waffo`，使用 `MAPstore/scripts/repair_luna_catalog_payment_provider.py`（默认 dry-run，`--apply` 还需 `CATALOG_APPLY=1`）按该 source 与 manifest 的 exact external_id 窄范围修复，缺失引用只报告、不创建商品。
- **商品上架与合规写入门禁**：商品 create/update/batch/import 在 Catalog owner 内对合并后的最终状态 fail closed 校验；active 商品必须同时具备大于 0 的售价和分类，且在主文案或任一语言译文声称 CE、FCC、RoHS、UN38.3 等认证时必须提交匹配的结构化、未过期证书，电池合规商品必须持有 UN38.3。未上架草稿可保留待核文案，但激活时必须重新通过同一门禁；`backend/scripts/audit_cert_claims.py` 与在线写路径复用同一套标志识别和类型归一规则，避免平台 facade、ERP、批量导入或历史扫描出现规则漂移。
- 平台批量创建/更新逐项委托 Catalog owner 的同一上架门禁并返回逐项结果；规格创建失败会补偿删除本次新建商品。仍被在售商品引用的分类禁止删除，需先下架相关商品，避免破坏可售目录不变量。
- **跨服务与渠道发布幂等**：ERP 供货导入以“租户 + 渠道 + 外部商品 ID”生成稳定 Catalog `operation_id`；Catalog 草稿先提交而 ERP 落库失败时，仅对本次新建草稿做条件补偿并原子清理幂等引用，重试仍只产生一件商品。Temu/TikTok 刊登在 ERP owner 先持久预留发布键：TikTok 同时向官方 create API 传稳定 `idempotency_key`；Temu 明确失败可安全重试，网络结果不明则进入 `reconcile_required` 并禁止再次 create，避免重复刊登。
- **Catalog 所有者读取**：公开商品列表在 `shop-catalog` 内直接批量读取本域 active SKU，不再通过 `catalog_client` 反向 RPC 自己；商品首次有规格后仍可正常返回列表，不会因未配置自调用 URL 出现 503。
- **渠道连接器所有者边界**：ERP 的自有商城连接器通过 Catalog owner RPC 分页读取商品并写回多语文案/上架状态，通过 Order owner RPC 拉取订单；任一 owner 不可用时同步状态为 `error`，不会把空结果伪报为 connected，也不会退回 ERP 跨库写。外部平台发布会校验商品租户归属，批量库存同步只读取该租户已发布的渠道 listing，并以每批最多 200 个商品调用 Catalog 快照接口。
- **电商工作台实时性**：React Query 在窗口重新聚焦和网络恢复时自动刷新；商品中心可见期间每 10 秒同步 Catalog，并显示最近同步时间和“立即同步”按钮。商城订单、库存/低库存、履约批次与售后申请等外部状态页每 15 秒刷新，标签页进入后台后停止轮询，兼顾运营时效与服务负载。
- **库存一致性与未分仓投影**：商品列表、CSV 导出、Catalog 统计、低库存筛选/预警、补货紧急度和商品详情统一按实际销售单元计算；有 active SKU 时不再把 `SPU.stock=0` 误判为缺货。历史导入但尚未建立 ERP 仓位台账的商城库存会在库存页显示为“未分仓（商城库存）”，包含 SKU、可用、占用和安全库存；它是只读投影，不会伪造默认仓分配。支付后的订单库存 outbox 不允许以“无仓库”空结果伪装为 `sent`：首笔订单 RPC 会建立中性默认履约仓，按已提交的 Catalog 当前库存初始化 ERP 镜像并记录一条幂等流水，后续重试只读回同一流水，避免二次扣减。订单行的完整引用继续参与幂等 UUID 计算，但写入 `erp_stock_movements.ref_id` 前会对超长引用保存完整 SHA-256（不截断、不碰撞，严格适配 PostgreSQL `varchar(64)`）。商品详情在 ERP 图册为空时会回退显示 Catalog 主图，渠道分发状态与自有商城可售状态分栏表达。
- **目录导航**：公开分类树在客户端保留一级/二级关系；首页只展示一级部门，桌面端商城菜单使用“全部部门 + 当前部门二级类目”的双栏导航，分类页继续展示所属二级入口，避免 135 个节点被错误平铺
- **多端复用**：`MAPstore/webfront/apps/erp` 与平台侧 `webfront/apps/console` 共享设计令牌；Console 属于平台管理面，不迁入 X 应用目录

**首页模块**（`MAPstore/webfront/apps/shopfront/src/components/home.tsx`）：

| 模块 | 实现 |
|---|---|
| 🖼 BannerCarousel | 运营位轮播 |
| ✦ CommerceHero | 购物优先首屏：自然语言 AI 导购入口 + 新品/价格卡 + 快捷场景入口 + 分类横滑；查询进入真实 `/search` 商品结果 |
| 🗂 CategoryShowcase | 分类网格，数据来自分类接口；目录为空时使用新品/优惠/热门/礼物入口，不暴露技术占位文案 |
| 🛍 TrendingNow | 热门商品横向陈列，价格与快捷加购前置 |
| 🎉 Promotions | 限时秒杀（倒计时）+ 新客 / 推荐 |
| 🤖 AiShoppingGuide | 需求表达 → 聚焦选购 → 用户确认的 AI-native 导购路径说明 |
| 🛡 TrustBar | 配送、支付和售后信任信息；只表达实际配置可支撑的能力 |
| ✉ Newsletter | 首页与页脚复用真实订阅 mutation，展示提交中/成功/失败状态并同步 ERP email consent |
| ✨ 其它 | AnnouncementBar · Marquee；官网式长视频、编辑与社交模块不进入商城首页 |

**本地预览**：

```bash
cd backend
alembic upgrade head                 # 需先有商品/分类数据
PYTHONPATH=.. uvicorn app.main:app --reload
# 浏览器打开 http://127.0.0.1:8000/store/
```

**线上入口**：

| 入口 | 地址 | 说明 |
|---|---|---|
| 🛒 商城前台 | <https://shop.metaflowing.com/store/> | 公网 HTTPS 入口 |
| 📖 API 文档 | <https://shop.metaflowing.com/docs> | 平台 API / 网关文档 |
| ❤️ 存活检查 | <https://shop.metaflowing.com/healthz> | 仅表示进程可响应，返回 `{"ok": true}` |
| 🚦 就绪检查 | <https://shop.metaflowing.com/readyz> | 校验本服务数据库与 Redis；依赖异常时返回 `503` |

旧的 `shop.cabvqfg.kdns.fr` 已下线，不再作为访问入口。

---

## 🏪 商家后台（ERP）与平台管理端（Admin）分工

### 电商工作台（技术路径 `/erp/`）

顶栏导航登记在 `MAPstore/webfront/apps/erp/src/navigation.tsx`（21 项）。核心经营走枢纽页（部分带子 Tab），二期 D/E 扩展页单列：

| 分组 | 内容 |
|---|---|
| 📊 总览 | 经营概览 / 关键指标 |
| 🏭 货源 | 供应商 / 智能采购 / 数据采集 / 数据搬家 / 刊登上货 |
| 🏬 库存 | 产品管理 / 库存管理 |
| 🏪 商铺 | 商城订单 / 售后审批 / 优惠券 / 网站管理 / 渠道与分发 / 结算中心 |
| 🚚 物流 | 运单监控（30 秒刷新 / 异常与未注册提醒 / 完整轨迹）/ 物流承运商 / 打单发货 / 订单物流与分仓规则（优先级、预览、审计） |
| 👥 客户 | CRM 联系人 / 重复联系人合并与永久 lineage / 类型化自定义属性与保存视图 / CSV 预览导入与筛选导出 / 批量运营 / 企业账户 / 租户自定义多销售管道与有序阶段 / 分币种预测 / 互动时间线与更正 / 归档恢复 / 全局任务运营 / 客服工单 |
| 📣 营销运营 | SQL 动态人群 / Campaign 包含减排除受众 / 不可变内容模板版本 / 日历、预检、排期与 UTM / 稳定实验分流、Holdout 与频控 / 全局 consent、provider suppression 与退信/投诉质量指标 / 带人群门槛、重入、退避、条件分支和确定性退出的 Flow 自动化 / 审计、效果与收入归因；内置投递器明确为 dry-run/no-send |
| 📈 数据统计 | 销售/利润指标 + 运营埋点看板 + Agent 自然语言问数 |
| 🤖 Agent 工作台 | 运行、审批、供应源、AI 生成、Workflow（平台账号额外见下） |
| 🌏 二期扩展 | 亚太开站 / 开放 API·Webhook / 订单操作 / 分仓路由 / 库存完整性 / 数据导入导出 / 通知 / 会员积分 / B2B 报价 / 亚太支付 |

### 电商工作台最小权限

ERP 只承载当前店铺的经营职责，不再因为 JWT 含 `padm` 而暴露平台级成员、风控、沙箱、MCP 或 Agent 配置。`owner/admin` 可执行经营写操作；`member` 仅可查看总览与经营分析。前端路由和侧边栏按角色收口只是交互层防误触，所有服务端接口仍独立鉴权；工作流触发和取消明确要求 `owner/admin`，普通成员直接请求返回 `403`。平台治理统一进入 Admin 或 Agent Console。

CRM 的销售核心由 `crm_accounts`、租户自有的 `crm_pipelines`/`crm_pipeline_stages`、`crm_deals` 与 append-only `crm_deal_stage_history` 构成；这些权威表全部登记为 ERP 物理库所有，拆库迁移不会把销售管道误留在 Platform 库。每个租户可配置多条销售管道、有序阶段、阶段默认概率、forecast category 和 open/won/lost 关闭语义；数据库保证同一租户最多一个启用中的默认管道，旧商机自动回填到默认管道，阶段历史保存目标管道身份。已关联商机的管道或阶段禁止破坏性删除/改 key，跨管道移动与关闭态转换经过服务端阶段定义校验。联系人除标准字段外，可由租户管理 text/number/date/boolean/select 类型属性，并将结构化筛选、显示列和排序保存为视图；属性筛选、排序、计数与分页均在数据库执行。运营台支持筛选结果 CSV 安全导出、CSV dry-run 预览后按规范化邮箱幂等导入，以及最多 100 人的负责人、生命周期、标签和自定义属性批量更新。企业账户、联系人、商机和任务支持可恢复归档；联系人删除语义为软归档，不会级联删除任务或互动。联系人列表与详情默认只展示活跃记录，归档后详情返回 `404`，必须通过显式 restore 操作恢复后才重新可见。重复联系人可由操作者明确选择主档并进行不可逆合并：主档优先补齐空字段，标签和自定义属性安全合并，交易快照取较大值、健康分取更保守的较低值，互动、任务、商机及营销历史原子重定向，许可按 `suppressed > unsubscribed > subscribed` 保守决议；会员积分/储值守恒合并，账本、订阅和 B2B 报价随主档迁移，冲突的用户归属、偏好或账本缓存会 fail closed 并留下拒绝审计。从档保留 `merged_into_id/merged_at` lineage，永久只读且不能恢复；会员/B2B/营销写入口均先锁定 active、unmerged 联系人，防止并发合并后重新产生从档关联。互动时间线按真实发生时间稳定分页，外部 ID 在租户内幂等且相同 ID 的冲突 payload 返回 `409`，错误记录通过 void + correction 保留完整证据链；归档联系人不能新增或更正互动。全局任务台支持最多 100 条批量完成/重开，已关闭商机只能通过 reopen 操作回到所属管道的合法开放阶段，普通编辑不能绕过。账户、商机及关联详情采用稳定服务端分页，Pipeline、forecast 与总览预测由 SQL 按管道、阶段和币种分组聚合，输赢指标使用 `(pipeline_id, stage)` 定义，不会因不同管道复用阶段 key 而串算，也不会把不同货币相加；联系人恢复同时要求关联企业账户仍有效。归档/作废记录不污染运营指标，CRM 写操作与审计记录保持同一事务。

营销控制面由结构化动态人群规则、不可变模板版本、Campaign、Flow enrollment、投递审计、事件和渠道许可记录构成。动态人群使用字段/类型/操作符白名单编译为参数化 SQL，tags 为 JSON 数组精确成员语义；Segment 列表与成员预览稳定分页，默认排除已归档 CRM 联系人。Campaign 受众是一个启用中的包含 Segment 减去最多 15 个排除 Segment，计数、预检与投递物化共用同一组 SQL 谓词，delivery 保存当时的受众定义与版本快照。Campaign 支持列表/日历视图、复制、预检、日期与状态筛选、稳定 hash 的 Variant 权重分流、0–50% Holdout 与跨 Campaign 渠道频控。预检统一返回 audience/eligible/suppressed/missing-route/holdout/frequency-capped 统计和 errors/warnings：errors fail closed，warnings 必须由操作者显式确认；手工激活和常驻 scheduler 共用该规则并通过行锁防止双重推进。预检与物化按联系人 ID 每 500 条 keyset 分批，每批查询 consent、已有 delivery 和频控并 flush，不保留全量受众、不按批提交；暂停/归档会将当前未执行计划标记为 `superseded`。

内容模板每次内容变更都追加新版本，Campaign 显式锁定创建/编辑当时的 revision，历史投递不随模板后续变更；运营端可查看版本历史，恢复旧版会再创建新 revision。Flow 除触发事件外，可配置 Profile 规则、包含/排除 Segment、`once/always/after_delay` 重入策略、每步骤最大尝试和指数退避；还支持最多 50 个步骤的 `split`/`exit` 控制节点：split 只读取白名单 Profile/触发事件字段，分支按 first-match 后进入 otherwise，目标只能前向跳转且选择结果固化到 delivery/audit 供幂等重放；exit 保存原因并确定性结束 enrollment。含 split 的可视化编辑器锁定会令数字目标失效的重排/删除操作。入口与每个步骤执行前都会重新校验联系人资格，失配写入 `skipped_profile_filter` 而不执行 send/tag/task。暂停会暂停在途 enrollment，恢复只恢复暂停实例，归档 Flow 会终止在途实例；运行结果分页展示最近 delivery、分支/退出快照、跳过/抑制原因、尝试与失败时间。事件与 consent 入站以 active、unmerged 联系人为串行化边界；首次 Newsletter/退订用租户+规范化邮箱生成确定性联系人 ID，并以 savepoint 收敛并发建档，归档、合并或多主档歧义继续 fail closed。provider feedback 入口同时支持管理员和内部 token 调用：soft bounce 只保留回执，hard bounce/complaint 原子写入全局 suppression 与 append-only consent history；provider+receipt 和 event key 由租户级回执账本唯一约束，精确重放收敛，冲突 payload 返回 `409`，运营台展示原因、provider 与 receipt。事件还校验类型白名单、租户内 Campaign/Contact 引用、收入与 Variant schema，并单独保存时区感知的真实发生时间（最多未来 5 分钟、回溯 365 天）与接收时间。Campaign/Flow 写操作、状态迁移、失败 enrollment 重试与 consent 更新均在同一事务写入审计；列表、投递、enrollment、consent history 与营销审计稳定分页，Campaign 和 Variant 指标完全由数据库分组聚合，不以行数截断。当前没有配置真实邮件/SMS provider，所有新投递仍保持 `dry_run/internal_no_send`，provider feedback 入口用于已存在/外部适配器回传的 send delivery；指标把 planned、holdout、frequency-capped、suppressed 与真实 sent/delivered 严格分开，不把计划量伪报成发送量。AI 富集、文案和推荐能力仍沿用既有入口，本轮未扩展。

补充的历史与送达质量不依赖 AI：跨管道商机变更显式保存 from/to 管道与阶段，被当前商机或历史引用的管道/阶段都不能破坏性删除；含 split 的编辑器同时锁定会使数字跳转目标失效的步骤新增、删除和重排。Provider 终态按 `soft bounce < hard bounce < complaint` 单调升级且全部进入频控窗口，低严重度后到回执不会覆盖高严重度结论；Campaign 与 Variant 分组指标分别暴露投递尝试、硬/软退信、投诉、总退信率与投诉率。新营销事件还持久记录 `occurred_at` 是否由调用方提供，使同 key 重放能够区分字段缺省与显式时间；历史事件因无法反推该事实保留原比较语义。

对应 schema 迁移保持单头线性链：`0158` 营销控制面 → `0159` CRM 销售核心 → `0160` 订单营销 session → `0161` 通知 provider receipt → `0162` 营销模板/实验 → `0163` Agent 控制审计 → `0164` 亚太开站幂等 → `0165` B2B 订单交接 → `0166` CRM 自定义属性/保存视图 → `0167` 订阅计费回执/发票交接 → `0168` CRM 生命周期/互动更正 → `0169` 营销模板版本 → `0170` Campaign 排除受众与 Flow 可靠性 → `0171` CRM 联系人合并 lineage → `0172` Platform→ERP 决策结算事件可靠 relay → `0173` 模型路由策略 authority → `0174` Waffo 订阅 webhook 持久回执 → `0175` CRM 多销售管道 → `0176` 履约路由规则 → `0177` 营销 provider feedback 回执账本 → `0178` 履约承运商有序备用通道。其中 CRM/营销迁移使用 ownership 记录区分新建和已有对象，downgrade 只回滚本迁移拥有的对象，缺少 ownership 证据时 fail closed 保留数据。PostgreSQL 对新增租户表应用统一 RLS。

### 非营销/CRM MVP 收口（2026-08-31）

本轮在不改营销与 CRM 业务面的前提下，把其余 MVP 的“单库能跑”收紧为可验证的所有者边界：提现金额与币种显式绑定，只有验签通过的 Stripe Connect webhook 能确认成功，Wise/PayPal 未实现路径保持失败关闭；开放 Webhook 使用规范化签名体、DNS/IP 复核、私网阻断、租户幂等、锁与可恢复退避；拆单、合单、改址、改品和补发在 Order owner 内维持原子库存与金额不变量，补发单不产生新的应付金额。默认平台店铺、店铺状态缓存失效、平台提现聚合、SKU 库存、分区价与市场税规也都通过对应 owner RPC，不再依赖共享数据库偶然可见。

Platform 订单管理兼容层在进程内直调 Order owner 端点时，会显式传入所有 FastAPI `Query` 参数的基础类型；订单列表与 CSV 导出因此不会把参数描述对象传入 SQLAlchemy，筛选、分页与批量导出使用同一 owner 查询契约。

平台租户与店铺解析只使用 `simple_cache` 的 Redis/进程内降级实现，并以进程内 single-flight 锁合并冷缓存并发；可靠性测试直接控制共享缓存 seam 与锁表，不再依赖已删除的第二套 `_shopid_cache`。

登录买家订单继续以 `user_id` 标识身份，`guest_email` 与 guest token 只属于匿名结算；支付渠道使用的账户邮箱快照保存在 ORDER-owned `CheckoutSaga.checkout_payload`，支付成功后的营销事件从该快照取值，不会为了归因把会员订单误标成访客订单。

商城 22 种语言字典由英文基准校验键名与模板占位符；马来语字典中带 `{n}`、`{author}`、`{amount}` 等变量的词条保持独立声明，避免相邻词条被解析为同一翻译或把模板变量泄漏给用户。

通知中心的 SMTP、LINE 与 WhatsApp 已接真实 provider 调用、回执分类、退避与 dead 状态；缺凭据或 provider 能力时不会伪报发送成功。自有商城/外部渠道连接器、Merchant OpenAPI、对象存储数据迁移、Source 扩展与 Desktop shell 都移除假成功路径并保留明确的不可用状态。B2B 接受报价会原子形成未支付 Order handoff，订阅到期会形成可重放的未支付 invoice；APAC 支付、税务、承运商和开站流程校验国家/币种/方法并持久化幂等 lease，未配置真实收单、税务或物流 authority 时失败关闭。

Agent 控制面现已把应用/数据源/连接器/绑定生命周期与 connector test receipt 写入 `AGENT_CONTROL` 持久审计；ConnectorRuntime 每次调用重新读取 binding/policy，并只经注入的 secret resolver/transport 执行。Dataset metadata 已提供严格的 `POST /v1/dataset-metadata/read|diff|export` 适配器，绑定登录身份、tenant/env、版本、审批、授权与审计回执；部署未注入真实 authorizer/audit/export authority 时返回不可用或拒绝，不回退到本地 allowlist。Agent Outcome 在 PLATFORM 事务内同时写 `decision_outcomes` 与 `decision_outcome_event_outbox`，后台以宕机可恢复、退避和幂等 RPC 交给 ERP-owned outbox，避免分库后把 ERP ORM 写进 Platform 会话；父 Workflow 在启动子流程前先提交父事务，避免 SQLite 锁死及父子状态丢失。

Agent 模型路由不再停在“优化器返回权重”层：带人工确认审计的已批准 MODEL OptimizationJob 会在同一 PLATFORM 事务中持久化 gate evidence 与不可变 `model_route_policies` 版本；canonical candidate digest 把 change type、L 级、target、params 与 payload 绑定进不可改写的 `apply_audit`，阻断 gate 后换权重。同一 tenant/env/target 只允许一个 active 版本，重放幂等，回滚以 compare-and-set 绑定当前版本并创建新的历史版本。Platform Admin 可通过 `/v1/rsi/model-route-policies` 按已持久化 job/candidate 身份激活（请求不能提交权重）、查询历史并回滚，RSI Operations 页面展示 active/历史权重和回滚入口。`MODEL_ROUTE_POLICY_ENABLED=true` 时 Router 每请求读取 active provider 权重并按权重选主，原有优先级/成本顺序继续作为故障转移；authority 异常、畸形权重或没有可用 provider 时失败关闭。Registry 模型解析也只返回已经 Eval 准入且存在正权重 `serving` Deployment 的版本，不再把仅 `evaluated` 的最新版直接送入流量。

Waffo 订阅 webhook 不再依赖进程内 LRU 去重。每个签名通过的 delivery ID 会以原始 payload SHA-256、事件类型与租户写入 PLATFORM-owned、不可更新/删除的 `billing_webhook_receipts`；收据和 `BillingAccount` 套餐、周期及配额变更处于同一事务。精确重放直接返回成功而不重复延长订阅周期，处理失败同时回滚收据并允许安全重试，同一 delivery ID 携带不同 payload 会返回 `409` 并记录冲突；缺失或超长 ID、畸形事件结构在写库前失败。

这些是本地工程与契约收口，不代表生产发布。上线仍需在真实环境提供并验证 Stripe Connect/webhook、Waffo 公钥与真实 webhook 重放、SMTP/LINE/WhatsApp、APAC acquirer/tax/carrier、对象存储、Agent Secret Manager/live connector、Dataset authorizer/audit/export、PostgreSQL RLS/备份恢复等外部 authority；Wise/PayPal 提现保持明确未实现。缺少任一 authority 时系统按上述边界失败关闭，不使用 fake service 换取绿灯。

商城独立发布不注入或启动 Agent：Compose 与 `k8s-shop.yaml` 的 shop-erp 均不配置 `AGENT_SERVICE_URL`；遗留 Agent 审批入口在该模式下会在任何 ERP 读取/写入前 fail closed 返回 `503`。商户开放 API 的商品详情同时核验快照 `tenant_id`，跨租户 ID 一律按不存在返回 `404`。

### Admin 平台管理端（`/admin/`）

Admin 只保留平台级职责，导航见 `webfront/apps/console/src/navigation.tsx`：

| 模块 | 说明 |
|---|---|
| 概览 | 平台总览 |
| 用户 / 成员 | 全部用户、角色、授权/收回平台账号、禁用/启用 |
| 商家 / 店铺 | 入驻审核、冻结/解冻、抽成 |
| 资金 / 提现 | 提现审核、打款/驳回 |
| 支付通道 | 收单通道配置、密钥加密录入、国家/币种选路、连通性自测 |
| Token 计费 | 平台 vs 商家 token 用量、套餐/席位/优惠码 |

平台禁用用户或收回平台管理员权限时，先写入共享 Redis 拒绝标记，再提交授权变更；Platform HTTP/SSE、WebSocket（握手及已连接命令）和电商微服务都会即时拒绝旧 JWT。支付通道变更由 Order 持有事实，Platform 仅通过 DTO RPC 写入 ERP 审计所有者，避免跨库 ORM；审计暂时不可用会记录告警但不会把已成功的通道变更伪装成失败并诱发重试。
| 风控 / 沙箱 / MCP / 编排 | 平台级治理（与 ERP 平台账号模块对应） |
| Eval Registry | 套件 / 运行 / 门禁 / 回归 / 背离（三期 3B） |
| 标注工作台 | 标注任务领取与提交（三期 3B） |
| 开放 API Key | 平台 API Key 签发 / 轮换 |
| 电商运营 | 平台侧商品 / 分类 / 订单 / 券 / 内容 / 博客 |
| 运维 / 日志 / 审计 | 服务器与管道心跳、日志检索、审计回放 |

### 统一埋点（`analytics_events`）

平台内置一套自建埋点管道，替代对第三方 GA 的依赖，统一写入 `analytics_events`：

| 来源 | 说明 | 上报端点 |
|---|---|---|
| 商城买家（`shopfront`） | `page_view` / `search` / 转化漏斗 | `POST /v1/shop/track` |
| 电商工作台商家（技术标识 `erp`） | `page_view` / `login` / `ship` / `purchase` / `ticket` | `POST /v1/erp/analytics/track` |

商城公开埋点先通过 Platform RPC 解析自营租户，再把该权威租户显式绑定到 Order 数据库会话的 PostgreSQL RLS 上下文后写入 `analytics_events`、漏斗与会话表；回归测试固定“解析 → 绑定 → 写入”的顺序，避免接口返回 `204` 却静默丢失买家漏斗。

ERP「数据统计」页的「运营分析」卡片按 7/30 天聚合商家使用行为与买家转化漏斗。

### Token 计费（平台 vs 商家）

- 每个租户的 `billing_accounts` 记录 `monthly_token_quota` 与 `tokens_used`。
- `GET /v1/platform/token-usage` 返回平台自营用量与各商家用量明细，Admin「Token 计费」页直接展示。

---

## 🏗 架构总览

定位：**Agent 运行时基座 + 垂直 X 应用**。基座提供可隔离 / 可审批 / 可计量的 Run 引擎；首个 X App 为跨境多商家电商（catalog / order / erp / support 微服务化）。

### 全站拓扑（Agent 基座 + 电商 X App）

```
┌─ 买家 ──────────────────┐  ┌─ 商家 ────────────┐  ┌─ 平台 ──────────────┐
│ /store/ React SPA        │  │ /erp/ React 产物  │  │ /admin/ React 产物  │
│ shopfront → /store/      │  │ erp.* → /erp/     │  │ admin.* → /admin/   │
└────────────┬────────────┘  └─────────┬─────────┘  └──────────┬──────────┘
             └─────────────────────────┼────────────────────────┘
                                       ▼
                    ┌── api :8000（对外唯一宿主入口）──┐
                    │ 平台面 /v1/auth · runs · stream · │
                    │        billing · platform · site…│
                    │ HTTP 网关（不加载电商实现）：      │
                    │   /v1/shop · /v1/erp · /v1/support│
                    │ 平台静态资源 + /site · /desktop   │
                    └───┬──────────┬──────────┬────────┘
            ┌───────────┼──────────┼──────────┼──────────────┐
            ▼           ▼          ▼          ▼              ▼
      shop-catalog  shop-order  shop-erp  shop-support    agent
       :8000        :8000       :8000      :8000         :8000
       /v1/shop/*    /v1/shop/*  /v1/erp/*  /v1/support/* /v1/agents
       (目录)        (交易)      + /mcp     (工单)         ·models·memories·skills
            │
            ▼
      worker×3 · scheduler · event-relay · audit-writer · risk-consumer
      sandbox-reaper · burn-monitor · billing-reporter
            │
      Platform/Agent-Control/Catalog/Order/Support/ERP PostgreSQL(RLS) · Redis · MinIO
      Kafka(+ZK+Schema Registry)
      Nacos · Flink · Doris(FE+BE) · NewAPI(LLM 网关)
```

| 部署要点 | 说明 |
|---|---|
| **默认入口** | 浏览器只打到 `api:8000`；Compose 内 `api`、四个 `shop-*` 和 `agent` 统一听容器端口 `8000`，服务间通过 Compose DNS / HTTP URL 通信 |
| **服务边界** | `backend/app/main.py` 只挂平台路由与纯 HTTP 网关；不导入 catalog/order/erp/support 的 router、ORM 或业务实现，缺少目标服务时 fail closed；Order 内部运费/税务读取 owner-local 权威表，Catalog 在 Compose/Kubernetes 均显式注入 `ORDER_SERVICE_URL`，展示侧通过 Order RPC 获取相同规则 |
| **进程发现** | 各 `shop-*` / `agent` 独立进程；经 Nacos 注册发现，或用 `*_SERVICE_URL` 显式指定对端 |
| **数据** | platform、agent-control、catalog、order、support、erp 使用六个逻辑/物理 PostgreSQL 权威库；跨域只允许 HTTP RPC / outbox，不允许跨库 ORM；租户表启用并强制 RLS |
| **数据库账号** | 每个商城库的 migration/admin owner 与 runtime 登录分离；runtime 为 `NOSUPERUSER NOBYPASSRLS`，只持有本库表与 sequence 的数据面权限 |
| **商城内部 RLS** | Platform 的店铺创建/申请/查询 RPC 在通过内部令牌后显式绑定目标租户或 service 上下文；生产 runtime 账号保持强制 RLS，不依赖 owner/bypass 权限 |
| **Agent 引擎** | 二期四引擎与三期智能闭环统一归属 `agent` 微服务：`agent/engine`、`agent/execution`、`agent/intelligence`；旧 `backend/app/{engine,execution,intelligence}` 命名空间已删除 |
| **X 应用边界** | 电商唯一物理实现位于 `MAPstore/`：微服务、Commerce Pack、纯电商模型/适配器、ERP/Storefront 源码与构建产物；旧目录与兼容符号链接均已删除，消费者直接使用 `MAPstore.*` |
| **镜像边界** | `agent/Dockerfile` 承载 Agent 实现；`MAPstore/services/Dockerfile.microservice` 使用 catalog/order/support/erp 四个显式 stage，每个镜像只复制本服务、本域模型、contracts 与经启动/支付链路测试覆盖的 `app.infra` 客户端白名单，不复制完整 `backend/app` 或其他商城服务实现 |
| **数据面** | 本机 compose：`doris-fe` + `doris-be` 单节点（[ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md)）；交易面 VPS 与分析数据面分离，商城不依赖 Doris 才能提供基础服务 |

#### 传统电商三端边界

传统电商主链路按用户与事实源分为三端；Agent 与数据中台是扩展能力，不再混入
ERP 的平台管理面。现有 API 和历史深链接暂时保持兼容，后续删除必须以真实云端
流量验证为前提。

| 入口 | 用户 | 负责 | 明确不负责 |
|---|---|---|---|
| **Shopfront `/store/`** | 买家 | 浏览、搜索、购物车、结账、订单与售后入口 | 商家经营配置、平台治理、Agent 配置 |
| **电商工作台 `/erp/`** | 商家员工/商家管理员 | 商品库存、采购供应、订单履约、客户客服、店铺渠道与经营报表 | 平台级成员/风险/沙箱/MCP/Agent 配置；这些入口已从电商工作台自动化页移除 |
| **Platform Admin `/admin/`** | 平台管理员 | 租户与店铺准入、平台治理、计费风险和跨店运营 facade | 直接持有 Catalog/Order/ERP 业务实现或数据库 |
| **Agent Console** | Agent/平台治理人员 | Application、DataSource、Connector、Binding、Policy、Health、Audit | 电商订单、库存、支付等业务事实 |

电商工作台侧边栏按“经营 / 履约 / 客户 / 渠道 / 扩展”分区；数据资产标为只读，
Agent 在电商工作台中改称“自动化任务”，仅展示当前店铺的任务与审批。平台级 Agent
运维统一进入独立 `webfront/apps/agent-console`。

支付通道配置由 Order 服务统一持有：密钥仅加密入库、管理响应只返回掩码，启用通道
禁止直接删除并支持真实 provider 探测；Platform facade 只负责管理员鉴权和脱敏审计。
Compose 会把 `STRIPE_SHOP_KEY` 与独立的 `STRIPE_SHOP_WEBHOOK_SECRET` 显式注入
`shop-order`，由 Order 创建 Checkout Session 并校验 Stripe Webhook 签名；生产值只存
部署环境或密钥系统，不写入镜像、README 或 Git。Stripe 公钥只允许进入前端公开配置。
Order 微服务镜像显式包含 SMTP mailer，并在应用启动阶段加载通知依赖；打包缺失会让
readiness 失败，而不会在订单与库存已经提交后才向买家返回 `500`。
商城 Stripe REST 请求固定在 `2026-07-29.dahlia` API 版本；Checkout 使用动态支付方式
（不硬编码 `payment_method_types`），并带稳定的 `Idempotency-Key` 与
`integration_identifier`，超时重试不会重复建会话。Webhook 使用商城专用签名密钥、
原始请求体验签（含时间窗口与密钥轮换下的多个 `v1`）后才解析；生产密钥优先使用最小
权限的 Restricted API Key（`rk_`），并通过密钥系统注入，禁止写入源码、镜像或日志。
订单只接受 `payment_status=paid` 且带真实 `payment_intent` 的 Checkout 事件，并同时处理
异步支付成功事件，避免未完成付款被履约或把 `cs_` 会话号误当成退款号。
Stripe Checkout webhook 还必须把事件的已付金额与 ISO 4217 币种逐分、逐币种匹配
Order 持久化的 `total_cents`/`currency`；任一缺失或不匹配都会 fail closed，不会置为
`paid`。非 webhook 的历史三参数 `confirm_shop_order` 调用保持兼容。
管理端退款也按订单身份与本次退款后的累计退款位置生成稳定 Stripe `Idempotency-Key`；
远端退款成功而本地事务随后重试时复用同键，下一累计退款位置使用不同键，避免重复退款。
`charge.refunded` 按 Stripe 累计已退额做差额对账，并同步累计可冲减的 DDP 销项税；
订单行锁串行化不同退款事件，防止并发重复冲销台账、领域事件或库存回补。Stripe 原始
charge 总额或累计退款额与订单快照不一致时 fail closed。`charge.dispute.created` 只触发
争议告警；两类事件先以数据库 `(provider, event_id)` 去重，业务处理失败会释放 claim
并返回失败，让 Stripe 按投递策略重试。
退款台账冲回属于退款事务的关键步骤：写入失败会回滚本地退款状态并让 Stripe webhook
重投，禁止在买家已经退款后吞掉异常而永久留下虚高商家余额。Webhook 签名配置允许用
逗号分隔新旧 endpoint secret 做无中断轮换；任一配置值都必须是 `whsec_`，签名有效但
缺少 Stripe event id 的请求仍返回 `400`，不进入业务处理。
继续支付与超时取消触发的 Stripe 主动查单同样要求真实 `payment_intent`，并逐分、逐币种
核对订单；普通退款与迟到付款自动退款都使用稳定幂等键，只有拿到有效退款对象才落本地
退款状态，空响应或错误对象一律失败关闭。

Stripe Dashboard 的商城 webhook endpoint 必须订阅完整事件集：
`checkout.session.completed`、`checkout.session.async_payment_succeeded`、
`charge.refunded`、`charge.dispute.created`。缺少异步支付成功事件会让部分已付款订单
永远停留在待支付；缺少退款或争议事件会让售后与风险对账失真。
支付确认中的商家分账属于非关键副作用，运行在独立数据库 SAVEPOINT 内；结算表缺失或
写入失败只记录告警并回滚该副作用，不会污染支付确认事务、阻断订单置为 `paid` 或支付通知。
分账计提所需的店铺 `store_slug` 与 `commission_rate_bps` 属于 Platform 域；Order
通过 `PlatformClient.seller_shop_by_tenant` 读取不可变快照，单体模式才复用同一会话，
分库生产绝不在 Order 数据库直接查询 `SellerShop`。SAVEPOINT 是故障隔离兜底，不是
跨库读取的正常路径；平台 RPC 不可用时必须告警并阻断上线验证，避免支付成功而商家账未计提。
平台数据库跨区域冷启动可能超过通用 5 秒 RPC 预算，因此 Platform 权威读取使用 10 秒预算；安全的 GET/HEAD 瞬态失败最多有一次有界重试，写请求绝不做传输层自动重试。Catalog 的平台租户/店铺冷缓存使用 single-flight，将同一进程的并发首次请求合并为一次权威 RPC；API→Catalog 的公开商城读取外层预算为 15 秒，避免 Catalog 最终成功但网关提前返回 `503`。
Stripe 公网入口到 Order 的支付回调使用 15 秒端到端预算；其他商城内部 RPC 仍保持 5 秒快速失败。
支付成功邮件与售后/低库存/争议通知由 Order 服务统一持有 SMTP mailer：游客直接使用订单
快照中的 `guest_email`，登录买家通过 Platform 的 `user_brief` RPC 获取邮箱。生产环境的
`shop-order /readyz` 会以不泄密的原因码校验 SMTP host、sender、端口、认证配对及管理员
收件人；缺失或不完整时返回 `503`（`component=smtp`、`release_blocker=smtp_configuration`），
不进入流量池。已配置后的瞬时投递失败仍是支付后的非关键副作用，但只记录不含收件人/正文
的订单级告警，不能把“未配置”伪装成成功。

独立 `shop-erp` 镜像的领域事件 outbox 只负责把 `inventory.adjusted` 等事件可靠发布到
Redis，并将行推进为 `published`；它不会导入或调用 `agent_dispatch`，也不会创建
`ErpAgentRun`。这样 ERP 在不含 Agent 包的生产容器中仍可正常发布事件。单体/默认角色仍
保留原有 Agent 事件分发语义；该边界由
`backend/tests/test_shop_erp_standalone_boundary.py` 验证。

Agent 决策结算由 PLATFORM 持有：结算器在同一事务写入 `DecisionOutcome` 与
`decision_outcome_event_outbox`，不再把 `ErpOutboxEvent` ORM 塞进 Platform session。
后台 relay 先提交 claim 再调用 ERP 内部 RPC，失败指数退避、重试耗尽进入 `dead`，进程
中断后的 `processing` claim 五分钟后可恢复；ERP 以租户和稳定幂等键落自己的 outbox，
因此“远端已提交但响应丢失”也不会重复发布业务事件。

Catalog 库存调整以 `(tenant_id, idempotency_key)` 的数据库收据与库存更新组成同一事务，
不依赖易丢失的 Redis `SETNX`。完全相同的请求可安全重放，请求体冲突返回 `409`；商品、
SKU 与父商品租户不一致返回 `404`。Order 的扣减、取消回补与售后回补均传递租户和稳定
操作键。Checkout 另由 `checkout_sagas` 持久化协调：任何 Catalog/Stripe 副作用前先提交
意图，后台 worker 或内部维护接口会重放库存意图、查询并过期未付款孤儿 Stripe Checkout，
对已付款孤儿使用稳定幂等键退款，再释放库存。无法安全确认补偿结果的非 Stripe 通道进入
`manual_review`，禁止盲目回补或假成功。

ERP 发货使用 `erp_fulfillment_sagas` durable saga：先提交发货意图，再分步推进 ERP
库存 movement 与幂等 Order shipment；失败由 worker 从已提交步骤恢复，避免跨库双提交
窗口和重复出库。movement ref 包含订单、订单行、商品、variant 与操作标识；首次 ERP
镜像使用当前 Catalog 快照初始化，后续由可靠库存事件推进，不重复应用历史变更。Order
同时提供仅平台管理员可用的 ERP 库存 outbox 查询与安全重放接口；已发送记录保持幂等，
处理中记录拒绝并发重放。隔离的 `shop-erp` 镜像显式复制 saga 模型模块，部署边界测试会
阻止“本机测试通过、容器启动时缺模块”的发布回归。

履约不再固定取默认仓。商家可在 ERP「物流与履约 → 订单规则」按国家、币种、订单金额、
商品/SKU 与总件数配置白名单条件，并用数字优先级指定承运商和/或仓库；全部条件使用 AND，
首个命中规则生效。建批次时会把规则 ID、物流和仓库分配固化到批次行并写同事务审计，规则
后续编辑不会改变已进入仓库作业的批次。未指定仓库时，发货按目的地区域、仓库优先级和
整包可用库存选择一个能完整履约的仓；重复 SKU 先聚合数量，不能以“单行都够”绕过整包
库存校验。规则指定仓停用/缺货或没有任何单仓能完整履约时返回 `409`，不创建会无限重试的
错误出库意图；尚未分仓的 Catalog 库存只在该 SKU 没有任何 ERP 仓存行时参与首次分配。

RMA 验收入库按订单的卖家租户回补 Catalog，只回补实际收到且判定可二次销售的数量；
同一操作同时写入 Order 持久化 ERP 库存 outbox，RPC 重试依靠稳定 return 操作键去重，
避免买家租户误用于商品归属而返回 404，也避免 Catalog 与 ERP 库存投影分叉。

所有六个应用容器区分 `/healthz` 存活探针和 `/readyz` 就绪探针：后者按服务逻辑库执行 `SELECT 1` 并检查 Redis。Compose 与 Kubernetes 的 readiness/healthcheck 均使用 `/readyz`，liveness 保持 `/healthz`；生产 `TrustedHost` 除公网域名外显式允许 compose/Kubernetes 内部服务 DNS 名，保证服务间 RPC 不会被 Host 校验误拒绝。

前端 CI 分别安装平台与 `MAPstore/webfront` 两个 workspace 后执行类型检查及三端构建；
两个 workspace 的所有应用统一使用 `react-router-dom` 7.18.2（与 React 18
兼容），锁文件必须同步更新；发布前分别执行 `npm audit --omit=dev`，生产依赖审计
必须为零漏洞。
`webfront/package-lock.json` 同步纳入 `apps/agent-console` workspace，发布门禁使用 `npm ci` 验证锁文件与 workspace 清单一致。
Admin 与电商工作台总览默认继续以 Registry/ADS 为主路径；微服务镜像显式打包 Metric Registry 运行时。如生产 ADS/DWS 未备齐，只能显式设置 `ANALYTICS_DATA_API_ENABLED=false` 且 `ANALYTICS_PG_FALLBACK_ENABLED=true` 进入迁移期 PG 直读，避先等待必然失败的 Doris 查询；不允许静默降级。
迁移期 `/v1/platform/overview` 的租户、用户、禁用用户、运行和 token 计数在一次
平台库 `SELECT` 中完成（标量子查询保持原统计口径），避免跨区 Neon 的多次顺序往返；
商城 Catalog/Order 聚合仍按各自服务边界调用，接口返回契约不变。
Kubernetes 发布门禁对 `shop-catalog`、`shop-order`、`shop-support`、`shop-erp` 全部执行
镜像固定、rollout 等待和服务内健康烟测，避免电商工作台漏发。ERP 生产构建把 React 与
TanStack Query 拆为稳定 vendor chunk，避免单个入口包超过 Vite 的 500 kB 发布告警。

VPS 生产发布执行 [`backend/scripts/shop_release_gate.sh`](backend/scripts/shop_release_gate.sh)，
门禁优先使用项目 `.venv-test` 解释器（也可通过 `PYTHON` 显式指定），并在运行测试前硬性要求 Python 3.10+，避免系统旧 Python 造成假失败。
公网烟测默认使用 5 秒连接超时、30 秒单请求上限和 2 次全错误重试（可通过 `SHOP_CONNECT_TIMEOUT_SECONDS` / `SHOP_REQUEST_TIMEOUT_SECONDS` / `SHOP_CURL_RETRIES` 收紧），网络异常会可控失败而不会无限挂起发布任务。
必须显式提供 `SHOP_BASE_URL`、生产公开商城 `SHOP_PUBLIC_URL`、`STRIPE_SHOP_KEY` 和
`STRIPE_SHOP_WEBHOOK_SECRET`、`SMTP_HOST`、`SMTP_FROM` 与 `PLATFORM_ADMIN_EMAILS`；
`SMTP_PORT` 默认为 465 但必须是 1–65535 的整数，SMTP 用户名与密码必须成对出现。
HTTPS 生产目标若缺少公开商城 URL，或 URL 指向
`localhost`/回落到 `BILLING_PUBLIC_URL`，门禁直接失败，不会降级为仅构建检查。
Checkout 回跳统一生成 `/store/orders`（成功）和 `/store/cart`（取消）；仅本地开发保留
`BILLING_PUBLIC_URL/desktop/#/orders` 默认值。
线上烟测按“`/v1/shop/zones` 非空且每个分区有国家 → 可售商品及其可售 SKU（有规格时）→ `/v1/shop/quote`
成功且金额自洽 → 同一国家/币种的 `/v1/shop/payment-methods` 至少包含一个 `kind=online`
且 `cod=false` 的方式”顺序校验；空配送分区、无可售商品、试算失败、无在线收单方式或
非法 JSON 均直接阻断发布。
当前上线基线是 22 种商城语言与跨区域配送分别验收：语言门禁逐一校验所有 locale 的
导航、购物车、结账与 DDU/DAP 关键文案；配送门禁要求美国独立 tracked standard 区和
批准的跨区域 launch 市场区无国家码重叠。门禁会对
`US/CA/GB/DE/JP/SG/AU/BR/ZA/AE` 分别验证可追踪报价、1–35 个工作日内的有效时效、
在线非 COD 支付方式，以及 `DDU` 且 `collected=false` 的税费声明。跨区域经营默认值为
USD 19.99 基础运费、首 500g 后 USD 8/kg、满 USD 199 且不超过 2kg 免邮、2 个工作日
处理加 8–22 个工作日运输；这是参考 DHL eCommerce 跨境 tracked standard 与保守
长距离时效的可逆启动值，不等于承运商保证。Store 元数据只声明“支持目的地”，并扫描拒绝
“所有地区必达、190+/220+、预付关税/税费”等假声明；找不到税务规则时保持 `DDU`，不能伪装为已代收零税费。
经营基准来源：DHL eCommerce 官方的
[International Shipping Services](https://www.dhl.com/us-en/home/ecommerce/shipping-services/international-shipping-services.html)
给出 Europe/Canada 4–8 工作日、rest-of-world 8–14 工作日及 DDU 税费到付边界；本站把
长距离上限放宽到 22 工作日。Stripe 官方
[Supported currencies](https://docs.stripe.com/currencies) 说明卡支付可覆盖 135+ 展示币种；
当前商品仍以 USD 展示，具体本地支付方式由 Checkout 按买家国家和账户资格动态显示。
源码契约测试从测试文件位置解析仓库根目录，不依赖调用者当前工作目录，保证本机、CI 与生产门禁执行同一组检查。
订单到 Checkout Session 的成功路径与缺少支付配置时的回滚由
`backend/tests/test_shop_release_gate.py` 在隔离测试库中验证，不向生产经营库写入烟测订单；
并按 [`商城生产发布门禁`](docs/phase2/runbooks/shop-production-release.md) 留存迁移、四库 RLS、
异机备份/恢复演练和支付 sandbox 全链路证据。

| 组件 | 职责 |
|------|------|
| **api** | REST + SSE/WS + JWT 多租户；平台管理面与平台静态资源；以 HTTP gateway 转发公开电商和管理 facade，不持有商城数据库凭据 |
| **shop-catalog / shop-order / shop-erp / shop-support** | 商品目录 · 交易履约 · 商家后台 · 客服工单 |
| **agent** | Agent 能力面：agents / models / memories / skills，以及 Run / Workflow / Eval / Experiment / RSI API |
| **worker** | Agent 服务的执行进程，从 `agent.execution.worker` 消费 Run 队列（compose replicas=3） |
| **scheduler** | 卡住 Run 恢复、审批过期、paused Run 自动 requeue |
| **event-relay / audit-writer / risk-consumer** | Kafka 事件分流、审计落库、风控评估 |
| **Flink** | 1 分钟窗口 7 指标聚合 → `risk-metrics`（JSON）；`flink-submit` 自动提交；默认 checkpoint 写 MinIO（`s3://map-flink-checkpoints/`） |
| **Doris** | 分析仓（事实 / ODS / DWD / MV）；routine load 消费 JSON topic；查询走 `app.analytics`（强制 tenant/env 谓词） |
| **sandbox-reaper** | 清理过期沙箱 |
| **burn-monitor / billing-reporter** | 预算燃烧率、Stripe 用量上报 |
| **nacos / new-api** | 配置与服务注册（可关）；LLM 网关 |

### Agent 引擎子系统（内嵌自动化）

下图仅为平台内嵌的 **AI Agent 运行时**（非整站唯一架构）。电商三端与微服务见上节。

![Agent 引擎架构（平台子系统）](WechatIMG451.jpg)

```
┌────────────────────────────────────────────────────────────────────────┐
│ 用户入口   工作台 · 审批 · 实时查看 · 产物下载 · ERP Agent / 导购对话        │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 接入层     JWT鉴权 → Tenant解析 → Workspace校验 → Message/Run创建 → SSE/WS  │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 业务域层   Tenant · Workspace · Session · Message · Run · RunEvent ...     │  ← 全表 tenant_id
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 调度层     Agent Run Queue → Scheduler → Distributed Lock                  │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 执行层     Agent Worker  →  Runner / Agent Loop                            │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ Runtime层  Agent · ModelRouter · Tools · Handoffs · Guardrails · Approval  │
│            Sandbox：gVisor Pod · Browser · Sidecar · exec API              │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 平台服务   Skill · Approval · Sandbox · Artifact · Usage · Policy · Billing │
└────────────────────────────────────────────────────────────────────────┘
                                   │
┌────────────────────────────────────────────────────────────────────────┐
│ 基础设施   PostgreSQL(RLS) · Redis · MinIO · Kafka · Flink · Doris · Compose（交易面 VPS 分服务） │
└────────────────────────────────────────────────────────────────────────┘
```

---

## ☁️ 免费云服务映射

架构组件全部可映射到免费额度云服务，零成本即可跑起完整平台：

| 组件 | 免费云服务方案 | 免费额度 |
|------|--------------|---------|
| 🗄 数据库 | Neon / Turso / Postgres | 每月 10 亿读写免费 |
| 📦 对象存储 | Cloudflare R2 / S3 / MinIO | 10GB 存储 + 100 万次读免费 |
| 📡 消息队列 | Redpanda / Kafka | 免费层 100MB/s 吞吐 |
| 📈 监控日志 | Axiom / Logtail | 每月 100GB 免费写入 |
| 👤 用户认证 | Supabase / Clerk | 月活 1 万内免费 |
| ⚡ 缓存 | Upstash | 每天 10k 请求免费 |

> 对应关系：PostgreSQL(RLS) → Supabase/Neon，Redis 事件总线与缓存 → Upstash，
> 产物存储 → Cloudflare R2，官网/静态页 → Cloudflare Pages。
> API / Worker / Scheduler 等常驻进程仍需一个容器宿主（任意免费 VPS 或
> 容器服务即可，见 `docker-compose.yml`）。

---

## 🔄 核心执行链路（8 步）

```
①发消息 → ②鉴权/权限 → ③创建Run并入队 → ④Worker启动Runner → ⑤模型推理
                                                                    ↓
⑧结果回填(Artifact/Usage/Events) ← ⑦审批/沙箱执行 ← ⑥ToolCall→Guardrails/Policy
```

| # | 步骤 | 实现要点 | 代码位置 |
|---|---|---|---|
| ① | 用户发消息 | 控制台 / REST / WebSocket | `app/api/routes_run.py` |
| ② | 鉴权与权限 | JWT(kid 轮换) → TenantMember → Workspace + RLS | `app/api/deps.py` |
| ③ | 创建 Run 入队 | 事务落库 → Kafka/Redis（按 tenant 分区有序） | `app/scheduling/queue.py` |
| ④ | Worker 启 Runner | 消费组 + 分布式锁 + XAUTOCLAIM 故障接管 | `agent/execution/worker.py` |
| ⑤ | 模型推理 | 成本评分选路 → 熔断 failover → 流式 delta | `app/runtime/model_router.py` |
| ⑥ | ToolCall 守卫 | AST 危险命令 + SSRF + 租户策略 + 预算预占 | `app/runtime/guardrails.py` |
| ⑦ | 审批/沙箱执行 | HITL 阻塞 + gVisor Pod exec（容器复用） | `app/runtime/sandbox.py` |
| ⑧ | 结果回填 | Message 落库 + 摘要/记忆写入 + Artifact + Usage + 事件广播 | `agent/execution/runner.py` |

---

## ⭐ 核心能力

> **基座优先，应用其上**：MAP 先建成可隔离 / 可审批 / 可计量 / 可观测的 **AI Agent 运行时基座**，再在其上落地垂直 **X 应用**。当前首个 X 应用是跨境多商家电商（Shopify 式三端）；电商复用同一套租户、审批、预算、审计与 Run 编排，而不是反过来。

### A. Agent 基座（平台内核）

<table>
<tr><td width="50%" valign="top">

### 🔐 多租户隔离（4 层）
- **应用层**：ORM / API 自动注入 `tenant_id`
- **数据库**：PostgreSQL Row-Level Security 兜底
- **网络**：Sandbox NetworkPolicy 按租户隔离（K8s 模式）
- **配额**：Redis Lua 原子预占三级预算

### 📦 安全沙箱（3 后端可切换）
| 后端 | 隔离 | 场景 |
|---|---|---|
| `k8s+gVisor` | 内核级 | 沙箱后端选项（现网未启用，T-BIZ4） |
| `docker` | 容器级 | 单机 |
| `local` | 进程级 | 开发/CI / 现网 VPS 默认 |

### 🤖 多 Agent 编排
- Handoff 栈式交接
- Agents-as-Tools 子代理
- 检查点崩溃续跑 + pause/resume

### 🧠 Agent 记忆
- `session_summaries` 滚动会话摘要
- `memory_items` 四级作用域：`user` / `workspace` / `session` / `run`
- Runner 自动注入摘要 + 检索记忆
- 工具：`memory_search` · `memory_write` · `memory_update` · `memory_forget`
- REST：`/v1/memories` CRUD + 关键词检索（embedding 可选）

三期 3C5 另有一个本地、离线的 Memory/RAG optimization seam：它消费当前
Runner `retrieval.result` 信号形状，复用 Context/Memory/RAG 的离线 optimizer，
在 tenant/env scoped evidence、现有 `gate_change()`（全量 held-out）与独立人审后只生成 `shadow` draft 和
可回退 baseline，不会修改 Runner、检索 k/threshold 或任何真实流量。证据见
[`batch3C5-memory-rag-optimization-verification.md`](docs/phase3/evidence/batch3C5-memory-rag-optimization-verification.md)，
状态为 **PARTIAL**：真实 relevance authority、OptimizationJob 持久化、影子流量
和生产观察窗均未运行。

### 📚 Skill 目录与导入
- 内置精选目录（OpenAI / Anthropic 官方 Skill）
- HTTPS `SKILL.md` 安全拉取 + frontmatter 解析
- 预览后安装，同名冲突 HTTP 409
- 控制台配置页一键安装

</td><td width="50%" valign="top">

### 💰 成本智能
```
有效成本 = 名义成本/(1-失败率) + 延迟惩罚
```
- 跨 Worker Redis 共享 EWMA
- ε-greedy 探索 + 熔断 failover
- **三级预算硬熔断**（run / 租户日 / 平台日）
- EWMA 烧钱预测 → 三级告警

### 🛡 风控引擎
- AST 白名单 DSL（拒绝注入）
- Redis pub/sub **秒级热更新**
- 4 类动作：throttle / flag / pause / notify
- cooldown 去重 + dry-run 回放

### 📊 全链路可观测
- RunEvent 全量审计（Kafka→PG 幂等）
- 分析事实 Kafka JSON → Doris（routine load）
- OpenTelemetry Tracing
- 管理员审计回放 + 路由仪表盘

### 💳 平台计费（Stripe）
阶梯 metered · 多币种 · 优惠券 · **双订阅模型**（年付 licensed ↔ 月付 metered）· 席位 proration

</td></tr>
</table>

#### 🔁 Run 状态机

```
queued ──► running ──► awaiting_approval ──► running
   ▲          │  │                            │
   │          │  └──────► paused ◄────────────┘
   │          │             │
   │          │   (resume: paused ──► queued 重新入队)
   │          ▼             ▼
   └──────  completed / failed / cancelled
```

- **CAS 状态变更**（`WHERE status=from`）→ Worker 与风控并发安全
- **安全点暂停**：仅在 iteration 边界 / 审批间隙截停，保证检查点自洽
- **PAUSED 是正常出口**：Worker ack 不进 DLQ，不污染失败率 EWMA

### B. 垂直应用 · 跨境电商（首个 X App）

在 Agent 基座之上落地的经营面：多商家开店卖货、买家跨店采购；经营动作可升级为可审批的 Agent Run（补货、履约异常、采购巡检等）。

<table>
<tr><td width="50%" valign="top">

### 🛒 买家商城（Storefront）
- 入口 `/store/`：React SPA，游客亦可下单
- 商品 / 分类 / 购物车 / 优惠券 / 地址簿
- Stripe + Waffo 支付；运费分区与库存原子扣减
- 约 22 语种 i18n、SEO（JSON-LD / sitemap / SSR 兜底）

### 🏪 商家 ERP
- 入口 `/erp/`：租户级唯一经营工作台
- 商品 · SKU · 仓存台账 · 采购 PO · 履约发货
- 刊登 / 搬家任务、营销券、售后审批、客服工单
- **Agent 运营**：库存补货、已付未履约、供应商情报 → 走基座 Run / 审批

</td><td width="50%" valign="top">

### 🛠 平台治理（Admin）
- 入口 `/admin/`：租户与商家治理、风控与运维看板
- 不承载租户日常卖货（卖货在 ERP）

### 📦 电商微服务边界
| 服务 | 职责 | 物理数据库 | 跨域方式 |
|---|---|---|---|
| `shop-catalog` | 分类、商品、规格、评价、内容/SEO | `shop_catalog` | Catalog internal HTTP API |
| `shop-order` | 下单、支付、退款、运费、券、履约 + 商城运营 `/mcp` | `shop_order` | Order internal HTTP API + outbox |
| `shop-erp` | 商家后台、采购/库存、渠道、CRM 销售、营销控制面 + ERP `/mcp` | `shop_erp` | ERP internal HTTP API + outbox |
| `shop-support` | 客服工单、SLA | `shop_support` | Support internal HTTP API |

平台 API 只保留认证、授权和 HTTP facade；它不加载上述服务的 router/ORM，
也不持有四个商城数据库凭据。每库由 `*_admin` 执行 schema 迁移，应用只使用
`*_runtime`（`NOSUPERUSER`、`NOBYPASSRLS`）。旧 volume 的 bootstrap 账号升级
流程见 `backend/deploy/bootstrap-shop-db-admin.sql` 与
`backend/deploy/upgrade-shop-db-runtime-role.sql`。

### 🔗 卖货主路径
`注册开店 → 上架 → 收款 → 履约 → 售后`；支付/取消/webhook 防资损（预检、复活、退款对账）

</td></tr>
</table>

---

## 🛠 技术栈

| 层 | 选型 |
|---|---|
| **API** | FastAPI · JWT(kid 轮换 + refresh rotation) · SSE · WebSocket |
| **数据库** | PostgreSQL 16 · SQLAlchemy async · **Alembic 迁移** · **RLS** |
| **缓存/锁/队列** | Redis 7（分布式锁 / 配额 / pub-sub 桥接） |
| **事件总线** | Kafka + Schema Registry / Avro + DLQ（可降级 Redis） |
| **流计算** | Apache Flink（1 分钟窗口 7 指标 → `risk-metrics` JSON） |
| **分析仓** | Apache Doris 4.0（本机 compose 单节点 FE+BE；routine load / PG 批同步） |
| **沙箱** | `local` / `docker` / `k8s+gVisor` 三后端；现网交易面按 T-BIZ4 走 VPS compose（默认 `local`） |
| **对象存储** | S3 / MinIO |
| **模型** | 多 Provider（OpenAI / Anthropic / vLLM）+ 成本选路 + 熔断 |
| **计费** | Stripe |
| **可观测** | OpenTelemetry + RunEvent 审计 + Doris 分析仓 |
| **前端（平台端 + X 应用）** | Vite + React + TypeScript + Tailwind；平台 Admin 仅提供跨租户治理、电商监管与系统运维，不承载 Agent 配置/运行/工作流/MCP/评测；平台端源码在 `webfront/`，电商 ERP/Storefront 源码在 `MAPstore/webfront/`，构建产物分别由后端以绝对静态目录托管 `backend/app/static/admin/` 与 `MAPstore/static/{erp,store}/`，不依赖启动 cwd。|
| **前端（官网/条款/desktop）** | 静态 HTML，后端 `StaticFiles` 托管；官网 `/site/` 提供多语言产品叙事、Agent 工作流示意、跨产品入口、canonical / Open Graph / JSON-LD 与同源 SVG 产品图标 |

---

## 🚀 快速开始

### 前置要求

- Docker & Docker Compose v2
- Python 3.12+（本地开发可选）
- 运行 Agent 需配置 **OPENAI_API_KEY**（或自定义 Provider）

### 60 秒启动（本地 mock 沙箱，默认 Redis 事件总线）

`.env.example` 默认 `SANDBOX_BACKEND=local`、`EVENT_BUS=redis`，**无需 Kafka 即可跑通对话**。

```bash
git clone https://github.com/QiShengZhao/MAP.git && cd MAP
cp .env.example .env
# 编辑 JWT_SECRET（≥32 字节）、OPENAI_API_KEY

# 1. 基础设施 + 核心服务
docker compose up -d postgres redis minio api worker scheduler sandbox-reaper

# 2. 初始化数据库（Alembic 建表 + 启用 RLS）
docker compose --profile tools run --rm db-migrate
# 等价于：alembic upgrade head
```

| 服务 | 地址 |
|---|---|
| 🖥 控制台 | http://localhost:8000 |
| 📖 API 文档 | http://localhost:8000/docs |
| ❤️ 健康检查 | http://localhost:8000/healthz |
| 🗄 MinIO Console | http://localhost:29001（minioadmin / minioadmin） |

> **宿主端口**（容器内端口不变，容器互访仍用服务名）：Postgres `5433`、Redis `6380`、MinIO `29000/29001`、Nacos `18848/19848`、Kafka `19092`。原因见 [ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md)。

### 完整模式（Kafka + Flink + Doris + 事件消费者）

```bash
docker compose up -d
docker compose --profile tools run --rm db-migrate
```

| 服务 | 地址 |
|---|---|
| 🌊 Flink UI | http://localhost:8082 |
| 📋 Schema Registry | http://localhost:8081 |
| 📊 Doris FE HTTP / MySQL | http://localhost:8030 · `localhost:9030` |
| 🗄 MinIO API / Console | http://localhost:29000 / http://localhost:29001 |

> `flink-submit` 会在 JobManager 就绪后自动提交 `risk-metric-aggregation` 作业。Doris 表与 routine load 由 `backend/analytics/` 脚本创建（见该目录 DDL / ingest）。

### 第一次使用

```
1. 打开控制台 → 注册租户（自动成为 owner）
2. 登录（多租户时选择租户）→ 选择工作区 → 输入任务 → Ctrl+Enter 发送
3. (admin) 风控页：规则 CRUD / dry-run / 暂停管理
   运维页：Run 列表 / 审计时间线 / 模型路由 / 沙箱
   配置页：Policy / Agents / Skills（目录安装）/ Billing
```

### 本地开发（Python 热重载）

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
cp .env.example .env

# 改 DATABASE_URL / REDIS_URL / S3_ENDPOINT 为 localhost（宿主端口，不是容器内端口）
docker compose up -d postgres redis minio
cd backend
DATABASE_URL=postgresql+asyncpg://agent_admin:agent_admin@localhost:5433/agent_platform \
  python scripts/init_db.py

# 后端代码在 backend/ 下运行，根目录 agent 包通过 PYTHONPATH 注入
PYTHONPATH=.. uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload   # 终端 1
PYTHONPATH=.. python -m agent.execution.worker                          # 终端 2
PYTHONPATH=.. python -m app.scheduling.scheduler                        # 终端 3
```

### 数据库迁移

```bash
cd backend
alembic current                    # 以目标数据库实际状态为准
alembic heads                      # 当前仓库应为单头：0178
alembic history                    # 0001 初始 schema → … → 0178 fulfillment carrier fallbacks
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

> 迁移使用同步 `psycopg2`；应用运行时仍用 `asyncpg`，`DATABASE_URL` 在 `alembic/env.py` 中自动转换。
> `alembic/env.py` 会显式注册仓库根目录与 `backend/` 导入根，因此从仓库根、`backend/`、CI 或迁移容器执行时都能一致加载 `MAPstore`、`agent` 与 `app` 模型，不依赖调用终端预设 `PYTHONPATH`。
> PostgreSQL 按 revision 分事务执行迁移，避免多次全表重放 RLS 时把整条迁移链的 relation locks 一直持有到 `head`、耗尽默认 `max_locks_per_transaction`；每个已完成 revision 都以 Alembic 版本号作为可审计前滚边界。
> 已拆分的 Catalog / Order / Support / ERP 物理库由 `scripts/split_databases.py migrate` 做归属表增量演进；对已有数据表新增必填列时，会在同一事务内按模型列类型编码默认值（包括 JSON、日期等）完成回填，再设置 `NOT NULL`。缺少安全默认值且存在历史行时迁移会失败关闭，不能用隐式 `NULL` 绕过模型约束。`schema-prune` 只使用显式的 `*_DATABASE_ADMIN_URL` 执行 DDL，运行时账号保持 DML-only，不能借发布工具取得删表权限。
> 生产环境需为运行时角色执行 `backend/deploy/postgres-init.sql`（CI 与 compose 已包含）；可用 `python scripts/check_rls.py` 验证 RLS 不可绕过。
> 历史 `0037` 的 ERP 部分唯一索引及 `0113` 的 lineage 唯一约束均兼容 `0001` 已按当前模型预建对象的空库路径：存在时幂等复用，不存在时按历史迁移补齐；因此从空库执行完整迁移链与目标 PostgreSQL 前滚可使用同一迁移语义。

---

## 📂 项目结构

> ### ⚠️ AI / Agent 强制约定（不可跳过）
>
> **凡改动本仓库的目录布局、模块边界、入口文件、微服务拆分、前端应用位置、迁移 head、部署拓扑、或关键路径语义时，必须在同一变更中同步更新本节「项目结构」与「🏗 架构总览」。**
>
> - 新增 / 删除 / 重命名目录或关键文件 → 立刻改本节树与注释
> - 职责迁移（如 API 从 `backend` 迁到 `MAPstore/services/*`）→ 立刻改边界说明、路径注释与架构拓扑图
> - 服务端口 / compose 拓扑 / 三端入口变化 → 立刻改「🏗 架构总览」
> - **任何代码、测试、迁移、配置、构建或部署变更，都必须在同一变更中同步更新 `README.md`**；即使目录结构未变，也要更新相关状态、能力、API、验证或部署说明
> - **禁止**只改代码、让文件说明滞后；未同步更新视为未完成
> - 提交前必须检查：只要暂存区含代码类变更，暂存区就必须同时包含 `README.md`
>
> 权威位置：`README.md` →「📂 项目结构」+「🏗 架构总览」。Cursor 规则见 `.cursor/rules/readme-structure-sync.mdc`。

<details>
<summary><b>点击展开完整目录树</b></summary>

```
MAP/                                # Monorepo 根（部署编排与文档）
├── backend/                        # 🖥 总后端（FastAPI API / Worker / Scheduler / 基础设施）
│   ├── app/
│   │   ├── main.py                    # FastAPI 入口 + 静态资源托管
│   │   ├── config.py                  # 全配置 + 生产环境强校验
│   │   │
│   │   ├── infra/                     # 基础设施层（db / redis / object_storage / cache / AI·社交爬虫 UA …）
│   │   ├── domain/                    # 平台/共享领域模型；纯电商模型仅位于 MAPstore/backend/domain
│   │   │
│   │   ├── api/                       # 接入层（deps + 26× routes_*.py）
│   │   │   ├── deps.py                #   JWT → Tenant → Workspace
│   │   │   ├── routes_auth.py · routes_run.py · routes_stream.py · routes_ws.py
│   │   │   ├── routes_approval.py · routes_artifact.py · routes_usage.py
│   │   │   ├── routes_skill.py · routes_agent.py · routes_policy.py · routes_memory.py
│   │   │   ├── routes_sandbox.py · routes_billing.py · routes_admin.py · routes_risk.py
│   │   │   ├── routes_internal.py     #   Sidecar 回调
│   │   │   ├── routes_platform.py · routes_platform_ops.py · routes_platform_agent.py
│   │   │   ├── routes_agent_accounts.py · routes_eval.py · routes_annotation.py
│   │   │   ├── routes_mcp.py · routes_workflow.py · routes_workspace.py
│   │   │   └── routes_seo.py          #   sitemap / SSR 商品页 / llms.txt
│   │   │
│   │   ├── scheduling/                # 调度层（queue · lock · scheduler）
│   │   ├── runtime/                   # 模型路由 / 预算 / 沙箱 / 防护
│   │   ├── eventbus/                  # Kafka 事件总线（relay / audit / risk / dlq）
│   │   ├── risk/                      # 风控规则引擎（expression · engine）
│   │   ├── platform_services/         # 策略 / 用量 / 计费 / Artifact（不含电商适配）
│   │   ├── security/                  # JWT 轮换 · headers · 限流 · 密码 · SecretBox
│   │   ├── observability/             # Tracing 等
│   │   ├── packs/                     # 平台 Domain Pack（Commerce Pack 仅位于 MAPstore）
│   │   ├── analytics/                 # 分析查询服务层（强制 tenant/env 谓词；3I Data API 地基）
│   │   ├── i18n/                      # 站点文案（site_texts）
│   │   │
│   │   └── static/                    # StaticFiles 以 main.py 绝对路径托管（不依赖启动 cwd）
│   │       ├── admin/                  #   平台管理控制台（React，webfront/apps/console 产物）
│   │       ├── billing/ · pricing/ · privacy/ · terms/ · site/ · desktop/  # site 含产品 SVG 图标与多语言官网模板
│   │       ├── css/ · js/             #   共享样式与脚本
│   │       └── robots.txt
│   │
│   ├── alembic/                       # 数据库迁移
│   │   ├── env.py
│   │   └── versions/
│   │       ├── 20250611_0001_initial_schema.py
│   │       ├── ……                       #   中间版本（RLS / 记忆 / 电商 / 履约 / ERP merge …）
│   │       ├── 20260819_0127_experiment_platform.py      #   实验平台
│   │       ├── 20260819_0128_experiment_execution.py     #   Shadow / Report 落表
│   │       ├── 20260819_0129_order_erp_stock_outbox.py   #   订单库存 outbox
│   │       ├── 20260819_0130_order_domain_events.py      #   订单领域事件
│   │       ├── ……                                        #   后续平台/电商/ERP 演进
│   │       ├── 20260830_0170_marketing_audience_flow_reliability.py # Campaign/Flow 可靠性
│   │       ├── 20260830_0171_crm_contact_merge.py        #   CRM 联系人合并 lineage
│   │       ├── 20260831_0172_outcome_event_relay.py      #   Platform→ERP 决策结算可靠 relay
│   │       ├── 20260831_0173_model_route_policies.py     #   模型路由权重/回滚 authority
│   │       ├── 20260831_0174_billing_webhook_receipts.py #   Waffo 订阅回调持久回执
│   │       ├── 20260901_0175_crm_deal_pipelines.py       #   CRM 多销售管道与阶段
│   │       ├── 20260901_0176_fulfillment_routing_rules.py #   履约路由规则与批次分配
│   │       ├── 20260901_0177_marketing_provider_feedback_receipts.py # provider feedback 回执账本
│   │       └── 20260902_0178_fulfillment_carrier_fallbacks.py #   承运商有序备用通道（当前 head）
│   ├── analytics/                     # 三期数据面（与 app/analytics 查询层分开）
│   │   ├── ddl/                       #   000 库 → 007 冷热策略（维/事实/ODS/DWD/MV）
│   │   ├── ingest/                    #   routine_load · pg_sync · domain_events_bridge
│   │   ├── doris/ (fe.conf · be.conf)
│   │   └── doris_client.py
│   ├── sidecar/ (watcher.py · Dockerfile)
│   ├── browser/Dockerfile             # Headless Chromium
│   ├── sandbox/Dockerfile             # 沙箱主镜像
│   ├── flink/ (Dockerfile · risk_job.py · metrics_transform.py · configure-flink.sh)
│   ├── scripts/ (init_db.py · init_stripe.py · seed_shop.py · check_rls.py · rotate_channel_secrets.py · …)
│   ├── deploy/ (k8s.yaml · k8s-local.yaml · k8s-shop.yaml · gvisor-runtimeclass.yaml · postgres-init.sql)
│   ├── tests/                         # pytest + fakeredis + aiosqlite
│   ├── requirements.txt · requirements-dev.txt · requirements-flink.txt
│   └── alembic.ini · pytest.ini
│
├── agent/                         # 🤖 智能体微服务（二期四引擎 + 三期智能闭环的唯一实现）
│   ├── main.py                        # Agent API 入口（定义/记忆/技能/执行/工作流/Eval/Experiment/RSI）
│   ├── __init__.py                    # 对外能力入口（AgentRegistry / ToolRegistry / MemoryService …）
│   ├── Dockerfile · requirements.txt  # 独立 Agent 镜像；包含共享平台层与 Commerce Pack
│   ├── runtime/ (agents.py · state.py · tools.py)
│   ├── memory/service.py              # 会话摘要 + 长期记忆
│   ├── skills/ (catalog.py · importer.py)
│   ├── engine/                        # 二期 Loop · Graph · Harness · RSI · Eval · Reward · Failure
│   ├── execution/                     # Worker · Runner · 状态机 · Pause/Resume · Workflow
│   └── intelligence/                  # 三期 Eval Registry · Outcome · Reward · Experiment · Governance
│
├── MAPstore/                       # 🛒 首个垂直 X 应用：跨境电商（唯一物理实现目录）
│   ├── services/                      # catalog / order / erp / support 微服务 + 电商镜像；shop_erp/fulfillment_rules*.py 为履约规则 authority/API
│   ├── packs/commerce/                # Commerce Domain Pack
│   ├── backend/
│   │   ├── domain/                    # 纯电商 ORM 模型（ERP / 商品 / 店面 / UGC / 亚太等）
│   │   └── platform_services/         # tax / FX / RMA / 结算 / 支付 / 物流等电商适配
│   ├── webfront/apps/
│   │   ├── shopfront/                 # 买家商城 React 源码
│   │   └── erp/                       # 商家后台 React 源码（LogisticsPage + FulfillmentRulesPage）
│   └── static/ (store/ · erp/)        # 两个 X 应用的生产构建产物
│
├── client/desktop/                # 💻 Tauri 桌面端（壳，加载服务端 /desktop/）
│
├── webfront/                      # 🌐 Web 前端（npm workspaces · Vite + React + TS + Tailwind）
│   ├── apps/
│   │   ├── client/                    #   智能体工作台
│   │   ├── console/                   #   管理员控制台
│   │   └── source-extension/          #   浏览器扩展壳
│   └── packages/shared/               #   共享包（api / auth / i18n / ui / types / 设计令牌）
│
├── docs/                          # 设计与阶段文档
│   ├── phase1/ (plans · specs · seo · summary …)
│   ├── phase2/ (plan · batch0 · batchB · batchC · batchF · decisions · engine)
│   ├── phase3/ (plan · batch3A–3J · adr · evidence · parallel-plan)
│   └── microservices/
│
├── .cursor/rules/                 # AI 强制约定（含 readme-structure-sync.mdc）
├── .github/workflows/ (ci.yml · desktop.yml)
├── docker-compose.yml · Dockerfile · llms.example.txt
├── .env.example · .env.production.example
└── README.md                      # ← 本节为权威文件说明，结构变更必须同步更新
```

</details>

---

## ⚙️ 配置与灰度开关

所有重大组件均带灰度开关，可独立回退：

| 开关 | 取值 | 开发默认 | 说明 |
|---|---|---|---|
| `EVENT_BUS` | `kafka` / `redis` | **`redis`** | 事件总线后端 |
| `EVENT_SERIALIZATION` | `avro` / `json` | **`json`** | 序列化格式 |
| `SANDBOX_BACKEND` | `k8s` / `docker` / `local` | **`local`** | 沙箱后端 |
| `ROUTE_STRATEGY` | `cost` / `round_robin` / `manual` | `cost` | 模型路由策略 |
| `MODEL_ROUTE_POLICY_ENABLED` | `true` / `false` | **`false`** | 启用 PLATFORM 权威 provider 权重；authority 故障失败关闭 |
| `SANDBOX_RUNTIME_FALLBACK` | `true` / `false` | `true` | 模型 failover |
| `RELAY_MIRROR_JSON` | `true` / `false` | compose 内 `true` | 镜像 JSON 流给 Flink / Doris routine load |
| `EVENT_SCHEMA_V3_ENABLED` | `true` / `false` | **`false`** | RunEvent v3 生产者灰度（env/版本/step 成本） |
| `NACOS_ENABLED` | `true` / `false` | **`false`** | Nacos 配置中心 + 注册中心开关 |

### 🌀 Nacos（配置中心 + 注册中心）

`NACOS_ENABLED=true` 时启用：

1. **配置中心**：启动时从 `NACOS_DATA_ID`（默认 `map-config`，JSON 格式）拉取配置覆盖本地 `.env`——所有配置项统一在 Nacos 管理，`.env` 只保留 Nacos 连接信息与 `NACOS_ENABLED`。
2. **注册中心**：六个服务（`api` / `agent` / `shop-catalog` / `shop-erp` / `shop-order` / `shop-support`）启动时自动注册到 Nacos 并维护心跳（5s），支持服务发现。

```bash
# 1. 启动基础设施（含 nacos）
docker compose up -d postgres redis minio nacos

# 2. 首次发布初始配置到 Nacos（后续在 Nacos 控制台 http://localhost:18848/nacos 修改）
docker compose --profile tools run --rm nacos-init

# 3. 启用 Nacos 后启动服务
# .env 中设 NACOS_ENABLED=true
docker compose up -d api agent shop-catalog shop-erp shop-order shop-support
```

- Nacos 控制台：http://localhost:18848/nacos（默认账号 `nacos` / `nacos`）
- `NACOS_ENABLED=false`（默认）时行为与拆分前完全一致，全部走本地 `.env`
- Nacos 不可达时**静默降级**：服务仍按本地配置启动（注册失败不阻塞，心跳失败自动忽略）

> 完整配置见 [`.env.example`](.env.example)；生产模板见 [`.env.production.example`](.env.production.example)。

---

## 📡 API 速查

> 全项目 HTTP API 总览，按模块分组。**总后端**（`backend`，默认 `:8000`）承载 Agent 引擎、平台管理面与 SSR 页面；**电商业务**由独立微服务承载，经网关聚合到 `/v1/shop`（catalog + order）、`/v1/erp`、`/v1/support` 前缀。完整交互式文档见 `/docs`（Swagger）与 `/redoc`。

| 模块 | 前缀 | 归属 | 主要资源 |
|---|---|---|---|
| 认证 / 多租户 | `/v1/auth` | 总后端 | 注册·登录·OAuth·租户切换 |
| 对话与运行 | `/v1/messages` `/v1/runs` `/v1/ws` | 总后端 | 消息·运行·SSE·WebSocket |
| 审批 | `/v1/approvals` | 总后端 | 人工审批闸门 |
| 智能体 / 模型 | `/v1/agents` `/v1/models` | 总后端 | Agent CRUD·模型 |
| 记忆 | `/v1/memories` | 总后端 | 长期记忆 |
| Skills | `/v1/skills` | 总后端 | 技能安装/目录 |
| 工作流 | `/v1/workflows` `/v1/workflow-runs` | 总后端 | 工作流编排 |
| 工作区 | `/v1/workspaces` | 总后端 | 工作区/会话 |
| 风控 | `/v1/risk` | 总后端 | 规则·事件·暂停 |
| 用量与预算 | `/v1/usage` | 总后端 | 用量·预算·预测 |
| 计费与支付 | `/v1/billing` | 总后端 | Stripe·Waffo·席位 |
| MCP 服务器 | `/v1/mcp-servers` | 总后端 | MCP 连接 |
| 沙箱 | `/v1/sandboxes` | 总后端 | 代码沙箱 |
| 产物 | `/v1/artifacts` | 总后端 | 运行产物 |
| 平台管理面 | `/v1/platform` | 总后端（admin） | 租户/商品/订单/店铺/结算 |
| 平台运维 | `/v1/admin` | 总后端（admin） | 运行监控/成员 |
| 内部 API | `/internal/platform` | 服务间 | 租户/用户/店铺查询 |
| 政策 | `/v1/policy` | 总后端 | 策略 |
| Eval Registry | `/v1/eval` | 总后端（admin） | 套件·运行·门禁·回归·背离 |
| 标注 | `/v1/annotation` | 总后端（admin） | 标注任务领取/提交 |
| SEO / 页面 | `/sitemap.xml` `/product/*` `/shop/*` | 总后端（SSR） | 搜索引擎/落地页 |
| 商城前台 | `/v1/shop`（catalog + order） | shop_catalog / shop_order | 商品·下单·订单·售后 |
| 商家后台 | `/v1/erp` | shop_erp | 商品·库存·采购·履约·站点·CRM |
| 客服 | `/v1/support` | shop_support | 工单 |

<details>
<summary><b>认证 / 多租户</b></summary>

```http
POST /v1/auth/register               注册租户（自动 owner）
POST /v1/auth/login                 登录 → access + refresh（可选 tenant_id）
POST /v1/auth/login-code            邮箱验证码登录
POST /v1/auth/email-code            发送邮箱验证码
POST /v1/auth/refresh               刷新（rotation：旧 token 立即吊销）
POST /v1/auth/switch-tenant         切换租户 → 新 access + refresh
POST /v1/auth/tenants               创建租户
POST /v1/auth/logout                登出（jti 加黑名单）
GET  /v1/auth/oauth/providers       OAuth 提供方列表
GET  /v1/auth/oauth/{provider}/start   OAuth 发起
GET  /v1/auth/oauth/{provider}/callback OAuth 回调
```

</details>

<details>
<summary><b>对话与运行（Agent 引擎）</b></summary>

```http
POST   /v1/messages                 发消息 → 创建 Run
GET    /v1/runs/{id}               Run 详情
POST   /v1/runs/{id}/cancel        终止 Run
GET    /v1/runs/{id}/events        Run 事件流
GET    /v1/runs/{id}/stream        SSE 流式输出（token 走 query）
GET    /v1/sessions/{id}/messages  会话历史（含 run_id / run_status）
POST   /v1/approvals/{id}/decide   审批决定 {"approved": true|false}
WS     /v1/ws                       实时事件 WebSocket（token 鉴权）
```

</details>

<details>
<summary><b>审批 · 智能体 · 产物</b></summary>

```http
# 审批闸门
GET    /v1/approvals               待审批列表
POST   /v1/approvals/{id}/decide   审批决定

# 智能体与模型
POST   /v1/agents                  创建智能体
GET    /v1/agents                  智能体列表
PUT    /v1/agents/{agent_id}       更新智能体
GET    /v1/models                  模型列表（含路由策略）

# 运行产物
GET    /v1/artifacts               产物列表
GET    /v1/artifacts/{id}/download 下载产物
```

</details>

<details>
<summary><b>记忆 · Skills · 工作流 · 工作区</b></summary>

```http
# 长期记忆（scope: user|workspace|session|run）
GET    /v1/memories                检索
POST   /v1/memories                创建
PATCH  /v1/memories/{id}           更新
DELETE /v1/memories/{id}           软删除

# Skills（admin 安装）
GET    /v1/skills                  已安装列表
POST   /v1/skills                  手动创建
GET    /v1/skills/catalog          精选目录（含 installed 标记）
POST   /v1/skills/import/preview   预览远程 SKILL.md
POST   /v1/skills/import           安装（catalog_id 或 url）
PUT    /v1/skills/{id}             更新
DELETE /v1/skills/{id}             删除

# 工作流
POST   /v1/workflows               创建
GET    /v1/workflows               列表
GET    /v1/workflows/{id}          详情
PUT    /v1/workflows/{id}          更新
DELETE /v1/workflows/{id}          删除
POST   /v1/workflows/{id}/validate 校验
POST   /v1/workflows/{id}/runs     触发运行（workflow-runs）

# 工作区
POST   /v1/workspaces              创建
GET    /v1/workspaces              列表
GET    /v1/workspaces/{id}/sessions 会话列表
POST   /v1/workspaces/{id}/members  添加成员
```

</details>

<details>
<summary><b>风控</b></summary>

```http
GET    /v1/risk/rules              规则列表
POST   /v1/risk/rules              创建规则
PUT    /v1/risk/rules/{id}         更新
PATCH  /v1/risk/rules/{id}/toggle  启停
DELETE /v1/risk/rules/{id}         删除
POST   /v1/risk/rules/dry-run      试运行（不执行动作）
GET    /v1/risk/incidents          事件列表
GET    /v1/risk/pause/status       暂停状态
DELETE /v1/risk/pause              解除租户暂停
POST   /v1/risk/runs/{id}/pause    暂停 Run（安全点生效）
POST   /v1/risk/runs/{id}/resume   恢复 Run
```

</details>

<details>
<summary><b>Eval Registry /v1/eval · 标注 /v1/annotation（平台账号）</b></summary>

```http
# Eval Registry（require_platform_admin）
POST   /v1/eval/cases                      注册评测用例
GET    /v1/eval/cases                      用例列表
POST   /v1/eval/suites                     创建套件
GET    /v1/eval/suites                     套件列表
GET    /v1/eval/suites/{suite_key}         套件详情
POST   /v1/eval/suites/{suite_key}/versions 新版本
POST   /v1/eval/suites/{suite_key}/runs    触发运行
GET    /v1/eval/suites/{suite_key}/runs    运行列表
GET    /v1/eval/runs/{run_id}              运行详情
GET    /v1/eval/runs/{run_id}/results      结果
GET    /v1/eval/suites/{suite_key}/gate    门禁状态
GET    /v1/eval/suites/{suite_key}/regression 回归
GET    /v1/eval/suites/{suite_key}/divergence 背离
POST   /v1/eval/suites/{suite_key}/gate/freeze   冻结门禁
POST   /v1/eval/suites/{suite_key}/gate/unfreeze 解冻

# 标注工作台
POST   /v1/annotation/tasks                创建任务
GET    /v1/annotation/tasks                任务列表
GET    /v1/annotation/tasks/{id}           详情
POST   /v1/annotation/tasks/{id}/claim     领取（冲突 409）
POST   /v1/annotation/tasks/{id}/submit    提交
POST   /v1/annotation/tasks/reclaim-expired 回收过期领取
```

</details>

<details>
<summary><b>用量与预算 · 计费与支付</b></summary>

```http
# 用量与预算
GET    /v1/usage/summary           用量汇总
GET    /v1/usage/budget            预算
GET    /v1/usage/budget/forecast   烧钱预测

# 计费与支付（Stripe + Waffo）
GET    /v1/billing                 订阅/账单详情
POST   /v1/billing/checkout        Stripe 结账
POST   /v1/billing/portal          账单门户
POST   /v1/billing/interval        切换计费周期
GET    /v1/billing/seats           席位
PUT    /v1/billing/seats           调整席位
POST   /v1/billing/coupon          兑换优惠码
GET    /v1/billing/preview         费用预览
GET    /v1/billing/promo/{code}/validate 促销码校验
POST   /v1/billing/waffo/checkout  Waffo 结账
POST   /v1/billing/waffo-webhook   Waffo 回调（签名校验 + PLATFORM 持久幂等回执）
POST   /v1/billing/stripe-shop-webhook  Stripe 支付回调（内部）
```

</details>

<details>
<summary><b>MCP 服务器 · 沙箱</b></summary>

```http
# MCP 服务器
POST   /v1/mcp-servers             注册
GET    /v1/mcp-servers             列表
PUT    /v1/mcp-servers/{id}        更新
DELETE /v1/mcp-servers/{id}        删除
POST   /v1/mcp-servers/{id}/test   连通性测试

# 商城内置 MCP（Compose 内网地址）
POST   http://shop-order:8000/mcp  # operations.overview / orders.* /
                                   # fulfillment.list_exceptions /
                                   # refunds.list_pending；发货、退款均需审批
POST   http://shop-erp:8000/mcp    # 商品、库存、补货、采购、供应商与铺货计划

# 代码沙箱（gVisor）
GET    /v1/sandboxes               沙箱列表
DELETE /v1/sandboxes/{id}          销毁
POST   /v1/sandboxes/{id}/exec     执行命令
```

用 [`backend/scripts/seed_commerce_operator_mcp.py`](backend/scripts/seed_commerce_operator_mcp.py)
可为一个租户创建可撤销的 `commerce-operator-mcp` 服务账号（`operator` 角色与
`commerce:*` / `erp:*` 最小 scope），把其非敏感账号 ID 注册到 `shop-mcp` 和
`erp-mcp` 两个连接，并播种只读的「商城日常运营巡检」Agent/工作流。运行时会为
每次 MCP 调用签发短时断言；商城服务再实时校验账号仍处于启用状态，因此配置不
保存服务账号明文密钥，撤销即时生效。人类直接调用仍要求租户 `owner/admin` JWT。

商城 MCP 的订单数据始终按卖家租户过滤，买家邮箱和地址只返回最小化脱敏快照。
`fulfillment.create_shipment`、`refunds.execute` 和 ERP
`distribution.approve` 都在 MCP 工具权威定义中标为 `requires_approval`：工作流
执行器会先创建既有 HITL 审批，拒绝或超时不会向业务服务发出调用。工具元数据不
会发送给模型，不能通过提示词或编排 JSON 降级。直接暴露给模型的仅是 MCP 输入
schema；MCP 服务不能从公网匿名调用。

Compose 部署把 Agent 控制面连接显式注入为 `AGENT_CONTROL_DATABASE_URL`（当前默认与
平台库同集群）；即使 `DB_ALLOW_SHARED_FALLBACK=false`，API、Agent、Worker 仍可加载
MCP Server、服务账号和工作流定义。控制面拆库时只需改为专用连接，不可依赖隐式
fallback。

播种的「商城日常运营巡检」把商城总览、待退款、履约异常、低库存和补货建议定义为
顺序执行的只读 MCP 节点，再交由无 MCP 权限的 Agent 汇总。这确保每次巡检都取到
真实数据，同时不会因模型工具选择而跳过数据采集或触发写操作。

</details>

<details>
<summary><b>平台管理面 /v1/platform（admin）</b></summary>

```http
# 租户与用户
GET    /v1/platform/overview               总览
GET    /v1/platform/tenants                租户列表
PUT    /v1/platform/tenants/{id}/plan      调整套餐
POST   /v1/platform/tenants/{id}/pause     暂停租户
POST   /v1/platform/tenants/{id}/resume    恢复租户
GET    /v1/platform/users                  用户列表
POST   /v1/platform/users/{id}/disable     禁用用户
PUT    /v1/platform/users/{id}/platform-admin  设平台管理员

# 商品 / 分类 / 规格（平台侧）
GET    /v1/platform/products               商品列表
POST   /v1/platform/products               创建
POST   /v1/platform/products/batch-create  批量创建
PUT    /v1/platform/products/{id}          编辑
DELETE /v1/platform/products/{id}          下架
GET    /v1/platform/categories             分类管理
GET    /v1/platform/products/{id}/variants 规格

# 店铺内容与营销（前台 /journal、订阅、推荐的运营面）
GET    /v1/platform/shop/blog              文章列表（含草稿）
POST   /v1/platform/shop/blog              新建文章
PUT    /v1/platform/shop/blog/{id}         编辑 / 发布
DELETE /v1/platform/shop/blog/{id}         删除
GET    /v1/platform/shop/newsletter        订阅名单
GET    /v1/platform/shop/referrals         推荐有礼登记

# 订单 / 退货 / 退款
GET    /v1/platform/orders                 订单列表
POST   /v1/platform/orders/{id}/ship       发货
GET    /v1/platform/returns                退货列表
POST   /v1/platform/returns/{id}/approve   审批退货
POST   /v1/platform/returns/{id}/refund    退款
GET    /v1/platform/refund-requests        退款申请列表
POST   /v1/platform/refund-requests/{id}/approve  审批退款

# 运费 / 税 / 优惠券
GET    /v1/platform/shipping-zones         运费区（费率、免邮门槛/重量上限、tracked SLA 与 ETA）
GET    /v1/platform/tax-rules              税率规则
GET    /v1/platform/coupons                优惠券
PUT    /v1/platform/coupons/{id}           编辑优惠券
GET    /v1/platform/coupons/{id}/usages    核销记录

# 店铺 / 结算 / 提现
GET    /v1/platform/shops                  店铺列表
POST   /v1/platform/shops/{id}/approve     审核通过
POST   /v1/platform/shops/{id}/reject      驳回
POST   /v1/platform/shops/{id}/suspend     封禁
GET    /v1/platform/shops/{id}/settlement  结算单
GET    /v1/platform/payouts                提现记录
POST   /v1/platform/payouts/{id}/settle     打款
GET    /v1/platform/payment-channels       支付通道列表
POST   /v1/platform/payment-channels       新建通道（密钥加密入库）
PUT    /v1/platform/payment-channels/{p}   更新通道
DELETE /v1/platform/payment-channels/{p}   删除（须先停用）
POST   /v1/platform/payment-channels/{p}/probe  连通性自测

# 风控 / 模型策略 / 网关
GET    /v1/platform/incidents               事件列表
GET    /v1/platform/model-policy            模型策略
PUT    /v1/platform/model-policy            更新策略
GET    /v1/platform/gateway-status          网关状态

# 运营（platform-ops）
GET    /v1/platform/purchase-orders         采购单
POST   /v1/platform/automation/run          触发自动化；返回逐条运行记录及动作汇总
GET    /v1/platform/automation/runs         按平台租户隔离的自动化运行记录
GET    /v1/platform/fx-rates                Catalog 权威当前汇率快照
GET/POST/PUT/DELETE /v1/platform/shop/blog  Catalog owner 内容运营；草稿不落发布时间，首次发布写入且后续编辑保留原发布时间
GET    /v1/platform/shop/newsletter · /shop/referrals  Catalog owner 运营列表，返回租户隔离明细与 total
GET    /v1/platform/inventory               库存
GET    /v1/platform/observability/pipelines 数据管道
GET    /v1/platform/server-health            服务器状态（CPU/内存/磁盘/负载）
GET    /v1/platform/logs                     日志管理（api 进程最近日志）
GET    /v1/platform/token-usage              Token 用量（平台 vs 商家）
GET    /v1/platform/users                    用户列表
PUT    /v1/platform/users/{id}/platform-admin  授权/收回平台账号
POST   /v1/platform/users/{id}/disable       禁用用户
POST   /v1/platform/users/{id}/enable        启用用户
POST   /v1/platform/products/sync-waffo     同步 Waffo 商品
GET    /v1/platform/products/{id}/waffo      Waffo 映射
```

</details>

<details>
<summary><b>平台运维 /v1/admin · 内部 API · 政策 · SEO</b></summary>

```http
# 平台运维（admin 仪表盘）
GET    /v1/admin/runs               运行监控
GET    /v1/admin/runs/{id}/audit    审计时间线
GET    /v1/admin/members            成员管理
GET    /v1/admin/model-routing      路由仪表盘

# 内部 API（服务间调用，verify_internal 鉴权）
GET    /internal/platform/tenant            租户信息
GET    /internal/platform/users/{id}        用户信息
GET    /internal/platform/shops              店铺列表
GET    /internal/platform/shops/by-tenant/{tid}  按租户查店铺
GET    /internal/platform/shops/{slug}       店铺详情
POST   /internal/platform/artifacts          产物写入

# 政策
GET    /v1/policy                 策略查询
PUT    /v1/policy                 更新策略

# SEO / 页面渲染（SSR，无统一前缀）
GET    /sitemap.xml               站点地图
GET    /llms.txt                  LLMs 索引
GET    /product/{slug}            商品详情页（SSR；旧 /product/{id} 301 到 slug）
GET    /shop/{slug}               店铺页（SSR）
GET    /products                  商品列表页（SSR）
GET    /category/{slug}           分类页（SSR）
GET    /guides/{category}         指南页（SSR）
GET    /store/                    商城前台入口（React SPA）
GET    /site/                     官网入口
GET    /healthz                   进程存活探针（不检查外部依赖）
GET    /readyz                    就绪探针（本服务数据库 + Redis）
```

</details>

<details>
<summary><b>商城前台 /v1/shop（shop_catalog + shop_order）</b></summary>

```http
# 商品目录（shop_catalog）
GET    /v1/shop/categories                分类树
GET    /v1/shop/products                  商品列表（q 搜索/分面/零结果兜底/排序/分页）
GET    /v1/shop/products/{id_or_slug}     商品详情（id 或 slug）
GET    /v1/shop/shops                     店铺列表
GET    /v1/shop/shops/{slug}              店铺详情
GET    /v1/shop/collections/{handle}      商品合集（sale/new/trending/all 或运营标签）
GET    /v1/shop/products/{id}/reviews     评价列表
GET    /v1/shop/reviews                   全站晒单流（已发布评价）
POST   /v1/shop/reviews                   提交评价（登录 + 已妥订单行）
GET    /v1/shop/my-reviews                我的评价
GET    /v1/shop/reviewable                可评价订单项
GET    /v1/shop/images/{id}               商品图片

# 店铺内容与营销（shop_catalog）
GET    /v1/shop/blog                      品牌志列表（仅已发布）
GET    /v1/shop/blog/{slug}               文章详情
POST   /v1/shop/newsletter/subscribe      邮件订阅
POST   /v1/shop/newsletter/unsubscribe    邮件退订并同步 suppression（非枚举响应）
POST   /v1/shop/referrals                 推荐有礼（返回稳定邀请码）
GET    /v1/shop/wishlist                  心愿单（登录）
POST   /v1/shop/wishlist                  加入心愿单（登录）
DELETE /v1/shop/wishlist/{product_id}     移出心愿单（登录）
POST   /v1/shop/contact                   联系表单 → 客服工单（shop_support）

# 交易与订单（shop_order）
POST   /v1/shop/track                     买家行为/转化漏斗埋点（公开端点不接受 payment_success）
GET    /v1/shop/quote                     运费/税费试算（返回 tracked SLA、ETA 与满额免邮判定）
GET    /v1/shop/zones                     可配送区域（tracked SLA、ETA 区间、免邮门槛/重量上限）
POST   /v1/shop/orders                    下单（游客亦可；必须携带稳定 Idempotency-Key；单店铺）
GET    /v1/shop/orders                    订单列表
GET    /v1/shop/orders/{id}               订单详情
POST   /v1/shop/orders/{id}/pay           支付
POST   /v1/shop/orders/{id}/cancel        取消
POST   /v1/shop/orders/{id}/confirm-receipt  确认收货
POST   /v1/shop/orders/{id}/refund-request   申请退款
POST   /v1/shop/orders/{id}/refund-request/cancel  撤销退款
POST   /v1/shop/orders/claim              认领匿名订单
POST   /v1/shop/coupons/validate          优惠券校验
GET    /v1/shop/addresses                 地址簿
POST   /v1/shop/addresses                 新增地址
PUT    /v1/shop/addresses/{id}            改地址
DELETE /v1/shop/addresses/{id}            删地址
POST   /v1/shop/orders/{id}/returns       申请退货
GET    /v1/shop/returns                   退货列表
POST   /v1/shop/returns/{id}/ship         寄回
POST   /v1/shop/returns/{id}/cancel       取消退货
POST   /v1/shop/guest/orders/lookup       游客查单
POST   /v1/shop/guest/orders/cancel       游客取消
POST   /v1/shop/ai-chat                   AI 导购对话
GET    /v1/shop/media/{key}               媒体文件
```

</details>

<details>
<summary><b>商家后台 /v1/erp（shop-erp 容器 :8000）</b></summary>

```http
# 商品与库存
GET    /v1/erp/categories              商家分类
GET    /v1/erp/products                商品列表
POST   /v1/erp/products                上架/编辑
PUT    /v1/erp/products/{id}           编辑
POST   /v1/erp/products/batch          批量
GET    /v1/erp/products/export         导出
POST   /v1/erp/products/import         导入
POST   /v1/erp/products/{id}/variants 规格
PUT    /v1/erp/products/{id}/variants/{variant_id}  编辑 SKU（价格/库存/规格/商城启用状态）
DELETE /v1/erp/products/{id}/variants/{variant_id}  删除无未完成订单引用的 SKU
POST   /v1/erp/products/{id}/images    图片
GET    /v1/erp/inventory               库存
POST   /v1/erp/inventory/movement      库存变动
POST   /v1/erp/inventory/transfer      调拨
GET    /v1/erp/inventory/low-stock     低库存预警
GET    /v1/erp/warehouses              仓库

# 供应商与采购
GET    /v1/erp/suppliers               供应商
POST   /v1/erp/purchase/plans/generate 生成采购计划
GET    /v1/erp/purchase/orders         采购单
POST   /v1/erp/purchase/orders/{id}/receive  收货
GET    /v1/erp/purchase/reconciliations 对账
POST   /v1/erp/purchase/orders/{id}/reconcile 执行对账

# 渠道与履约
GET    /v1/erp/channels/connections    渠道连接
PUT    /v1/erp/channels/connections/{c} 配置
POST   /v1/erp/channels/connections/{c}/sync 同步
GET    /v1/erp/fulfillment/orders      履约单
GET    /v1/erp/fulfillment/rules       订单物流/分仓规则（按优先级）
POST   /v1/erp/fulfillment/rules       创建规则（条件白名单，承运商/仓库至少一个）
PATCH  /v1/erp/fulfillment/rules/{id}  编辑或启停规则
DELETE /v1/erp/fulfillment/rules/{id}  删除规则（历史批次分配保留）
POST   /v1/erp/fulfillment/rules/preview  以真实订单快照预览首个命中规则
POST   /v1/erp/fulfillment/batches     发货批次
POST   /v1/erp/fulfillment/batches/{id}/ship  发货
GET    /v1/erp/carriers                承运商
GET    /v1/erp/logistics/shipments     商城运单监控（状态/搜索/全租户概览）

# 站点与店铺
GET    /v1/erp/website/sites           站点
POST   /v1/erp/website/pages          页面
GET    /v1/erp/website/seo/{id}        站点 SEO
POST   /v1/erp/website/seo/{id}/generate 生成 SEO

# 订单 / 售后（商家侧）
GET    /v1/erp/shop/orders             商家订单
POST   /v1/erp/shop/orders/{id}/refund 退款
GET    /v1/erp/shop/coupons            商家优惠券
PUT    /v1/erp/shop/coupons/{id}       编辑
GET    /v1/erp/shop/search-synonyms    搜索同义词
POST   /v1/erp/shop/search-synonyms    写入同义词
DELETE /v1/erp/shop/search-synonyms/{id} 删除同义词

# 智能体采购（agent）
GET    /v1/erp/agent/source-offers     货源报价
POST   /v1/erp/agent/source-import     导入货源
GET    /v1/erp/agent/runs              智能体运行
POST   /v1/erp/agent/runs/{id}/approve 审批

# 结算 / CRM / 统计
GET    /v1/erp/settlement              结算
GET    /v1/erp/payouts                 提现
GET    /v1/erp/crm/contacts            CRM 联系人
GET    /v1/erp/crm/contacts/export     按当前筛选安全导出联系人 CSV（最多 10000 行）
POST   /v1/erp/crm/contacts/import     CSV dry-run 预览后按规范化邮箱幂等导入（最多 5000 行）
PATCH  /v1/erp/crm/contacts/bulk       最多 100 人批量负责人、生命周期、标签与自定义属性
POST   /v1/erp/crm/contacts/{id}/archive|restore  软归档/恢复联系人
POST   /v1/erp/crm/contacts/{id}/merge  原子合并重复联系人、会员余额/账本/订阅/B2B/营销关联并保留永久 lineage
GET    /v1/erp/crm/contacts/{id}/timeline  按发生时间分页的互动时间线
POST   /v1/erp/crm/interactions        租户内 external_id 幂等新建互动
POST   /v1/erp/crm/interactions/{id}/void|correction  作废错误互动/追加更正
GET|POST /v1/erp/crm/properties        类型化 CRM 自定义属性
PUT|DELETE /v1/erp/crm/properties/{id} 更新/删除未被引用的属性定义
GET|POST /v1/erp/crm/views             联系人保存视图
PUT|DELETE /v1/erp/crm/views/{id}      更新/删除保存视图
GET    /v1/erp/crm/tasks               全局任务筛选、分页与逾期状态
POST   /v1/erp/crm/tasks               新建 CRM 任务
PATCH  /v1/erp/crm/tasks/{id}          编辑、完成或重开 CRM 任务
PATCH  /v1/erp/crm/tasks/bulk          最多 100 条任务批量完成/重开
GET    /v1/erp/crm/overview            联系人、任务、近期活动与销售预测总览
GET    /v1/erp/crm/accounts            CRM 企业账户稳定分页
GET    /v1/erp/crm/accounts/{id}       企业账户及独立分页的联系人/商机详情
PUT    /v1/erp/crm/accounts/{id}       编辑企业账户
POST   /v1/erp/crm/accounts/{id}/archive|restore  受关联数据保护的账户归档/恢复
GET|POST /v1/erp/crm/pipelines         分页查看/新建租户销售管道
PUT|DELETE /v1/erp/crm/pipelines/{id}  编辑管道或删除未关联的非默认管道
GET|POST /v1/erp/crm/pipelines/{id}/stages  分页查看/新建有序阶段
PUT|DELETE /v1/erp/crm/pipelines/{id}/stages/{stage_id}  编辑或删除未关联阶段
GET    /v1/erp/crm/deals               CRM 商机稳定分页
PUT    /v1/erp/crm/deals/{id}          完整编辑商机与推进阶段
POST   /v1/erp/crm/deals/{id}/archive|restore|reopen  归档、恢复或重开已关闭商机
GET    /v1/erp/crm/pipeline            阶段金额、概率加权额与 forecast 汇总
GET    /v1/erp/crm/deals/{id}/history  含 from/to 管道与阶段的 append-only 商机历史
POST   /v1/erp/crm/sync-orders         从 Order RPC 幂等刷新商城客户/订单时间线投影
GET    /v1/erp/marketing/overview      营销总览与归因收入
GET    /v1/erp/marketing/segments      动态人群及当页 SQL 成员数（稳定分页）
POST   /v1/erp/marketing/segments/preview  保存前预览人群成员
GET    /v1/erp/marketing/segments/{id}/members  SQL 谓词下的稳定分页成员
GET    /v1/erp/marketing/templates     可复用渠道内容模板
POST   /v1/erp/marketing/templates     新建内容模板
PUT    /v1/erp/marketing/templates/{id} 编辑未被运行中/排期 Campaign 锁定的模板
GET    /v1/erp/marketing/templates/{id}/revisions  不可变模板版本历史
POST   /v1/erp/marketing/templates/{id}/revisions/{revision_id}/restore  将历史内容恢复为新版本
GET    /v1/erp/marketing/campaigns     Campaign 列表
POST   /v1/erp/marketing/campaigns/{id}/clone  复制为独立草稿
GET    /v1/erp/marketing/campaigns/{id}/preflight  受众/许可/路由/频控/Holdout 预检
GET    /v1/erp/marketing/campaigns/{id}/metrics  planned/真实发送/退信/投诉/转化/CPA/ROAS
GET    /v1/erp/marketing/campaigns/{id}/variant-metrics  Variant/Holdout/频控/送达质量与转化指标
GET    /v1/erp/marketing/campaigns/{id}/deliveries  Campaign 受众投递审计明细
GET    /v1/erp/marketing/flows         Flow 自动化
GET    /v1/erp/marketing/flows/{id}/enrollments  分页 Flow 运行实例、最近执行与失败/跳过原因
POST   /v1/erp/marketing/enrollments/{id}/retry  重新排队失败/暂停实例
GET    /v1/erp/marketing/trends        DB 按日分组的发送/互动/转化/收入归因趋势
POST   /v1/erp/marketing/tick          consent-aware dry-run runner
POST   /v1/erp/marketing/provider-feedback  管理员录入 hard/soft bounce 或 complaint 回执
POST   /internal/erp/marketing/provider-feedback  内部 token 回传 Provider 送达失败回执
GET    /v1/erp/marketing/contacts/{id}/consent   渠道许可
PUT    /v1/erp/marketing/contacts/{id}/consent   更新订阅/退订/抑制状态
GET    /v1/erp/marketing/contacts/{id}/consent/history   分页 append-only 许可变更历史
GET    /v1/erp/marketing/consents      全局许可/抑制筛选与分页
GET    /v1/erp/marketing/consents/export  按当前筛选安全导出许可 CSV
GET    /v1/erp/marketing/audit         租户内营销操作审计分页
GET    /v1/erp/stats/overview          经营概览
GET    /v1/erp/commerce/overview       电商概览
GET    /v1/erp/reports/daily           商城日经营报表（Order RPC）
GET    /v1/erp/reports/funnel          买家转化漏斗（Order analytics RPC）
GET    /v1/erp/reports/inventory-turnover  库存周转（Catalog + Order RPC）
POST   /v1/erp/analytics/track          电商工作台商家操作埋点
GET    /v1/erp/analytics/overview       运营埋点看板聚合

# 任务（采集 / 刊登 / 搬家）
POST   /v1/erp/collection/tasks        采集任务
POST   /v1/erp/listing/tasks           刊登任务
POST   /v1/erp/migration/tasks         搬家任务
```

</details>

<details>
<summary><b>客服 /v1/support（shop-support 容器 :8000）</b></summary>

```http
POST   /v1/support/tickets             提交工单（登录）
GET    /v1/support/tickets             工单列表
GET    /v1/support/tickets/{id}        工单详情
POST   /v1/support/tickets/{id}/messages  追加消息
POST   /v1/support/tickets/{id}/status    改状态
POST   /v1/support/tickets/{id}/close     关闭
POST   /v1/support/tickets/{id}/assign    分配
GET    /v1/support/templates           回复模板
POST   /v1/support/guest/tickets       游客工单
POST   /v1/support/guest/tickets/lookup 游客查单
POST   /v1/support/guest/tickets/reply   游客回复
POST   /v1/support/guest/tickets/reopen  重开工单
```

</details>


---

## 🐳 部署

### Docker Compose（单机/开发）

```bash
docker compose up -d
docker compose --profile tools run --rm db-migrate
```

**Compose 进程清单**：`api` · `worker×3` · `scheduler` · `sandbox-reaper` · `burn-monitor` · `billing-reporter` · `event-relay×2` · `audit-writer×2` · `risk-consumer` · Flink 三件套 · `doris-fe` · `doris-be` · Postgres · Redis · MinIO · Kafka · Schema Registry · Nacos · NewAPI · `newapi-sync`

现网交易面按 [T-BIZ4](docs/phase2/decisions/topology.md) 使用 **VPS Docker Compose 分服务部署**；数据面（Doris 等）按 [ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md) 跑本机 compose，与交易面分离。

### VPS Compose 生产密钥注入（商城支付与物流）

生产密钥文件必须放在仓库外（例如 `/etc/map/shop-production.env`），权限设为
`0600`，由密钥管理系统写入；不要在仓库内创建 `.env.production`、把密钥写入
命令行，或把生产值复制到 `.env.production.example`。启动前用同一个外置文件渲染
Compose 并确认支付与物流变量已注入（不要打印值）：

```bash
SHOP_ENV=/etc/map/shop-production.env
test -r "$SHOP_ENV" && test "$(stat -f '%Lp' "$SHOP_ENV" 2>/dev/null || stat -c '%a' "$SHOP_ENV")" = 600
docker compose --env-file "$SHOP_ENV" config --quiet
docker compose --env-file "$SHOP_ENV" up -d shop-catalog shop-order shop-support shop-erp
```

`docker-compose.yml` 只向 `shop-order` 显式传入
`STRIPE_SHOP_KEY` 与 `STRIPE_SHOP_WEBHOOK_SECRET`；两者分别是 Stripe 私钥和
商城 webhook 签名密钥，不得出现在任何 `VITE_*`/`PUBLIC_*` 前端变量、镜像构建参数、
静态产物或 Git 文件中。发布前运行 `backend/tests/test_shop_deployment_boundaries.py`
并按 [`商城生产发布门禁`](docs/phase2/runbooks/shop-production-release.md) 留存
配置校验、迁移和 sandbox 支付证据；若任一支付变量为空，应保持商城真实收款关闭。
`SHOP_BASE_URL` 仅是 release gate 的公网探测地址，不会自动注入 Order；Compose 必须
显式传入 `SHOP_PUBLIC_URL`（商城订单回跳）和 `BILLING_PUBLIC_URL`（无独立商城门面时的
兼容回跳）。

公网 `/readyz` 必须由反向代理转发到平台 `api:8000/readyz`；若公网仍返回 404，说明
反代规则或运行镜像不是当前发布版本，属于上线阻断项。依赖数据库或 Redis 不可用时
`/readyz` 返回 503 是预期的 fail-closed 就绪信号，不能当作可发布；应先恢复依赖并在
同一公网地址重试，`/healthz` 只用于进程存活，不可替代就绪检查。

`TRACK17_API_KEY` 只显式注入 `shop-order` 与 `shop-erp`：前者负责买家订单运单注册、
轨迹轮询和状态回写，后者负责采购物流追踪。两类轮询均由各自业务所有者服务常驻执行，
独立商城部署不依赖平台/Agent scheduler。该值同样只能存在于权限为 `0600` 的外置生产
密钥文件中；未配置时两个服务保持手工运单模式，不伪造在线物流轨迹。

ERP 履约规则支持一个主承运商和至多 10 个有序备用承运商。建批次时按目的国、承运商
启用状态和 `carrier.config` 中的非敏感 `countries`/`service_code`/`auto_book` 路由；主通道
不覆盖目的国、停用、配置无效，或 API 自动下单通道缺少服务产品或凭据时，会选择下一个
合格通道，并把尝试列表及是否降级写入审计。`GET /v1/erp/carriers/availability?country=US`
仅返回无密钥的可用性状态。4PX 使用 `FOURPX_APP_KEY`/`FOURPX_APP_SECRET`，云途使用
`YUNEXPRESS_CUSTOMER_CODE`/`YUNEXPRESS_API_KEY`，两组变量仅注入 `shop-erp`；绝不写入
承运商 JSON、前端或 Git。当前流程在没有承运商签发的真实运单号时仍拒绝发货：多通道路由
不会伪造标签或轨迹。完成双方账号、服务产品、发件人资料和商品报关资料后，再对各通道做
sandbox 下单联调并启用自动打单。

ERP「物流承运商」支持从 17TRACK 官方运输商代码目录导入：
`GET /v1/erp/carriers/17track/catalog` 按名称、数字代码或国家搜索公开目录，
`POST /v1/erp/carriers/17track/sync` 一次幂等写入至多 50 家租户级承运商。导入记录使用
稳定业务码 `17track:<provider_code>`，发货注册与轨迹查询都会把对应数字代码传给
17TRACK，避免仅靠运单号猜测。目录响应在服务进程内缓存一小时；上游不可用时接口返回
`503`，不会用陈旧的伪造目录兜底。17TRACK 没有公开读取账号后台「常用运输商」设置的
API，因此前端明确要求管理员从官方目录勾选同一批运输商，不依赖未文档化的后台私有
接口；重复同步只更新已导入主数据，不删除未勾选记录，移除仍走显式删除操作。

电商工作台发货时必须提交承运商签发的真实 `tracking_no`，缺失时返回 `422`，不得用
批次号或订单号拼接伪运单。ERP 承运商主数据的 UUID 会在租户边界内解析成稳定 `code`
再传给 Order；历史待处理履约任务在派发时也会重新解析。运单概览由 Order 所有者接口
聚合，手工或未知承运商可以显示真实人工轨迹，但不会被误报为“未注册 17TRACK”。

### 现网分服务拓扑（商城远程 / Agent 本地）

现网商城部署在 VPS `45.207.195.102`，从零初始化独立数据面：

- `shop-catalog` → 独立 catalog PostgreSQL
- `shop-order` → 独立 order PostgreSQL
- `shop-support` → 独立 support PostgreSQL
- `shop-erp` → 独立 ERP PostgreSQL
- 平台 API 使用 VPS Compose 内独立 platform PostgreSQL；服务间通过 HTTP 网关通信，不跨库 ORM
- 商城发布边界不依赖或启动 Agent；`shop-erp` 的 Compose 环境和依赖图均不包含 Agent，VPS 商城发布不运行 Agent 容器；ERP 调用 Order owner 时省略未设置的可选查询参数，避免把空值误编码成无效布尔条件
- Caddy 负责 HTTPS，`shop.metaflowing.com` 反代到 API `:8000`

> 远程部署允许重建商城数据；生产密钥、FRP token 和数据库密码只保存在部署环境，不写入 README 或 Git。

#### Platform 数据库本地化切换记录（2026-08-27）

Platform API 已从达到计算配额上限的 Neon 实例切换到 VPS Compose 的本地 PostgreSQL 16，
运行时使用独立的 `NOSUPERUSER NOBYPASSRLS` 账号，不复用迁移管理员。迁移使用服务器上
最新可恢复的 Platform 备份（2026-08-25 05:49 UTC），先恢复到隔离数据库，再将 Alembic
从 `0130` 升级到 `0155`；切换前后快照、环境回滚副本及 SHA-256 清单保存在服务器
`/opt/map/backups/platform-local-migration-20260827/`，目录权限为 `0700`、文件权限为
`0600`。恢复过程中产生的明文 SQL 已在生成并校验迁移后 custom-format dump 后删除。

切换后的生产核验：Platform API、本地 PostgreSQL、Catalog、Order、ERP、Support 容器均为
`healthy`；恢复库包含 9 个用户、9 个租户和 9 条租户成员关系；公网 ERP 登录页返回 `200`，
已存在账号的错误密码请求返回 `401 invalid credentials`，不再因外部数据库配额返回 `500`。
因 Neon 已拒绝新的数据库连接，无法取得 2026-08-25 05:49 UTC 之后的增量；这段时间若发生
Platform 用户、租户或权限写入，须以业务记录核对后再做定向补录。Catalog、Order、ERP、
Support 使用各自独立的现行数据库，不受该 Platform 备份时间点影响。

VPS SSH 入口使用 [`backend/scripts/install_ssh_guard.sh`](backend/scripts/install_ssh_guard.sh)
安装持久化 `MAP_SSH_GUARD` iptables 链，按源 IP 限制新的 SSH TCP 连接并由
`map-ssh-guard.service` 在重启后恢复。安装后必须用第二条独立 SSH 会话验证仍可登录；
回滚执行 `sudo bash backend/scripts/install_ssh_guard.sh remove`。该保护不替代后续的
密钥登录、关闭 root 密码认证和上游防火墙白名单。

每次发布先运行 [`backend/scripts/shop_backup.sh`](backend/scripts/shop_backup.sh) 生成运行时
快照、四个商城逻辑库 dump 与 SHA-256 清单，再用
[`backend/scripts/shop_restore_drill.sh`](backend/scripts/shop_restore_drill.sh) 在一次性数据库
中恢复校验，禁止向生产库回灌演练数据。服务器本地备份只提供快速回滚；真实上线还必须
把加密副本复制到独立故障域并验证保留策略，未配置异机目的地时应在发布结论中明确列为
灾备风险，不能宣称完整 DR 已通过。

### FlClash / Clash 通用规则

本地开启系统代理时，建议使用“国内直连、海外代理、局域网直连、兜底代理”的规则顺序：

```text
局域网 / RFC1918       → DIRECT
国内域名规则集         → DIRECT
海外域名 / 未匹配域名  → PROXY
metaflowing.com        → PROXY
```

如果出现大量 HTTPS 网站 `ERR_CONNECTION_CLOSED`，优先检查 Clash 的系统代理端口（默认 `127.0.0.1:7890`）、代理节点可用性和 DNS fake-ip 配置；不要把所有未匹配域名设为 `DIRECT`。

### Kubernetes（沙箱清单，非现网生产拓扑）

```bash
kubectl apply -f backend/deploy/gvisor-runtimeclass.yaml
kubectl apply -f backend/deploy/k8s.yaml
```

仓库仍保留 `backend/deploy/k8s.yaml`（API / Worker / Scheduler 与 Sandbox RBAC）及 gVisor RuntimeClass，供沙箱后端 `k8s` 与将来重估使用。**二期已定案不做 K8s 迁移**（T-BIZ4）；本机 K8s 已停用删除。

---

## 🧪 测试

```bash
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
cd backend
pytest tests/ -q --no-cov              # fakeredis + aiosqlite，无需外部依赖
pytest tests/ -q --cov=app --cov-fail-under=40   # 与 CI 一致
docker compose --profile test run --rm tests
pytest --cov=app --cov-report=html     # 覆盖率报告
```

商城资金回归 `backend/tests/test_shop_b0_money_leaks.py` 会在文件级 fixture
中清空微服务 URL，并通过 Catalog 所有者事务 helper 提供隔离的本地库存边界；
因此即使工作区 `.env` 含生产服务地址，定向测试也不会触发真实 RPC 或改变生产
服务的 fail-closed 行为。

### CI/CD 流水线

`main` 与 `codex/**` 分支 push / PR 触发 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)：

| Job | 说明 |
|---|---|
| **pytest** | 单元测试 + 覆盖率 ≥40% |
| **PostgreSQL RLS** | 迁移 + `scripts/check_rls.py` 租户隔离校验 |
| **compose smoke** | `docker compose` 启动；`/healthz` 验证存活、`/readyz` 验证数据库与 Redis 就绪 |
| **Container image** | Docker 镜像构建 |
| **Publish GHCR** | 仅 `main` push：发布至 `ghcr.io/<repo>` |

**核心测试矩阵**：

| 测试文件 | 覆盖 |
|---|---|
| `test_guardrails.py` | 危险命令 / SSRF / 密钥泄露拦截 |
| `test_risk_expression.py` | AST 白名单 + 注入拒绝 |
| `test_risk_engine.py` | cooldown / 动作执行 / dry-run 无副作用 |
| `test_routes_risk.py` | 风控 API CRUD / dry-run |
| `test_budget.py` | 三级预算 Lua 原子性 + 回滚 |
| `test_statemachine.py` | CAS 状态变更 / 非法转移拒绝 |
| `test_sandbox_local.py` | 路径穿越 / 超时杀进程组 / env 清洗 |
| `test_avro_serde.py` | wire format 往返 + v1→v2 兼容 |
| `test_model_router.py` | ε-greedy 探索 + 熔断 failover |
| `test_auth_security.py` | 锁定 / refresh rotation / token 类型校验 |
| `test_api_auth.py` | 注册登录流程 |
| `test_memory_service.py` · `test_memory_api_tools.py` · `test_runner_memory.py` | 记忆写入/检索/Runner 注入 |
| `test_skill_catalog.py` | 目录 + HTTPS 导入安全校验 |
| `test_queue_reliability.py` · `test_runner_reliability.py` | 队列接管 / Worker 可靠性 |
| `test_billing_reliability.py` · `test_security_regressions.py` | 计费上报 / 安全回归 |
| `test_payment_provider.py` · `test_payment_webhook_normalize.py` | Stripe Checkout 版本/幂等、动态支付方式约束、验签与事件规范化 |
| `test_refund_money_safety.py` | 退款累计资金上限、Stripe 退款重试幂等位置、webhook 退税记录与金额不一致 fail-closed |
| `test_stripe_webhook_reliability.py` | Stripe webhook 失败释放事件 claim，确保 Stripe 重试可恢复 |
| `test_shop_tenant_resolution_reliability.py` | 商城冷缓存 single-flight 与安全读瞬态重试，写请求不自动重试 |
| `test_shop_erp_customer_projection.py` · `test_shop_erp_report_routes.py` | 订单到 CRM 幂等投影、guest/profile 故障隔离与 split ERP 经营报表 RPC |
| `test_apac_market.py` · `test_channel_connectors.py` | APAC 支付/税规及自有商城/外部渠道连接器通过 Catalog/Order owner ASGI RPC 联调；owner 缺失 fail closed，不允许测试依赖掩盖生产跨库边界 |
| `test_payout_money_safety.py` · `test_openapi_webhooks.py` · `test_order_operations.py` | 提现币种/验签、Webhook SSRF/签名/重试和订单操作金额/库存原子性 |
| `test_notification_delivery.py` · `test_data_transfer.py` · `test_b2b_order_handoff.py` | 真实通知 provider 失败分类、对象存储搬运，以及 B2B 报价到未支付订单的持久交接 |
| `test_agent_connector_runtime_authority.py` · `test_connector_test_authority.py` | AGENT_CONTROL binding/policy 每次重读、注入式 secret/transport 与持久审计回执 |
| `test_dataset_metadata_http.py` · `test_outcome_settler.py` | Dataset metadata HTTP 授权/审计失败关闭，以及 Platform relay→ERP outbox 的幂等重试 |
| `test_shop_b0_money_leaks.py` | 支付确认与商家分账 SAVEPOINT 隔离，结算表故障不污染订单事务 |
| `test_shop_mail.py` | 游客邮箱快照、登录用户 Platform RPC、SMTP 配置 fail-closed 与 readiness 发布阻断 |
| `test_db_security.py` | RLS 策略存在性 |
| `test_flink_metrics_sink.py` | Flink 7 指标 JSON 形状与 `risk_consumer` 口径交叉校验（不依赖 pyflink） |
| `test_event_schema_v3.py` | RunEvent v3 / DomainEvent 序列化 |
| `test_eval_registry.py` · `test_eval_api.py` | EvalRegistry 持久化与 API |
| `test_annotation_api.py` | 标注任务 CAS / 领取冲突 |

设计文档见 [`docs/phase1/specs/`](docs/phase1/specs/)（记忆架构、Skill 目录、控制台 UI）。

---

## 🔒 生产安全清单

`ENV=production` 时 `config.py` 启动强校验，不达标**直接拒绝启动**：

| 配置 | 开发默认 | ⚠️ 生产要求 |
|---|---|---|
| `JWT_SECRET` | dev | ≥32 字节随机 + kid 轮换 |
| `CORS_ORIGINS` | localhost | 显式白名单 |
| `TRUSTED_HOSTS` | `*` | 显式域名 |
| `KAFKA_SECURITY_PROTOCOL` | PLAINTEXT | SASL_SSL + mTLS |
| `SANDBOX_BACKEND` | local | 现网 T-BIZ4 为 compose + `local`/`docker`；`k8s + gVisor` 仅在启用 K8s 沙箱时 |
| `INTERNAL_TOKEN` | 弱默认值 | ≥32 字节随机 |

`CORS_ORIGINS` 推荐以 JSON 数组写入外置环境文件。Compose 若在服务环境中把
该数组转换为无引号的方括号白名单，运行时会只恢复这一受限列表形式；空项、通配符
和其他不合法生产配置仍会拒绝启动。

生产 `TRUSTED_HOSTS` 只列公网域名时，Platform API 会额外允许 Compose 内部 DNS
主机 `api`，供 Catalog、Order、Support、ERP 通过带内部令牌的 RPC 调用；它不替代公网
域名白名单。

迁移同时支持本地 SQLite 验证与 VPS PostgreSQL：涉及对象键约束时按数据库方言使用
相应的子串函数，发布前仍须在目标 PostgreSQL 上运行完整迁移。

Compose 的 `db-migrate` 服务继承与 `api` 相同的 `.env` 数据库连接；禁止把迁移任务
指向独立的本机默认库，否则会出现“迁移成功、线上 schema 未更新”的假阳性。
| `SECURE_COOKIES` | false | true |
| `KAFKA_RF` | 1 | ≥3（min.insync.replicas=2） |
| `RISK_WEBHOOK_SECRET` | dev | ≥32 字节随机 |

---

## 🧭 关键工程决策

| 决策 | 理由 |
|---|---|
| 事件只写 Kafka，relay/audit 分流 | Runner 主循环低延迟，审计与实时解耦 |
| 外层 Avro 强 schema + 内层 JSON payload | 开放式 Agent 事件与强类型的折中 |
| 风控评估在平台侧而非 Flink | 规则热更新无需重启流作业 |
| 交易面 VPS Compose 分服务、不迁移整站 K8s（T-BIZ4） | 二期瓶颈是功能覆盖而非编排；K8s 清单保留作沙箱/重估 |
| 交易面与数据面分离（ADR-01） | 云侧 VPS 扛不住 Doris；分析栈本机 compose，故障不伤交易 |
| `risk-metrics` 走 JSON 而非 Avro | 生产者本就是 `SimpleStringSchema`；Doris 直连现 topic，无需桥接 |
| 分析查询强制拼 tenant/env 谓词 | 杜绝调用方旁路过滤；查询层（`app.analytics`）与灌数层（`backend/analytics`）分家 |
| 席位用 Stripe 双订阅 | 绕开混合计费周期限制，proration 交给 Stripe |
| RLS + 应用层双重租户过滤 | 业务代码漏写 tenant_id 时数据库兜底 |
| Resume 走 `paused→queued` 重新入队 | 复用 Worker 锁/并发/接管，无第二条执行路径 |
| 先落检查点再改状态 | 状态=paused 即承诺检查点可用 |
| `PAUSED` 是 Worker 正常出口 | 不进 DLQ、不污染失败率统计 |
| Alembic 管理 schema | 可版本化升级，替代裸 `create_all` |
| 记忆关键词检索优先、embedding 可选 | 无向量依赖也能跑通；有 OpenAI 配置时自动增强 |
| Skill 导入仅 HTTPS + SSRF 防护 | 远程 Markdown 只作 instructions 存储，导入器不执行 |
| 一切带灰度开关 | 出问题可独立回退 |

---

## 🗺 一期说明与二期三期规划

> 权威长文：一期 [`docs/phase1/summary.md`](docs/phase1/summary.md) · 二期 [`docs/phase2/plan.md`](docs/phase2/plan.md) · 二期结项 [`docs/phase2/decisions/phase2-closure.md`](docs/phase2/decisions/phase2-closure.md) · 三期 [`docs/phase3/plan.md`](docs/phase3/plan.md) · 北极星 [`docs/microservices/2030_agent_native_architecture.md`](docs/microservices/2030_agent_native_architecture.md)

### 一期说明（已交付 · 约 2026-06 → 2026-08）

**目标**：建成可隔离 / 可审批 / 可计量 / 可观测的多租户 AI Agent 底座，并落地跨境多商家电商，形成三端协同。

**交付标准**：主路径可「注册开店 → 上架售卖 → 收款履约 → 售后客服」；平台侧可「治理运行 Agent、控预算、审高风险动作」。

| 域 | 一期落地 |
|---|---|
| **AI Agent 底座** | 8 步执行链路 · CAS 状态机 · pause/resume · 四级记忆 · Skill 目录 · 三后端沙箱 · HITL 审批 · 三级预算熔断 · 风控 DSL · Kafka/Redis 事件 · Flink 指标 |
| **买家商城** | 商品/库存 · 购物车 · Stripe/Waffo 支付 · 防资损（取消预检/webhook 复活）· 物流轨迹 · 优惠券 · 售后 · 工单 · SEO/SSR/`llms.txt` · React `/store/`（`/shopfront` 已 301） |
| **商家 ERP** | 租户唯一经营台：商品/库存/采购/履约/营销/客服 · 原子库存 · Agent 运营（补货/履约/报价审批）· 1688/MCP 扩展 |
| **平台 Console** | `/admin` 治理风控计费 · 多租户注册登录/OAuth/`switch-tenant` · 官网 + Tauri 桌面壳 |
| **工程化** | 微服务拆分（catalog/order/erp/support + agent）· Alembic + RLS · VPS Compose 分服务 · CI（pytest/RLS/冒烟/GHCR） |

**一期明确未做 / 仅部分落地**（留给二期）：复杂促销引擎、完整多币种定价、部分退款语义、站内搜索、开放 API、以及 Agent 四引擎 / RSI 等（详见 summary §7）。

<details>
<summary><b>一期已勾选里程碑（工程项）</b></summary>

- [x] GitHub Actions CI（pytest + RLS 校验 + compose 冒烟 + GHCR 发布）
- [x] Agent 长期记忆（摘要 + memory_items + 工具 + API）
- [x] Skill 精选目录与安全 URL 导入
- [x] pause/resume 端到端集成测试
- [x] 工具幂等缓存（resume 不重放已执行 tool call）
- [x] 平台级风控规则（`is_platform_admin`）
- [x] Paused Run 超 7 天自动 cancel + 通知
- [x] 长会话检查点 `messages` 溢出转存 S3 引用
- [x] Flink Application 模式 + S3 checkpoint
- [x] 多租户在线切换（token 交换端点）
- [x] 电商微服务拆分 + ERP 经营闭环 + 商城防资损链路

</details>

### 二期（已结项 · 2026-08-17）

**一句话**：一期建了底座（隔离/队列/沙箱/计费/审批）；二期建成 **Agent 四引擎**，并用跨境电商把引擎跑穿——v5 曾重排为先补电商动作空间，引擎与舰队在批次 F 收口。

结项决策见 [`docs/phase2/decisions/phase2-closure.md`](docs/phase2/decisions/phase2-closure.md)：不等电商 prod 经营指标满足才结项，那类指标改为三期持续监控。

```
┌──────────── X 应用层 ────────────┐
│ 跨境电商（第一个）· 内容/SEO（第二，证伪）│
└────────────────┬─────────────────┘
                 │ Domain Pack 六件套
┌────────────────▼─────────────────┐
│ Loop · Graph · Harness · RSI 四引擎 │  ← 二期主交付（批次 F）
└────────────────┬─────────────────┘
                 ▼
┌──────── 平台底座（一期已建）────────┐
│ 多租户 RLS · 队列 · 沙箱 · 计费 · HITL │
└──────────────────────────────────┘
```

| 引擎 | 二期要点 |
|---|---|
| **Loop** | 可插拔循环范式（ReAct / Plan-Execute / Reflexion / Debate）· Critic · 上下文组装策略化 |
| **Graph** | 图 ↔ Agent 双向嵌套 · Saga 补偿 · HITL 一等节点 · 动态子图 |
| **Harness** | 统一工具注册表 · Eval Harness · Environment SDK · 结构化证据链 |
| **RSI** | 自改进雏形（L-A~L-E 窄通路）· **门禁完整不打折**（Eval Gate / 限速 / L-X 禁改） |

**Domain Pack 六件套**（换业务不换引擎）：Tools · Signals · Playbooks · Objectives · Environment · Evals。第二应用定为**内容/SEO 代运营**，契约定稿阶段即做双域纸面校验（见 `docs/phase2/engine/domain-pack-contracts.md`）。

| 批次 | 周期 | 内容 |
|---|---|---|
| **A · 极简地基** | ~3 周 | 不可追溯四项（漏斗/`decision_outcomes`/驳回样本/轨迹格式）· `PaymentProvider` 抽象 · 成本可见 · **启动支付/税务商务申请** |
| **B · 交易与资金** | ~8 周 | 订单完整性 · 价税合规 · RMA · 欧美本地支付 · 汇率与对账 |
| **C · 转化** | ~10 周 | 站内搜索（含搜索词落表）· 促销引擎（可程序化）· 商品模型 · 装修/UGC · SSR |
| **D · 履约与平台化** | ~10 周 | 分仓/库存完整性 · 开放 API+Webhook · 细粒度权限（含 agent 身份）· 多店多站 |
| **E · 客户渠道与亚太** | ~8 周 | 通知中心（LINE/Kakao/WhatsApp）· 会员/B2B · 亚太支付/税务/物流 |
| **F · 引擎与 Agent** | 已交付 | 契约落码 · 四引擎 · Eval · 仿真器 · Agent 舰队 · RSI 雏形 · SEO domain 证伪 |

批次 **A–F 已合入 main**。电商 prod 列指标改为三期持续监控，不挡结项。

**二期明确不做**：通用 Agent 市场、任意业务无契约接入、放开 RSI 改自身安全边界、把电商特例写进引擎层。

### 三期规划（进行中 · Agent Intelligence & Learning Platform）

**一句话**：从 Agent 执行平台演进为学习系统——数据地基（Doris）+ Eval/Reward + 双闭环（实验/训练）。

三期新增 **3J Agent Integration & Control Plane**：Agent 拥有独立的应用/能力/数据源/连接器/绑定管理端（Agent Console），以 Manifest/Capability/Connector Contract 接入 MAPstore、量化、工业及其他行业应用。ERP 仍负责电商交易，Admin 仍负责平台治理；接入授权、`secret_ref`、租户/env/操作范围、健康和审计统一归 Agent，X 应用不得直连控制面数据库，也不得复制接入事实。

权威：[`docs/phase3/plan.md`](docs/phase3/plan.md) · [三期当前审计摘要](docs/phase3/summary.md) · 批次计划 [`docs/phase3/`](docs/phase3/) · 数据面 [ADR-01](docs/phase3/adr/ADR-01-doris-architecture.md) / [ADR-02](docs/phase3/adr/ADR-02-doris-table-model.md)

> **2026-08-31 状态快照**：三期不再使用总百分比汇报，按下表逐批次标记「已完成 / PARTIAL / 未完成」，并明确列出已落地能力和本地剩余项。**生产环境部署与验收不纳入本地三期完成状态**，单独跟踪。

| 批次 | 内容 | 文档状态 |
|---|---|---|
| **3A 数据地基** | `domain-events` · Doris 事实/ODS/DWD · Flink→Doris sink · Lake · 查询服务层 | **本地完成**：v3 事件、结算器、Platform→ERP durable relay、Doris/Flink/Lake 代码、对账与本地验证已落地；长期运行与故障恢复归部署验收 |
| **3B Eval 智能** | EvalRegistry · Judge · 背离监控 · Reward · 标注 | 已完成（含 Console Eval / Annotation 页） |
| **3C Optimization Platform** | OptimizationJob · RSI 窄通路 · Candidate / Gate | **本地完成**：统一 Job、各层窄通路、Workflow Experiment draft 与 Memory/RAG seam 已落代码和定向验证 |
| **3D Experiment Platform** | Experiment Service · 永久 holdout · Shadow / Canary / A-B / MAB · Promotion / Rollback · Drift | **本地完成**：平台代码、simulation/shadow authority、晋级/回滚契约和本地回放已落地 |
| **3E Dataset & Training** | Dataset Factory · Training · Distillation · Model/Reward Registry | **本地完成**：ContinuousTraining 先持久化并回读 scope-bound queued Run 后诚实停止；独立 completed-run authority 再将外部 succeeded receipt 接入 Registry admission→non-serving shadow→lineage；metadata read/diff/export 已有严格 HTTP seam；外部 authorizer/audit/object store/worker/GPU 保留为注入点 |
| **3F Policy Learning** | OPE · Signal Adapter · Policy Candidate · Process Reward · Shadow Adapter | **本地完成**：Signal→Bandit/OPE→Tool Policy Candidate→Gate→3D simulation draft 单一编排入口已落地；RM/Process Reward 诚实标记为未消费注入边界 |
| **3G Continuous Intelligence** | Continuous Eval/Training/Optimization · Auto Experiment/Promotion | **本地完成**：五类训练触发、持久 ledger、自动实验及 sim 白名单 L4 Promotion 全循环已落地，prod 强制转人工 |
| **3I 数据中台** | Metric Registry · DWS · Data API（指标口径唯一） | **本地完成**：Registry、DWD/DWS/ADS、Data API、DQ、Catalog、报表与定向测试已落地 |
| **3J Agent 接入控制面** | Agent Console · Application/Capability/DataSource/Connector/Binding · secret_ref · 租户/env/操作范围策略 · MAPstore/行业应用接入 | **PARTIAL**：控制面、Console、API、策略和本地验收已落地；DataSource rotation/revoke、durable lifecycle/connector-test audit 与 registry-backed ConnectorRuntime 已接入独立 `AGENT_CONTROL` authority（opaque `secret_ref`、semver patch、durable idempotency、退役级联）；真实 Secret Manager/live provider、PostgreSQL RLS/DR 和 MAPstore 端到端待验 |
| **3H Hardening** | 压测 / HA / 安全 / DR · artifact 完整性 · 四层删除治理 | **本地完成**：artifact SHA-256 authority、四层删除协调器，以及负载 P95/清理回读、manifest 备份恢复、ACL 越权负测和四类 Chaos 的 fail-closed 本地工具均已落地；真实基础设施运行与 RTO/RPO 归部署验收 |

#### 3H 本地硬化演练边界

`LocalLoadDrill`、`LocalBackupRestoreDrill`、`LocalAclDrill` 与
`LocalChaosDrill` 统一要求 `hardening-*` 专用租户和 `sim` 环境，并将负载清理、
恢复 manifest/readback、跨租户/env/任意 SQL/内联凭据/无审批写入拒绝，以及
消费者宕机、Doris 不可用、训练中断、结算器落后四场恢复信号绑定到精确、
secret-free receipt。异常、额外字段、scope 漂移或未验证回读一律失败关闭，Chaos
无论成功失败都执行 stop。证据见
[`batch3H0-4-local-hardening-verification.md`](docs/phase3/evidence/batch3H0-4-local-hardening-verification.md)。
这些工具不创建真实基础设施客户端，也不把本地 injected authority 外推为真实规模、
ACL、备份恢复、RTO/RPO 或生产故障演练证据。

#### 3E/3G 本地模型生命周期边界

ContinuousTraining 在 durable queued Run readback 后返回 `training_queued`，不会在同一
调用里假装 worker 已完成。`LocalModelLifecycleAdapters` 在后续收到外部 succeeded
receipt 后，将 `model_eval` 和 `shadow` 阶段接到显式注入的 completed-run、Registry、
shadow 与 lineage authority；仅接受
独立 `succeeded` TrainingRun receipt，并要求 Registry admission 精确绑定
tenant/env/run/model/artifact。最终 shadow 必须 `serving_enabled=false`，且
TriggerEvent→TrainingRun→ModelVersion→Experiment lineage 回读成功。Distilled 与
Reward Model 复用同一条 receipt 合约；scope 漂移、字段歧义、未成功 run、serving
shadow 或 prod 事件均在下游调用前失败关闭。证据见
[`batch3E-model-lifecycle-local-verification.md`](docs/phase3/evidence/batch3E-model-lifecycle-local-verification.md)。
该闭环不启动 worker/GPU，也不把 injected Registry/Gateway 当成真实部署。

#### 3C2-3 Workflow → 3D Experiment draft 边界

Workflow/Planning Optimizer 仍然只产生提案和人审，`apply_workflow_change` 的
hard tripwire 不变。`WorkflowOptimizationDraftService` 建立本地
Candidate → 真实 `gate_change()`（含 held-out）→ human review → 3D draft 链：
它只接受可回放 SHA-256 evidence 与时效/安全角色约束的人审 receipt，自己构造
PLAYBOOK/L-C candidate 和内部 canonical gate binding，红闸零 Experiment，绿闸仅
evaluation/rank/close 并由 `persist_job()` 自动落 Candidate，绝不 `mark_applied`。
tenant/env、workflow version、candidate/evaluation、idempotency、lineage、scope/extra/
伪造/冲突和 credential-shaped 输入均严格校验。
service 还要求显式 `evaluation_authority`/version；完整 EvalSuite（含实际 held-out
selection）fingerprint 与 reward 进入 Candidate preflight identity，既有 Job 会核对
kind/closed status/objective，故同 idempotency 不能通过替换 suite/authority 或 reward
把历史 red gate 改写为 green draft。
`ExperimentServiceWorkflowDraftAuthority` 已通过现有 `create_experiment()` 建立真实
SQLite 3D `simulation` draft：审计 envelope 持久于专用 `traffic_policy` 字段，两个
variant 均为 `serving_enabled=False` / `shadow_only=True`，同 idempotency 可跨新
session replay、不同 payload 在新写前拒绝。它不执行 Workflow、不分配流量、不晋级，
也不提供 apply。详见
[`batch3C2-workflow-experiment-draft-verification.md`](docs/phase3/evidence/batch3C2-workflow-experiment-draft-verification.md)。
该 seam 仍是 **PARTIAL**：这些 Workflow 审计字段目前是 authority-owned envelope，
不是 3D 一等列；`persist_job()` 与 3D draft 目前是两个 commit，尚无跨资源原子事务；
PostgreSQL/RLS、真实 EvalRegistry、跨进程并发唯一性和生产 shadow/执行验证仍待接线。

#### 3F Tool Policy Optimization 的本地闭环

Tool Policy Optimization 只接受经独立 authority 校验的 completed/frozen `tool_use`
Dataset publication receipt，且 request action allowlist 必须精确匹配构造时固定的
allowlist。它复用 PolicyPipeline 做离线 OPE，先以保守 safety/cost 置信边界
fail-closed，再调用仓内唯一 canonical `gate_change()`（含 held-out），最后要求严格
人工 review receipt，才可提交 existing 3D experiment 的 `simulation` draft。候选是
既有 policy/routing artifact 的 `MODEL`/L-A，不是新增工具实现，绝不伪造 `TOOL`/L-D。
通过 canonical gate 与人审的 candidate 先经 existing OptimizationJob/`persist_job`
持久化并回读，再交 3D authority；tenant/env/dataset/version、candidate、lineage/replay
fingerprint 与 idempotency 都绑定。Candidate payload 会持久保存 secret-free request
governance fingerprint/envelope（actor、dataset identity、allowlist、replay 与 guardrail
阈值）；跨新进程/session 的同 key 重放也会拒绝任一 envelope/payload 冲突。任一 receipt、guardrail、
canonical gate、review 或 authority 缺失即 fail-closed。

该接线硬性拒绝 `prod`，只允许 L-A、`serving_enabled=false` 的候选以及 draft
submission；draft 不是 shadow observation、训练完成或流量放行，绝不自动进入 prod/L5。
本地证据使用 SQLite 与 injected dataset/review authority，尚未连接真实 Dataset
Registry authority、HTTP/3J RLS、真实评测数据或生产 3D execution/traffic。

#### 3G0 Continuous Eval durable trigger replay

`ContinuousEvalTriggerConsumer` 只接受冻结的 scheduled/drift domain-event
envelope，并先向既有 `ContinuousEvalRegistryAdapter` 核对 suite scope。稳定评测的
run/result 必须由 Registry authority commit 后才能 ack；新 consumer/new SQLite
session 的同一 event 仅从既有 Registry evidence 回放同一 receipt，不会重跑评测。
`ContinuousEvalReport` 只描述本次执行：首次 stable report 后仍必须二次 readback
exact Registry receipt，才会 cache/ack；缺少 readback 绝不把 report 或内存状态伪装成
durable receipt，且 readback 的 status/run id 必须与该 report 精确一致。
replay authority receipt 必须精确回显 event id、envelope fingerprint、tenant/env/suite
scope、稳定 status、run id 与完整 trigger lineage；同 event id 的 payload/lineage
mutation、歧义或伪造 receipt 都在任何新 run/result 前 fail-closed。ack callback 失败不
nack 已持久结果；同 consumer retry 也会再读 Registry，不能只用内存 receipt 重新 ack；
临时 authority/readback 缺失仍按 retryable nack 处理。

这仍是 SQLite 与 injected ack/nack 的本地 seam：不启动 Kafka consumer、cron、线程或
wall-clock loop，未连接真实 Kafka ACL/consumer group、生产 EvalRegistry、3D drift
subscription 或真实告警传输，状态保持 **PARTIAL**。

#### 3E Dataset metadata 的应用访问与审计门禁

`DatasetMetadataAccessService` 复用 Dataset Registry metadata authority 的既有脱敏
read/diff/export 结果，但不会直接向应用释放。调用须带精确 request scope
（request、tenant/env、actor、dataset、operation 与版本）；仅同 scope、固定安全角色、
authority/version 与 aware time 的 allow receipt 才能继续，export 还要求安全的
approval reference。执行后必须取得同 scope 的审计 ack，才会返回 metadata；缺少或伪造
authorization/audit receipt、跨 scope、凭据形输入或审计故障均 fail-closed。export 仍受
底层 frozen-version 和既有 export authority 双重约束。

该接线现已有严格的 `POST /v1/dataset-metadata/read`、`diff`、`export` HTTP 适配器：
请求体拒绝额外字段和凭据形输入，登录身份必须与 tenant scope 一致，export 必须携带
与 authorization receipt 完全匹配的 approval reference；任何 authority、Registry 或
审计 ack 缺失都不会返回 metadata。默认依赖仍刻意为空，因此当前仍是 SQLite 加
injected authorizer/audit/export authority 的契约验证；尚未接真实 3J RLS/identity
provider、持久审计服务或对象存储，不能视为生产访问审计已验。

#### 3E/3G 连续训练的数据发布门禁

连续训练不会因为 DatasetVersion 已冻结就直接创建 TrainingJob。相同 context 的
FactoryResult 必须先经 Registry 审批并冻结，再由显式注入的 publication authority
发布 Parquet、持久登记精确 object inventory。Parquet authority 必须在任何 source
payload/materialisation 读取前返回严格 receipt，receipt 精确绑定 request、tenant/env、
dataset/version、actor、operation、规范 object key、row count 与由 Registry metadata 和
已准入 sample hash 组成的 source commitment；随后逐样本 canonical hash 校验才允许
序列化。完成前会回读实际持久化 Parquet bytes，核对最终 body SHA-256 和 row count，再写
inventory；最终 body hash 不会被伪装为预授权承诺。quality gate 仅接受绑定
`continuous-publication-{event_id}`、tenant/env/dataset/version/manifest、精确行数、
固定 `map-datasets` bucket 与规范 object key 的 completed receipt。缺少 authority、
发布失败或 receipt 任一 scope/identity 不匹配均 fail-closed 并返回可重试 gate 失败；
冻结版本会在相同 context 的后续调用中再次尝试发布，成功后才允许进入 TrainingJob。
成功路径会清除内存中携带样本的 FactoryResult 缓存，gate 输出和 lineage 不携带样本
payload。

0152 另把 publication request 持久化为 Platform-owned replay authority：同一
request ID 的 scope/actor/Factory 指纹变化在 publisher 调用前拒绝；失败只留下
无 receipt 的 `partial` 状态，成功才允许严格、无 secret 的 completed receipt 重放。
重放会再核对冻结 Registry 与 object inventory，未知 JSON 字段、跨 scope/hash、非
bool 标记或非 aware 时间均 fail-closed。SQLite 已覆盖跨新 service/session 的零
publisher replay 与 request-ID 唯一约束；生产 PostgreSQL 并发 lease/RLS 仍未验。

该接线的本地证据仅覆盖 SQLite 与 fake object store 的
Factory → Registry freeze → Parquet inventory → quality gate 路径；尚未连接真实
PostgreSQL/RLS 或 MinIO/S3，也不代表真实训练、GPU、Gateway shadow 或生产流量已验。

#### 3H5 四层删除：已实现边界与未签署出口

0151 将 Dataset 的 legal-hold/retention/reference 决定和 publisher 的单对象 inventory
持久化；Dataset execution seam 只用该固定对象，exact delete/readback=absent 后才受控
删除对应 metadata。Dataset object adapter 默认关闭，Raw Lake 也只允许固定的
`events/{env}/{tenant}/`、`trajectories/{env}/{tenant}/` 前缀。0150 durable deletion
ledger 与 strict completed receipt→ledger bridge 在 SQLite/注入 authority 下隔离验证，
不是 production coordinator。

状态保持 **PARTIAL**：真实 PG catalog 仍有表缺 `env`，Doris 固定 allowlist 也有
`env` schema gap；Raw/Dataset 尚未跑真实 S3/MinIO ACL/readback。没有生产
coordinator、真实 RLS、跨租户回读或跨进程 worker/API retry 演练，不能把局部 seam
或 completed receipt 当作四层删除已完成。

**数据面部署（ADR-01）**：本机 Docker Compose 单节点 Doris FE+BE；交易面（VPS）与数据面分离，数据面故障不伤交易。查询只走 `app.analytics`（强制 tenant/env 谓词），X 应用不直连 Doris。

#### Admin 商城数据接线（2026-08-27）

- Admin 商品列表以 Catalog 为唯一数据源：有在售 SKU 时，库存、低库存和安全库存均按 SKU 聚合；只有无 SKU 商品才回退 SPU 库存。界面会标明 `SKU` / `SPU`，并禁止在 Admin 误改 SKU 商品的 SPU 库存。
- “商家经营概览”只统计已经存在 `seller_shops` 门面的租户，不再把平台内部租户、账号租户或 Agent 租户误算为商家。
- `/v1/platform/data-health` 由 Catalog 实时计算在售商品、SKU、分类、缺分类、缺主图和低库存，不再使用已失效的通用数据基线；兼容的 `seed-baseline` 只返回标记为 `live_snapshot` 的实时快照，不写入伪基线。
- `/v1/platform/commerce-health` 检查 Platform API 的 PostgreSQL/Redis，以及 Catalog、Order、ERP、Support 四个商城服务的 `/readyz`。Admin 商城运维页不再展示 Agent/数据管道心跳。
- Admin 经营、店铺、提现、支付、商品、分类、订单、优惠券、内容、博客和运维查询均区分“真实空数据”与“接口失败”，失败时显示原因与重试入口。
- `/v1/platform/server-health` 明确为 Platform API 容器视角；`/v1/platform/logs` 明确为当前 API 进程内存日志（非持久、重启清空），避免把它误认为全服务器或全商城服务日志。

#### 三期 3D 实验平台（已交付）

3D 将优化环的 **Candidate → Experiment → Production** 闭环接入平台：

- Experiment Service 是唯一 Authority，实验指标和 Guardrail 统一引用 Metric Registry；`env` 强隔离，生产晋级只接受 prod 样本。
- 永久 holdout 默认保护 10% 单元，所有 assignment/apply 路径强制拦截；Guardrail 劣化会自动停止实验并提交回滚联动。
- Shadow 决策与反事实结果物理落表；Canary / Progressive Rollout 禁止跳级，并按 `2×observation_window` pacing。
- A/B 显著性分析、epsilon-greedy + EWMA MAB、Promotion 与 rollback/pin/freeze/disable/replay/reproduce 六操作均保留审计和 lineage。
- 九类 Drift 检测（PSI/KS）接通 Detect → Alert → Eval → Candidate/Retrain 响应链。

实现入口：[`docs/phase3/batch3D-plan.md`](docs/phase3/batch3D-plan.md) · Alembic `0127`–`0130` · `agent/intelligence/experiment/`。

---


## 🔧 故障排查

| 现象 | 处理 |
|------|------|
| 登录 401 / 表不存在 | `python scripts/init_db.py` 或 `alembic upgrade head` |
| 发消息后无响应 | 确认 worker 运行：`docker compose ps worker` |
| 403 tenant paused | 风控页解除租户暂停 |
| 429 throttled | 见 `/v1/risk/pause/status` |
| Kafka 事件不通 | 检查 `event-relay` / `risk-consumer` 日志；容器内 `KAFKA_BOOTSTRAP=kafka:29092` |
| Doris 起不来 / 无 BE | `docker compose logs doris-fe doris-be`；FE HTTP `:8030`，查询口 `:9030` |
| 本机连不上 Postgres/Redis/MinIO | 宿主端口是 `5433` / `6380` / `29000`，不是容器内默认口 |

```bash
docker compose logs -f api worker scheduler
docker compose logs -f risk-consumer flink-jobmanager doris-fe
```

---

## 🤝 贡献

欢迎 Issue / PR。提交前请确保：

1. ✅ `cd backend && pytest tests/ -q --cov=app --cov-fail-under=40` 全绿（或 `--no-cov` 快速本地跑）
2. ✅ 重大功能附带**灰度开关**
3. ✅ 数据模型变更附 **Alembic 迁移**
4. ✅ 安全相关变更附**测试用例**
5. ✅ **目录/模块/边界/拓扑有变时，同步更新「📂 项目结构」与「🏗 架构总览」**（AI 同样强制遵守）

---

## Phase 3 本地收口日志

- 2026-09-02 · 生产支付闭环与 ERP 营销分库修复：Stripe 沙盒真实完成下单、支付 Webhook、全额退款与库存回补，订单状态由 `paid` 收敛为 `refunded`；发布后日志发现 ERP 营销表未进入拆库 registry/bootstrap，现将 11 张营销权威表显式归属 ERP、补齐 split metadata import 与边界回归，生产 ERP 库按当前模型幂等 bootstrap 后重新验证支付事件。该验证仍是 Stripe test mode，不代表 live-mode 收款资质或真实资金结算已启用。
- 2026-09-02 · CRM/营销竞品能力补齐：CRM 新增租户级多销售管道、可配置有序阶段、唯一启用默认管道、动态关闭语义、跨管道 from/to 历史、重开约束、历史引用删除保护及按管道/阶段/币种聚合；营销 Flow 新增白名单 first-match split 与确定性 exit，Provider feedback 新增数据库唯一回执、精确重放、单调严重度、hard bounce/complaint 全局 suppression、频控联动以及 Campaign/Variant 退信投诉指标。新事件持久区分显式/缺省 `occurred_at`，迁移链当前 head 为 `0177`。按本轮用户要求未执行单元、集成或端到端测试；仅完成相关 Python `py_compile`、ERP TypeScript `tsc --noEmit` 与 diff whitespace 检查，不代表生产 PostgreSQL 迁移、真实邮件/SMS Provider 回调或生产发布已验证。
- 2026-09-01 · Shop 竞品履约对齐：新增租户级订单物流/分仓规则、优先级首命中、真实订单预览、规则 CRUD/启停与 ERP 配置页；规则决定固化到批次并进入审计。真实发货从固定默认仓改为目的地区域 + 优先级 + 整包可用库存路由，重复 SKU 聚合校验，规则仓不可用时失败关闭。新增迁移 `0176`，已通过 SQLite 空库 `0001→0177` 完整迁移链、`0177→0175→0177` 往返、101 项履约/库存/Saga/ERP 相关回归（修正 1 个测试隔离后复跑通过）、ERP TypeScript typecheck 与生产构建；不代表生产 PostgreSQL、外部渠道订单同步或真实物流商联调完成。
- 2026-09-01 · Waffo 订阅回调资金安全：移除进程内 LRU，新增与 `BillingAccount` 同属 PLATFORM 且同事务提交的 append-only delivery receipt；精确重放不再重复延长周期，失败可重试，同 ID 异 payload 冲突失败。新增单头迁移 `0174`，已通过 SQLite 空库完整迁移链及 `0174→0173→0174` 往返；该记录不代表真实 Waffo webhook 或生产 PostgreSQL 演练完成。
- 2026-08-31 · Model Routing serving authority：MODEL OptimizationJob 的批准证据与 provider 权重在同一 PLATFORM 事务落地为不可变版本，支持幂等 apply、active compare-and-set 回滚和 Router 每请求读取；Registry 只解析正权重 serving Deployment。新增单头迁移 `0173`。该记录只证明本地 authority/失败关闭，不代表真实 provider shadow/canary、线上成本/延迟窗口或生产回滚演练完成。
- 2026-08-31 · 非营销/CRM MVP 收口：资金/Webhook/订单、通知与连接器、APAC、
  B2B/订阅、Agent/Dataset 和分库所有者边界完成失败关闭与定向验证；Outcome 事件改为
  PLATFORM 事务 relay 后经幂等 RPC 进入 ERP outbox，新增单头迁移 `0172`。该记录不代表
  真实支付/provider/Secret Manager/object store/PostgreSQL 或生产发布已验。
- 2026-08-24 · 3J4 AccessPolicy runtime：已验证已提交的 `ControlPlaneRegistry`
  policy receipt 经公开 scoped readback → `RegistryAccessPolicyLoader` →
  `AccessPolicyRuntimeChecker` → `ConnectorRuntime` 的本地调用边；同一注入 runtime
  在另一 authority session 提交 revoke 后会重新读取并拒绝，不能复用 ORM stale
  active policy。该验证仅使用 SQLite/injected transport/secret resolver；真实
  PostgreSQL RLS、Secret Manager、approval authority 与生产 connector 仍未演练。
- 2026-08-24 · 3E5 Distillation → queued Training：删除原内存 evaluator/registry/gateway 伪成功路径；强模型标注经 Factory 写入真实 Dataset Registry，显式人审后冻结，再持久化精确 Config/Job 并通过既有 Submission authority 写入唯一 queued Run。跨 session 重放绑定请求、Dataset、审批与 submission lineage；descriptor 临时失败仅保留 frozen Dataset，精确重试不重跑 teacher/Factory，变异请求零新增。该状态不代表训练完成、模型准入、shadow 流量或生产部署。
- 2026-08-24 · 3E3 Model Registry admission：Registry artifact 的 canonical URI/SHA-256 经显式 byte authority 验证后才可进入既有 evaluated gate；artifact 与 EvalSuite/benchmark 身份持久绑定，跨 session 精确重放不重读对象。该闭环仅为本地 SQLite/fake object storage 验证，不代表生产 S3/IAM、部署或 serving 已完成。
- 2026-08-24 · 3E4 TrainingJob → TrainingRun：冻结 DatasetVersion 与同租户/env TrainingConfig 先持久化并回读 queued TrainingJob，再经既有 Trainer Adapter submission authority 写入并回读唯一 queued TrainingRun；重放绑定完整 job/run/descriptor 身份，失败保留 Job 且不伪造 Run。该闭环仅落本地训练元数据，不启动 trainer、GPU、provider 请求或生产部署。
- 2026-08-24 · 3E0 Factory → Dataset Registry：确定性 FactoryResult 经全量 scope、manifest、治理字段预检后原子写入 Dataset/DatasetVersion/Split/Sample；样本 payload 不落库，跨 session 重放不重复，已批准或冻结版本仅按不可变身份只读复用。该闭环仅验证本地 SQLite 元数据，不包含 Parquet/Object Storage 或生产部署。
- 2026-08-24 · 3E0 Registry Metadata：本地链路已贯通 Factory build → 四表 Registry draft → 人审冻结 → metadata read/export；read/diff/export 对 version 与全部 Split/Sample scope fail-closed，并递归脱敏凭据、拒绝导出 payload/prompt。export 仅产生带 SHA-256 的元数据 manifest，不读取 Parquet/Object Storage bytes，也不代表 HTTP 或生产授权已接入。

---

## 📄 License

[MIT](LICENSE)

---

<div align="center">

**核心理念：多商家隔离 · 微服务履约 · 三端协同 · 内置智能体自动化 · 全程可计量可审计**
</div>
