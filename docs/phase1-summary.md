# MAP 一期工作总结

日期：2026-08-10  
范围：整平台一期（AI Agent 底座 · 跨境商城 · 商家 ERP · 平台 Console · 基建工程化）  
形式：正文偏产品能力、迭代脉络与关键决策；文末附工程索引与文档链接。

---

## 1. 概述

### 1.1 目标

一期目标是建成**可隔离、可审批、可计量、可观测**的多租户 AI Agent 底座，并在其上落地跨境多商家电商能力，形成三端协同：

| 端 | 角色 | 入口 | 主要使用者 |
|---|---|---|---|
| 平台管理端（Admin / Console） | 平台运营、租户与商家治理、风控与运维 | `/admin/` | 平台管理员 |
| 商家后台（ERP） | 开店、商品、采购、履约、营销、客服、Agent 运营 | `/erp/` | 商家租户 admin/operator |
| 买家商城前台（Storefront） | 浏览、加购、下单、支付、售后、工单 | `/shopfront/` | 海外买家（可游客下单） |

另有 Agent Client 工作台、官网落地页与 Tauri 桌面端，分别服务智能体对话、获客下载与桌面壳体验。

### 1.2 时间与定位

- **时间跨度**：约 2026-06 初启 → 2026-08 三端与供应链经营闭环基本成型。
- **产品定位**：Shopify 式多商家开店 + 内置 Agent 自动化。
- **一期交付标准**：主路径可「注册开店 → 上架售卖 → 收款履约 → 售后客服」，同时平台侧可「治理运行 Agent、控预算、审高风险动作」。

### 1.3 解决的核心问题

| 痛点 | 一期答案 |
|---|---|
| 多商家数据串台 | 应用层 `tenant_id` 过滤 + PostgreSQL RLS 双重兜底 |
| 高风险自动化不可控 | HITL 审批 + 声明式风控 + gVisor/Docker/local 沙箱 |
| 模型/运营成本失控 | 三级预算硬熔断 + EWMA 烧钱预测 + 成本选路 |
| 长任务崩溃丢进度 | RunState 检查点 + pause/resume + 工具幂等缓存 |
| 卖货链路资损 | 原子扣库存、取消预检、webhook 复活、退款对账 |
| 商家经营分散 | ERP 收敛为租户级唯一经营工作台 |

---

## 2. AI Agent 平台

### 2.1 核心执行链路（8 步）

```
①发消息 → ②鉴权/权限 → ③创建 Run 入队 → ④Worker 启 Runner → ⑤模型推理
                                                                    ↓
⑧结果回填(Artifact/Usage/Events/记忆) ← ⑦审批/沙箱执行 ← ⑥ToolCall→Guardrails/Policy
```

### 2.2 Run 状态机

```
queued ──► running ──► awaiting_approval ──► running
   ▲          │  │                            │
   │          │  └──────► paused ◄────────────┘
   │          │             │
   │          │   (resume: paused ──► queued 重新入队)
   │          ▼             ▼
   └──────  completed / failed / cancelled
```

要点：

- **CAS 状态变更**（`WHERE status=from`），Worker 与风控并发安全。
- **安全点暂停**：仅在 iteration 边界 / 审批间隙截停，保证检查点自洽。
- **PAUSED 是正常出口**：Worker ack 不进 DLQ，不污染失败率 EWMA。
- **Paused 超 7 天**：scheduler 自动 cancel 并通知。
- **长会话检查点**：`messages` 溢出可转存 S3 引用。

### 2.3 交付能力明细

#### 多租户隔离（4 层）

- **应用层**：ORM / API 自动注入 `tenant_id`
- **数据库**：PostgreSQL Row-Level Security 兜底
- **网络**：Sandbox NetworkPolicy 按租户隔离（K8s 模式）
- **配额**：Redis Lua 原子预占三级预算

#### 运行时与编排

- JWT（kid 轮换 + refresh rotation）→ TenantMember → Workspace
- Redis Stream / Kafka 双实现队列（按 tenant 分区有序）
- 分布式锁 + XAUTOCLAIM 故障接管
- Handoff 栈式交接、Agents-as-Tools 子代理
- 工具幂等缓存：resume 不重放已执行 tool call

