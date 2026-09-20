# 三期批次 3I · 数据中台（任务级实施计划）

日期：2026-08-17（v2.2 新增批次）· 状态：**3I0–3I6 代码已实现并通过定向测试；外部验收未完成**
周期：**6 周** · 工作量约 **30 人日** · 需约 **1.0 人并行** · **3A 后开工，与 3B 并行（3I 不压关键路径）**
上游：`docs/phase3/plan.md` §19.1b/§6.5/§3.1b（能力 41–46）· ADR-25/26 · batch3A-plan §9（3A7 前置）

> 定位：把 3A 的数据地基从「智能层专用」扩展为**业务域 + 商家 + agent 三方共用**。
> 一条主线贯穿全批次：**指标口径唯一**——Metric Registry 是口径 Authority，agent 的 SignalSpec、
> 商家的报表、实验平台的 Metric/Guardrail 三方同源。做不到这一条，「agent 说涨了、报表说跌了」
> 会直接摧毁商家信任，数据中台就白建。
> 排序约束：**3I0 必须先于 3D 开工**（实验 Metric 引用 Registry）。

> 状态边界（2026-08-18）：本轮已交付 Registry、DWD/DWS/ADS、Data API、端点迁移、DQ、Catalog
> 与标准报表的代码和自动化验证。以下事项仍不能标绿：真实 Doris 双源对照连续两周、SignalSpec
> 切换后的 90 天 sim 回归、真实环境 Data API P95/集成验收，以及相应的两周对账报告归档。

---

## §0 现状（实测，2026-08-17 基线；开工前复核）

| 领域 | 现状 | 要补的缺口 |
|---|---|---|
| 指标口径 | 散在 12 个统计端点的 SQL 里（`services/shop_erp/api.py:4635-4742` 等），互相不一致、无定义、无版本；`ops_metrics` 二期明推迟至今（batch0-plan:386） | 3I0 |
| 数仓 | 3A7 交付 ODS 六域表 + 1 张 DWD 验证表 + 分层命名约定；DWS/ADS 零 | 3I1 |
| 取数 | 12 个统计路由已具备 Registry-backed Data API 默认路径、统一缓存/限流/观测；旧 PG 仅保留显式迁移回退 | 3I2/3I3（真实 Doris/性能验收待完成） |
| SignalSpec 供数 | Registry source 与 DWS/ADS 适配代码已具备；真实双源连续两周对照、切换和 90 天 sim 回归未完成 | 3I1-3 |
| DQ | 已有持久化规则、质量分、告警和常态调度代码；真实坏数据演练尚待部署验收 | 3I4 |
| 元数据 | Catalog 已聚合 Registry、表、血缘和质量分，提供只读查询接口；真实环境数据装载验收待完成 | 3I5 |
| 商家报表 | 三张标准报表及订阅已接 Data API/通知中心；真实 Doris 出数和商家对账演示待完成 | 3I6 |

## §1 准入判据（优先级严格递减）

| 类 | 判据 | 任务 |
|---|---|---|
| 口径唯一是信任问题 | agent 信号与商家报表不同源 = 信任事故预定 | 3I0/3I1-3 |
| 下游排期锁定 | 3D 实验 Metric 引用 Registry，3I0 不先行则 3D 口径又散一套 | 3I0 最先 |
| 旁路模式复发风险 | C-5（service 会话旁路 RLS）只要还有 PG 直查端点就可能复发 | 3I2/3I3 |
| OLTP 减负 | 统计聚合在交易库上跑全表扫，靠缓存掩盖 | 3I3 |

---

## §2 组 3I0 · Metric Registry（指标注册表）

| ID | 内容 | 预估 |
|---|---|---|
| 3I0-1 | ✅ Metric Registry 表与服务（MetricSpec/MetricVersion：名称/业务定义/口径 SQL 或 DWS 引用/维度/负责人/版本/状态）；首批注册核心指标：GMV、毛利、订单数、转化漏斗四步、退款率、库存周转、agent 命中率、成本（ADR-25） | 4d |

**TASK 3I0-1 §47 要点**：
Bounded Context: Metrics/Data Service（plan §5 v2.2 新增行）。
Why——`ops_metrics` 的正式兑现；SignalSpec/Data API/实验 Metric 三方口径 Authority。
Domain Rules：指标口径变更 = MetricVersion+1 且**须人审**（口径是准业务规则；改口径不改版本 = 静默做错事的新形态）；每指标必须声明维度粒度（tenant/env/day/SKU…）与依赖的 DWS 表。
Tests First：同指标同参数重复取数结果一致；改口径不改版本被拦截；未注册指标 Data API 拒绝出数。
Failure Cases：口径 SQL 引用不存在的表 → 注册期报错；指标循环依赖 → 构造期拒绝。
Feature Flag：无（注册表常开）。Rollback：指标可 pin 旧版本（§41 六操作对齐）。
Acceptance：核心指标全部注册且 3D 实验 Metric 可按名引用。