#### Agent 记忆

- `session_summaries`：滚动会话摘要
- `memory_items`：四级作用域 `user` / `workspace` / `session` / `run`
- Runner 自动注入摘要 + 检索记忆；run 结束后自动摘要与低风险记忆捕获
- 工具：`memory_search` · `memory_write` · `memory_update` · `memory_forget`
- REST：`/v1/memories` CRUD + 关键词检索（embedding 可选；不可用时关键词降级）
- 安全：租户 / 工作区 / 用户可见性校验；类密钥内容不自动捕获

#### Skill 目录

- 内置精选目录（OpenAI / Anthropic 官方 Skill 等）
- HTTPS `SKILL.md` 安全拉取 + frontmatter 解析
- 预览后安装；同名冲突 HTTP 409
- 控制台配置页一键安装

#### 安全沙箱（3 后端可切换）

| 后端 | 隔离级别 | 场景 |
|---|---|---|
| `k8s+gVisor` | 内核级 | 生产 |
| `docker` | 容器级 | 单机 |
| `local` | 进程级 | 开发 / CI |

配套：HITL 审批闸门、AST 危险命令检测、SSRF 防护、租户策略、sidecar 产物回调。

#### 成本智能

```
有效成本 = 名义成本/(1-失败率) + 延迟惩罚
```

- 跨 Worker Redis 共享 EWMA；ε-greedy 探索 + 熔断 failover
- **三级预算硬熔断**：run / 租户日 / 平台日
- EWMA 烧钱预测 → 三级告警
- Stripe 阶梯 metered · 多币种 · 优惠券 · 双订阅（年付 licensed ↔ 月付 metered）· 席位 proration

#### 风控与可观测

- AST 白名单 DSL（拒绝注入）；Redis pub/sub 秒级热更新
- 动作：throttle / flag / pause / notify；cooldown 去重 + dry-run 回放
- RunEvent 全量审计（Kafka→PG 幂等）；OpenTelemetry Tracing
- 管理员审计回放、模型路由仪表盘、沙箱运维页

### 2.4 关键决策

- **模块化单体 + 多进程角色**起步（api / worker / scheduler / event-relay / audit-writer / risk-consumer 等），共享领域模型与 RLS，降低早期拆分成本。
- 电商能力成熟后再做垂直服务拆分（catalog / order / support / erp），Agent 引擎仍由总后端与 `agent/` 微服务承载。

---

## 3. 跨境商城（买家侧）

### 3.1 迭代脉络

一期商城不是单次上线，而是多轮补齐：

| 轮次 | 主题 | 主要内容 |
|---|---|---|
| 子项目一 · 卖货闭环 | 能卖、能收、能发 | 商品/库存、运费分区、下单、支付、手动发货、17TRACK、超时取消 |
| 支付履约完善 | 防资损 | 取消前预检、webhook 复活、继续支付、买家取消、管理端退款、邮件、国家下拉 |
| 第二轮 | 资金与转化 | Stripe 退款/争议对账、低库存预警、CSV 导出、购物车、下单邮件 |
| 第三轮 | 售后与运营 | 退款申请审批、看板指标、优惠券、确认收货、地址簿 |
| 第四轮 | 管理端效率 | 订单搜索、详情弹窗、券使用明细、图片上传、近 7 日趋势图 |
| 物流可靠性 | 承运商扩展 | `CarrierAdapter` 统一注册/轮询；未知承运商手工降级；状态前向转换 |
| 客服 / SEO / 前台 | 体验与增长 | 工单可用化、SEO/GA4/多语、React Storefront SPA |

### 3.2 订单与物流状态机

**订单**：`pending_payment → paid → shipped → delivered`  
分支：`pending_payment → cancelled`；`paid/shipped/delivered → refunded`（预留/已用）。

**运单（Shipment）**：`shipped → in_transit → delivered | exception`  
- 妥投同步订单 `delivered`；异常可见但不自动错误关单。
- 未配置 `TRACK17_API_KEY` 时：可录运单，轨迹显示「暂无轨迹」。

### 3.3 卖货闭环能力

- **数据模型（初版）**：`products`、`shipping_zones`、`orders`、`order_items`、`shipments`、`tracking_events`；订单存商品名/单价/地址 JSON 快照。
- **下单**：原子扣库存（`stock >= qty` 条件更新）；运费按分区复算，不一致拒单；国家不在分区 → 提示暂不支持配送。
- **支付**：Stripe Checkout / Waffo；`SHOP-` 订单号前缀与订阅支付分流；webhook 幂等。
- **超时取消**：scheduler 扫描约 30 分钟未付订单 → cancelled 并回补库存（后经预检加固，见下节）。
- **发货**：管理端录入承运商+运单号 → 注册轨迹查询（失败不阻塞）→ 定时批量轮询增量写事件。

### 3.4 支付履约与资金安全

- **取消前预检**：超时取消前查 Stripe session；已付则置 paid 而非取消；查询失败本轮跳过。
- **webhook 复活**：已 cancelled 后付款 → 原子重扣库存成功则复活为 paid；库存不足则自动全额退款并置 `refunded`。
- **继续支付** / **买家取消**：待支付订单可复用或重建收银台；取消回补库存。
- **退款对账**：`charge.refunded` 同步订单；`charge.dispute.created` 告警人工介入。
- **邮件**：支付成功、发货通知（SMTP 未配置时降级日志，不阻塞主流程）。

### 3.5 买家体验与营销运营

- 多商品购物车合并下单（分区可达性校验）
- 优惠券（percent / fixed、满额、次数、过期）；下单服务端重算折扣
- 地址簿、确认收货、售后申请（未发货 paid 可申请）→ 管理端审批退款
- 低库存穿越阈值邮件预警；订单 CSV 导出；看板 GMV / 今日单量 / 待发货 / 待售后 / 低库存
- 管理端：订单号/邮箱搜索、详情金额拆解、券使用明细、商品图片上传（DB 存图）、7 日销售趋势柱图

### 3.6 客服工单

- 租户隔离的工单队列；防丢消息；关联订单与访客入口
- 认领、回复、模板、状态流转；租户 admin 可操作本租户队列

### 3.7 前台与增长

- **静态原生 JS 店面**起步，后演进为 **React Storefront SPA**（`webfront/apps/shopfront`）
- 首页模块：轮播、分类、热门、促销（含倒计时等）
- SEO：动态 Head/Meta、JSON-LD、robots/sitemap、语义化结构；GA4；多语 i18n（约 20 语种路径）
- 后端另有 SSR / `sitemap.xml` / `llms.txt` 等可发现性能力

### 3.8 服务拆分

| 服务 | 职责 |
|---|---|
| `shop_catalog` | 分类、商品、规格、评价、图片 |
| `shop_order` | 下单、支付、退款、地址、优惠券、运费试算 |
| `shop_support` | 客服工单 |

### 3.9 关键决策

- **平台原生实现**（复用 FastAPI + 既有支付），不引入 Medusa/Saleor 等独立电商引擎。
- **USD 定价**面向海外买家（支付通道对 CNY 支持受限）。
- MVP 曾限制单商品下单，二轮起支持购物车多商品。

---

## 4. 商家 ERP

### 4.1 定位

ERP 是**租户级经营的唯一工作台**：商品、库存、采购、履约、营销、客服与 Agent 运营在此完成；平台 Admin 只做平台治理，不再承载租户卖货日常操作。

### 4.2 经营闭环

- 商品 / SKU / 仓库库存台账与流水
- 供应商、采购 PO、收货、对账、发运跟踪
- 刊登 / 搬家任务、履约批量发货、承运商配置
- 统计看板、站点 / 渠道相关能力
- 商城运营模块迁入：商城订单、售后审批、客服工单、优惠券等（租户作用域 API，不走 `require_platform_admin`）

### 4.3 可靠性加固

针对库存与任务的主要问题做了方案 A（原子 UPDATE + 单事务）：