## §3 组 3I1 · 数仓分层建设

| ID | 内容 | 预估 |
|---|---|---|
| 3I1-1 | ✅ DWD 宽表补齐：漏斗明细（`dwd_funnel_event_detail`）、库存流水（`dwd_inventory_movement`）（订单明细 3A7-2 已建） | 2d |
| 3I1-2 | ✅ DWS 聚合层：`dws_sku_daily`（SKU×日：曝光/点击/加购/转化/GMV/毛利——二期 plan L0 感知层的正式落地）、`dws_tenant_daily`、`dws_channel_daily`；MV/routine 增量策略 | 2d |
| 3I1-3 | 🔶 **SignalSpec 供数切换到 DWS**：commerce/SEO 两域 Signals 已携带 Registry source 标识；真实 DWS 双源对照两周后再切（`EventSignalFeed` 内存窗保留实时兜底） | 3d |

约定：DWS 全部带 env 列（sim/prod 隔离贯穿）；聚合只从 DWD 算，禁止跳层直查 ODS（分层纪律，review checklist）。

## §4 组 3I2 · Data API（统一取数服务）

| ID | 内容 | 预估 |
|---|---|---|
| 3I2-1 | ✅ Data API 服务层（ADR-26）已实现：按 Metric Registry 出数（指标名+维度+窗口 → 数据），强制租户+env 谓词注入，缓存/限流统一，慢查询与命中率可观测；真实 Doris P95/集成性能验收仍待完成 | 4d |

**TASK 3I2-1 §47 要点**：Domain Rules——**唯一对外取数面**：X 应用/前端/工作台不得直连 Doris（架构测试断言无第二处 Doris 连接配置）；未注册指标拒绝出数（fail-loud）。Tenant Isolation：谓词在服务层强制注入，调用方无法覆盖——C-5 旁路模式的结构性根治。Performance：P95 ≤ 500ms（缓存命中 ≤ 50ms），**阈值需真实环境压测确认，当前仅有代码/单测证据**。Rollback：端点级开关可逐个回落旧实现（迁移期）。

## §5 组 3I3 · 分析端点全量迁移

| ID | 内容 | 预估 |
|---|---|---|
| 3I3-1 | ✅ 12 条统计端点已迁 Data API 默认路径：`stats/ask`、`analytics/overview`、`commerce/overview`、`crm/overview`、`settlement/report`、`agent/metrics`、`platform/overview`、`usage/summary`、标准日报/漏斗等；专用 ADS contract shaper 与逐端点新旧 JSON 对照测试已补。**真实 Doris 集成出数、PG 回退下线和生产性能验收仍待完成** | 4d |

约定：默认请求路径不得调用 PG legacy；迁移期保留的 PG 直查只能由 `ANALYTICS_PG_FALLBACK_ENABLED=true` 显式启用。最终删除 legacy 分支及 grep 归零属于真实迁移观察期后的收尾门槛；各端点私有 Redis 缓存键已废弃，统一走 Data API 缓存；`stats/ask`（自然语言问数）改为「LLM 生成 Registry 指标查询」而非「LLM 读 PG 聚合文本」。

## §6 组 3I4 · 数据质量常态化

| ID | 内容 | 预估 |
|---|---|---|
| 3I4-1 | ✅ DQ 规则引擎已实现：四类规则（及时性=同步延迟、完整性=行数对账、一致性=跨层金额对账、唯一性=主键重复）声明式配置；结果持久化、违规告警、表级质量分与常态调度均已覆盖；真实坏数据告警演练仍待部署 | 3d |

约定：DQ 结果落表可查趋势；核心表（ods 六域 + dws 三张 + fact_outcomes）首批全覆盖；质量分供 3I5 catalog 展示与 3E 训练数据发现参考。

## §7 组 3I5 · 数据资产目录