- `atomic_adjust_stock`：条件更新防超卖，禁止静默截断为 0
- 首次建仓 `INSERT ... ON CONFLICT` 消除竞态
- `ship_batch` 单事务：扣库存与订单状态同提交，消除跨会话半成功
- 采集 / 搬家任务幂等与失败回滚约束
- 调拨锁序：先扣源仓、后增目标仓

### 4.4 Agent 运营自动化

将经营动作升级为可治理的 Agent Run，主要包括：

- 库存事件触发补货；补货本身作为 agent run
- 已付未履约监控、履约异常 Agent
- 供应商报价情报采集、价格风险监控、变更提案需审批
- 采购执行状态机、逾期巡检与升级、采购单与 agent run 关联
- 决策中心、规划守卫、审计控制、模型用量与可观测指标
- Outbox / 异步 source 队列，提升采集与导入韧性

### 4.5 供应链与平台扩展

- 1688 供应链编排、LLM JSON 抽取、MCP 工具（如 `sync_1688`、distribution.*）
- 分销 / 外部市场渠道、结算报表、打款网关
- CRM 联系人、工作流编排（workflow 定义 / 校验 / 触发 runs / 子流程）
- 连接器与供应商 webhook、采购跟踪环

### 4.6 关键决策

- 既有 ERP 商品/库存/采购/履约页保留为权威实现，不把 Admin 旧页整页搬迁复制。
- 仅把 Admin 上「商城运营缺失能力」补进 ERP；Admin 六大商城导航移除。
- 买家前台与 shop 微服务边界不变。

---

## 5. 平台 Console 与三端入口

### 5.1 入口矩阵

| 入口 | 形态 | 说明 |
|---|---|---|
| `/admin/` | React Console SPA | 平台治理、风控、运维、计费策略；子域名可 Host 改写直达 |
| `/erp/` | React ERP SPA | 商家经营工作台 |
| `/shopfront/` | React Storefront SPA | 买家商城（亦曾有静态原生 JS 版本演进） |
| Agent Client | `webfront/apps/client` | 智能体对话工作台 |
| 官网 `/` | 静态落地页 | 展示与客户端下载；管理端不占根路径 |
| 桌面端 | Tauri 壳 | 加载服务端 `/desktop/`；发版工作流独立 |

### 5.2 前端演进

1. 早期：后端 `StaticFiles` 托管原生 JS 控制台 / 商城 / platform 视图  
2. 拆分：Desktop workbench + Admin console 双入口  
3. Monorepo：`webfront/`（Vite + React + TS + Tailwind）多 app  
4. 部署：React 产物发布到 `/admin/`、`/erp/`、`/shopfront/`；子域名 307/改写避免白屏

### 5.3 账号与租户

- 邮箱验证码注册/登录（强制校验路径）
- 手机号验证码登录（unisms 主通道，Twilio 备选）
- GitHub / Google OAuth
- 多租户创建、登录选租户、在线 `switch-tenant`
- JWT refresh rotation、登出 jti 黑名单、限流与锁定

### 5.4 关键决策

- 根路径留给官网获客；管理端仅子域或 `/admin/` 可达。
- 三端视觉可共享设计令牌，但路由与权限边界严格分离（平台 / 商家 / 买家）。

---

## 6. 基建与工程化

### 6.1 数据与存储

- PostgreSQL 16 + SQLAlchemy async + Alembic（约 **77** 个迁移版本：初始 schema → RLS / 记忆 / 电商 / 履约 / 结算 / workflow 等）
- 全业务表 `tenant_id`；RLS 脚本与 CI 校验（含后续表补启用）
- Redis 7：分布式锁、配额、队列、pub/sub 桥接
- MinIO / S3：产物、安装包镜像、检查点溢出等

### 6.2 事件与流计算

- Kafka + Schema Registry / Avro（可降级纯 Redis 事件总线，本地可无 Kafka 跑通对话）
- 消费者：event-relay（→ Redis SSE/WS）、audit-writer、risk-consumer、DLQ / replayer
- Flink：1 分钟窗口聚合 → risk-metrics；Application 模式 + S3 checkpoint

### 6.3 部署与运行角色

| 角色 | 职责 |
|---|---|
| api | REST + SSE + WS + 静态托管 |
| worker | 消费 Run 队列，执行 Agent 主循环 |
| scheduler | 僵尸恢复、审批过期、paused requeue、商城超时取消、轨迹轮询等 |
| sandbox-reaper | 清理过期沙箱 |
| burn-monitor / billing-reporter | 预算燃烧、Stripe 用量上报 |
| 电商微服务 | catalog / order / support / erp 独立进程 |

本地：Docker Compose 60 秒可起（`SANDBOX_BACKEND=local` + `EVENT_BUS=redis`）。  
生产路径：K8s + gVisor RuntimeClass + NetworkPolicy；另有本地 K8s / frp 接入拓扑实践。

### 6.4 质量与发布

- GitHub Actions：pytest、RLS 校验、compose 冒烟、GHCR 镜像、Admin SPA smoke
- 桌面端独立发版工作流（多平台打包）
- 重大功能附**灰度开关**；模型/schema 变更附 Alembic；安全相关附测试
- 测试栈：pytest + httpx + fakeredis + aiosqlite 等

### 6.5 技术栈一览

| 层 | 选型 |
|---|---|
| API | FastAPI · JWT · SSE · WebSocket |
| DB | PostgreSQL · SQLAlchemy async · Alembic · RLS |
| 缓存/队列 | Redis 7 |
| 事件 | Kafka / Redis · Avro · DLQ |
| 流计算 | Apache Flink |
| 沙箱 | K8s+gVisor / Docker / local |
| 对象存储 | S3 / MinIO |
| 模型 | 多 Provider + 成本选路 |
| 计费 | Stripe · Waffo |
| 前端 | 原生 JS（遗留静态）+ React/Vite/TS/Tailwind（`webfront/`） |
| 桌面 | Tauri |

---

## 7. 一期边界与未做

一期已形成「开店卖货 + Agent 治理运行」主路径。下列项明确不在本期闭环，或仅部分落地：

### 7.1 电商业务

- 多币种完整定价体系、复杂促销引擎
- 部分退款语义（当前偏全额 / 争议人工）
- 写评价、合集、博客、Newsletter、推荐有礼、联系表单服务端、服务端心愿单等店面增长接口（前端多已占位，见 `docs/backend-api-gaps.md`）
- 动态 sitemap 与部分 SEO 服务端路径对 React 前台的完全对齐

### 7.2 平台与架构

- 遗留 platform 商城 API：可按 ERP 迁移完成度逐步下线，非一期必删
- Agent 身份资产、跨组织直连协商、自主意图引擎等演进能力另文规划（见 `docs/microservices/2030_agent_native_architecture.md`）

---

## 8. 工程索引

### 8.1 入口与代码包

| 类型 | 路径 |
|---|---|
| 平台管理端 | `/admin/` · `webfront/apps/console` |
| 商家 ERP | `/erp/` · `webfront/apps/erp` · `services/shop_erp` |
| 买家商城 | `/shopfront/` · `webfront/apps/shopfront` ·（遗留）`backend/app/static/shopfront/` |
| Agent 工作台 | `webfront/apps/client` |
| Agent 微服务 | `agent/`（`/v1/agents` · `/v1/models` · `/v1/memories` · `/v1/skills`） |
| 总后端 | `backend/`（api / worker / scheduler / eventbus / risk / runtime …） |
| 共享前端包 | `webfront/packages/shared` |
| API 文档 | `/docs` · `/redoc` |

### 8.2 电商微服务（默认端口）

| 服务 | 端口 | 主要前缀 |
|---|---|---|
| `shop_catalog` | 8010 | `/v1/shop/products` · `categories` · `reviews` · `images` |
| `shop_order` | 8011 | `/v1/shop/orders` · `coupons` · `quote` · `returns` · `addresses` |
| `shop_support` | 8020 | `/v1/support/tickets` · guest tickets |
| `shop_erp` | 8040 | `/v1/erp/*` |

总后端默认 `:8000`，经网关聚合上述前缀；完整模块表见 README「API 速查」。

### 8.3 API 模块速览（总后端 + 电商）