| ID | 内容 | 预估 |
|---|---|---|
| 3I5-1 | ✅ 统一 catalog 已实现：聚合表/指标/数据集三类资产元数据（来源：Doris DDL 注释、Metric Registry、Dataset Registry、lineage_edges、DQ 质量分），提供检索与血缘视图；真实环境资产装载验收仍待完成 | 3d |
| 3I5-2 | ✅ 工作台 `DataCatalogPage` 已实现（资产检索 / 指标口径查看 / 血缘图 / 质量分）；真实前后端集成验收仍待完成 | 1d |

约定：catalog 是**只读聚合视图**，不是新 Authority——各 Registry 仍是各自元数据的唯一事实源（Authority Redundancy 禁令）。

## §8 组 3I6 · 商家标准报表

| ID | 内容 | 预估 |
|---|---|---|
| 3I6-1 | ✅ 三张标准报表经 Data API 交付：经营日报（GMV/毛利/订单/退款）、转化漏斗（四步+分渠道）、库存周转（周转天数/呆滞预警）；X 应用（ERP 前端）消费代码已覆盖；真实 Doris 出数和商家对账演示仍待完成 | 3d |
| 3I6-2 | ✅ 报表订阅已实现（复用通知中心多通道：邮件/站内，二期 E1 设施）；真实通知链路验收仍待完成 | 1d |

约定：**不做自助拖拽式 BI**（plan v2.2 边界）；报表指标全部来自 Registry——商家看到的数字与 agent 决策依据可逐指标对账，这是「AI 代运营可信」的产品证据。

---

## 🪝 后续批次钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| 实验 Metric/Guardrail 按 Registry 指标名引用 | 3I0-1（3D0-1 消费） | 3D 又散一套口径，背离监控对不上 |
| DWS 表含 env + 实验 variant 维度占位 | 3I1-2 | 3D A/B 分析要重建聚合 |
| 质量分接口供 Dataset Factory 引用 | 3I4-1（3E0 消费） | 训练数据发现缺质量信号 |
| catalog 资产类型含 model/dataset 占位 | 3I5-1 | 3E Registry 建成后 catalog 改结构 |

## 排期与依赖

```
周1    3I0-1（最先——3D 的口径前置）
周2    3I1-1..2
周3    3I2-1
周4    3I3-1 · 3I1-3 对照期起（两周）
周5    3I4-1 · 3I5-1..2
周6    3I1-3 切换 · 3I6-1..2 · 验收
```

依赖：3A 出口全绿（ODS/分层命名/Data Quality 套件）；与 3B 并行无共享文件（3B 在 `engine/eval` + EvalRegistry，本批次在 `analytics/`）；3I0 完成即解锁 3D0-1 的 Metric 引用设计。

## 出口验收（全绿才算数据中台成立）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | **指标口径唯一** | 同一指标 Data API 与 SignalSpec 出数一致（测试断言，抽 GMV/转化率/退款率三指标） |
| 2 | 12 个统计端点全走 Data API | PG 直查代码 grep → 0；逐端点对照测试报告存档 |
| 3 | 前端/X 应用无 Doris 直连 | 架构测试断言（连接配置仅 Data API 服务持有） |
| 4 | SignalSpec 换源且 agent 行为无回归 | 两周对照报告零差异（或差异已修口径）；90 天 sim 回归（3B6-1）在新源下通过 |
| 5 | DQ 告警演练 + 核心表质量分在线 | 注入坏数据触发告警；catalog 可见质量分 |
| 6 | 商家日报可出且与 agent 信号可对账 | 同租户同日报表 GMV = SignalSpec GMV（演示用例） |
| 7 | ADR-25/26 定稿 | 状态=已定案 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 迁移期双源口径打架（plan §21 v2.2 风险的本批次落点） | 逐端点对照后切；差异先修口径再迁；SignalSpec 换源放最后且两周对照 |
| 🟠 口径修正改变 agent 行为（信号数值变了） | 换源前跑 90 天 sim 回归 + shadow 对照；变化超阈按 drift 流程处理而非静默接受 |
| 🟠 Data API 成为单点 | 端点级回落开关（迁移期保留）；缓存降级；3H 压测覆盖 |
| 🟡 报表需求膨胀成 BI 项目 | 边界写死三张标准报表；新增报表 = 新任务显式排期，不夹带 |

## 明确不做（顺延）

自助拖拽式 BI / 商家自定义看板（边界，plan v2.2）；实时（秒级）指标（DWS 日/小时粒度够用，实时诉求走 Flink 已有链路）；对外（商家侧）开放 Data API（仅内部与 X 应用消费，开放 API 属二期 D4 体系的扩展议题）；跨租户基准报表（聚合匿名化议题，涉 §33 治理，四期再议）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