| 模块 | 前缀 | 归属 |
|---|---|---|
| 认证 / 多租户 | `/v1/auth` | 总后端 |
| 对话与运行 | `/v1/messages` `/v1/runs` `/v1/ws` | 总后端 |
| 审批 / Agent / 模型 | `/v1/approvals` `/v1/agents` `/v1/models` | 总后端 |
| 记忆 / Skills / 工作流 | `/v1/memories` `/v1/skills` `/v1/workflows` | 总后端 |
| 风控 / 用量 / 计费 | `/v1/risk` `/v1/usage` `/v1/billing` | 总后端 |
| 沙箱 / 产物 / MCP | `/v1/sandboxes` `/v1/artifacts` `/v1/mcp-servers` | 总后端 |
| 平台管理面 | `/v1/platform` | 总后端 admin |
| 商城前台业务 | `/v1/shop` | catalog + order |
| 商家后台 | `/v1/erp` | shop_erp |
| 客服 | `/v1/support` | shop_support |

### 8.4 关键设计文档

| 主题 | 文档 |
|---|---|
| 卖货闭环 | `docs/superpowers/specs/2026-08-04-cross-border-shop-design.md` |
| 支付履约完善 | `docs/superpowers/specs/2026-08-04-shop-payment-closure-design.md` |
| 商城第二轮 | `docs/superpowers/specs/2026-08-04-shop-round2-design.md` |
| 商城第三轮 | `docs/superpowers/specs/2026-08-04-shop-round3-design.md` |
| 商城第四轮 | `docs/superpowers/specs/2026-08-04-shop-round4-design.md` |
| 物流可靠性 | `docs/superpowers/specs/2026-08-04-shop-logistics-reliability-design.md` |
| ERP 可靠性 | `docs/superpowers/specs/2026-08-08-erp-reliability-design.md` |
| 商城模块迁入 ERP | `docs/superpowers/specs/2026-08-09-shop-into-erp-design.md` |
| 实施计划 · Shop→ERP | `docs/superpowers/plans/2026-08-09-shop-into-erp.md` |
| Agent 记忆 | `docs/superpowers/specs/2026-06-16-agent-memory-architecture-design.md` |
| Skill 目录 | `docs/superpowers/specs/2026-06-15-skill-catalog-design.md` |
| Console UI | `docs/superpowers/specs/2026-06-14-console-ui-refresh-design.md` |
| SEO | `docs/seo.md` |
| 性能 | `docs/performance.md` |
| 店面 API 缺口 | `docs/backend-api-gaps.md` |
| 架构演进白皮书 | `docs/microservices/2030_agent_native_architecture.md` |
| 总览 README | `README.md` |

### 8.5 时间线（更细）

| 时段 | 里程碑 |
|---|---|
| 2026-06-11～12 | 平台初版：Console、pause/resume、Alembic、风控管道、CI |
| 2026-06-14～16 | 租户隔离加固、Console UI 刷新、可靠性 / Skill / Agent 记忆、Roadmap 多项勾选 |
| 2026-08-03 | 双端拆分（Desktop + Admin）、React 客户端、OAuth |
| 2026-08-04 | 邮箱/手机验证码、官网与桌面发版；商城卖货闭环及支付/二～四轮/物流设计落地 |
| 2026-08-06 | 客服工单可用化；商品批量更新 |
| 2026-08-07 | SEO/GA4/多语；monorepo 微服务 + Nacos；SKU 库存台账、采购 PO、运营自动化；真·微服务化与 K8s 编排推进 |
| 2026-08-08 | ERP 后端可用化与前端应用；库存可靠性；Agent 运营控制台全套（采集→决策→补货→履约→采购巡检） |
| 2026-08-09 | 商城运营迁入 ERP、采购闭环、结算/CRM/workflow/1688、Admin/ERP React 部署与子域修复 |
| 2026-08-10 | React Storefront SPA（SEO、约 20 语 i18n、动效设计） |

---

## 一句话结论

一期交付了**多租户 Agent 自动化底座**与**跨境多商家电商三端**（平台治理 / 商家 ERP / 买家商城）：主路径可开店卖货、收款履约与售后客服，并以可审批、可计量、可观测的 Agent 能力支撑商家运营与供应链协同。
