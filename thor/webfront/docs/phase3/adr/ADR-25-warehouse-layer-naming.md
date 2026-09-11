# ADR-25 · 数仓分层命名约定

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §6.5（数据中台架构，v2.2 新增，三条硬规则第 2 条）/
§7.1（Doris 表模型全量设计，`dim_`/`fact_` 星型命名的原始出处）/ §16（ADR 清单
第 25 条，标题「数仓分层与指标口径」）· `docs/phase3/batch3A-plan.md` §9（组
3A7，3A7-2 任务描述）/ 出口验收 #8/#9 · `backend/analytics/ddl/`（000–004、008
实际 DDL）· `docs/phase3/adr/ADR-02-doris-table-model.md`（§7.1/§7.2 落地记录，
`dim_`/`fact_` 命名先例的第一手证据）

## 决策

**`map_analytics` 库内两套表命名空间并行共存，互不改名、互不吞并**：

1. **业务域数仓四层**（`ods_`/`dwd_`/`dws_`/`ads_`）——目标是 PG OLTP 业务域
   数据（订单/订单项/商品/库存/客户/漏斗/埋点），沿贴源镜像→明细宽表→聚合→
   应用视图的经典路径落地。本批次（3A7）只交付前两层的真实表；`dws_`/`ads_`
   前缀本批次没有任何一张表使用，留给 3I0。
2. **智能层星型模型**（`dim_`/`fact_`）——目标是 `plan.md` §7.1（输入文档
   §9）定稿的 12 维 + 14 事实设计所覆盖的对象（agent 执行、模型/工具调用、
   检索、交接、结算结果、评估、奖励、反馈、实验、成本、失败、训练样本），
   以及本批次真机实施后新增的 2 张同类事实表（`fact_domain_events`/
   `fact_risk_metrics`，详见「理由」）。这套命名先于 `ods_/dwd_/dws_/ads_`
   规则被引入（见「背景」时间线），规则落地时的处理方式是**维持不变**，
   不回改成四层前缀。
3. **新表定前缀的规则**：判断依据是**建模对象的归属**，不是**数据的加工
   程度**——
   - 建模对象属于智能层实体（上面枚举的类别，或其维度）→ 用 `dim_`/`fact_`，
     哪怕该表在数据形态上是"原始事件落地"（如 `fact_domain_events`/
     `fact_risk_metrics`，本质上更接近经典语义里的 ODS 角色，但仍归
     `fact_` 命名空间，不改名 `ods_`）。
   - 建模对象源头是 PG 业务域 OLTP 表、走批同步管道镜像/派生 → 按加工
     程度落进 `ods_`（贴源镜像，无跨表 JOIN）/`dwd_`（明细宽表，Doris 内
     `INSERT...SELECT` 跨表加工）/`dws_`（聚合，本批次未落地）/`ads_`
     （应用视图，本批次未落地）四层之一。
4. `map_analytics` 库名与库内全部表名**不额外加租户/环境前缀**——租户/环境
   隔离完全靠列（`tenant_id`/`env`）+ 服务层强制谓词实现，不靠命名（见
   「背景」第 4 点）。
5. 本 ADR 目前只对标题前半"数仓**分层**命名"部分定案，对应
   `batch3A-plan.md:325` 出口判据 #8 的字面范围（"ADR-25（分层命名部分）
   定稿"）；标题后半"指标口径"（Metric Registry 为唯一 Authority）部分
   不在本次范围，留待 3I0 续写（见「未决问题」）。

## 背景

**时间线（命名先后顺序是理解规则的关键）**：

- `plan.md` §7.1（`plan.md:283-319`）的 `dim_*`/`fact_*` 十二维 + 十四事实
  设计，是 v2（2026-08-16 前）已经定稿的星型模型，直接照抄输入文档 §9。
- `dim_/fact_` 表的真实 DDL（`backend/analytics/ddl/001_dim_tables.sql`/
  `002_fact_tables.sql`）在 3A2-2 建成，早于 `ods_/dwd_` 表（3A2-2 建成时
  `003_ods_tables.sql`/`004_dwd_tables.sql` 尚不存在，二者是 3A7-1/3A7-2
  才新建的文件）。
- `ods_/dwd_/dws_/ads_` 四层前缀规则是 v2.2（2026-08-17，`plan.md:10`）
  才随「数据中台」能力一起新增的：`plan.md:278` 原文——「**分层命名从 3A
  第一张 DDL 就执行**（`ods_/dwd_/dws_/ads_` 前缀 + 智能层事实表并入同一
  命名空间，ADR-25）——分层约定是不可追溯项的近亲：命名错了，后补 = 全部
  重建。」这句话本身已经把两件事绑在一起讲：新引入四层前缀，**同时**明确
  智能层事实表不受这条新规则影响、继续用原有命名空间。
- `batch3A-plan.md:282` 印证同一逻辑："分层命名从本批次第一张 DDL 就执行
  ——命名错了后补 = 全部重建（不可追溯项的近亲）；**3A2-2 的 DDL 按此约定
  回改**。"——回改的对象是"按此约定检查"，回改的结果是 `dim_/fact_`
  维持原状（`001_dim_tables.sql:1-18`/`002_fact_tables.sql:1-24` 两份文件
  头注释都写明"分层前缀：dim_/相应"，视为已合规，不是"回改成 ods_/dwd_"）。

**任务出处**：`batch3A-plan.md:267` 组 3A7 标题「业务域接入与数仓分层约定
（v1.2 新增，数据中台 3I 的前置）」；`batch3A-plan.md:278` 3A7-2 任务原文
「数仓分层命名约定定稿（`ods_/dwd_/dws_/ads_` 前缀，智能层事实表并入同一
命名空间；**ADR-25 与 3I0 共用**）+ DWD 首表 `dwd_order_item_detail`」；
`plan.md:498` ADR 清单第 25 条标题「数仓分层与指标口径（v2.2 新增）」，
批次标注「3A/3I」——本 ADR 由 3A（分层命名部分）与 3I0（指标口径部分）
分两次落笔，符合任务书本身的批次标注。

**全仓 DDL 实测普查**（`backend/analytics/ddl/*.sql`，2026-08-17 读取）：

| 前缀 | 表数 | 文件 | 表名 |
|---|---|---|---|
| `dim_` | 12 | `001_dim_tables.sql:22-184` | tenant/user/agent/agent_version/model/model_version/prompt_version/workflow_version/tool/skill/application/experiment |
| `fact_` | 16 | `002_fact_tables.sql` | agent_runs/trajectory_steps/model_calls/tool_calls/retrievals/handoffs/outcomes/evaluations/rewards/feedback/experiments/cost/failures/training_samples（以上 14，`plan.md` §7.1 原有）+ domain_events（`002_fact_tables.sql:505-545`，本任务新增第 15 张）+ risk_metrics（`002_fact_tables.sql:547-586`，3A4-1 新增第 16 张） |
| `ods_` | 7 | `003_ods_tables.sql:66-289` ×6 + `008_ods_analytics_events.sql` ×1 | orders/order_items/products/inventory/customers/shop_funnel_events + analytics_events |
| `dwd_` | 1 | `004_dwd_tables.sql:16-60` | order_item_detail（3A7-2 交付，DWD 首表） |
| `dws_` | 0 | 本批次未落地 | `batch3A-plan.md:283`「本组只做 ODS + 一张 DWD 验证表；DWS/ADS/指标注册表/取数服务全部在 3I，不在本批次夹带。」 |
| `ads_` | 0 | 本批次未落地 | 同上 |

基表合计 36 张（12+16+7+1）。`005_materialized_views.sql` 另有 3 个 `mv_`
前缀物化视图（`mv_tenant_daily_cost`/`mv_tenant_playbook_daily_hitrate`/
`mv_model_daily_calls_failure_rate`）——`mv_` 是 Doris 物化视图对象的既有
前缀，不参与本 ADR 的分层/星型两套基表命名空间，不改动。交叉校验：
`003_ods_tables.sql:60`（3A6-3 一节）原文提到"本仓 002/003/004 覆盖的 23
张已建表"，即 `fact_`(16) + `ods_`(6，不含 008) + `dwd_`(1) = 23，与本表
`fact_`/`ods_`（3A6-3 一节写作时点前 6 张）/`dwd_` 计数一致，`001` 的
`dim_` 未计入是因为 `dim_` 表全部单分区、不带动态分区（`001_dim_tables.sql`
全部表 `DISTRIBUTED BY HASH(id) BUCKETS 1/4`，无 `PARTITION BY`），3A6-3
一节讨论的是动态分区表的补挂，与 `dim_` 无关，不是遗漏。

**注**：`ods_analytics_events`（`backend/analytics/ddl/008_ods_analytics_events.sql`）
在本 ADR 写作时刻由另一个并行任务修改中（工作树 `git status` 显示为未
跟踪新文件）。本 ADR 的统计口径按当时读到的内容记录——该文件当前内容已
遵循 `ods_` 前缀 + 六域表相同的 `dt`/`env`/`tenant_id` 列约定
（`008_ods_analytics_events.sql:43-56`），与本 ADR 的规则一致，未发现
需要记录的偏差；若后续改动使其偏离本 ADR 的规则，由该任务自行处理，本
ADR 不代为修改。

**租户/环境是否需要额外前缀（实测结论）**：不需要。`map_analytics` 是唯一
一个库（`000_database.sql:4` `CREATE DATABASE IF NOT EXISTS map_analytics`），
`doris_client.py:23` 的 `DORIS_DATABASE` 默认值同样只有这一个，全仓没有
`map_analytics_<tenant>`/`map_analytics_<env>` 这类按租户或环境拆库/拆表
名的先例。隔离机制是列 + 服务层强制谓词：`fact_*`/`ods_*`/`dwd_*` 全部表
都带 `tenant_id`（`env` 也基本都有，例外见下）列，`app/analytics/
service.py:96-104` 的 `_tenant_env_predicate()` 是"全模块唯一允许产生
WHERE 子句片段的函数"（该函数 docstring 原话，`service.py:97`），
`tenant_id` 必填、`env` 可选，杜绝 C-5 旁路模式复发（`service.py:6`）。
`dim_` 表内部并不统一：`dim_agent`/`dim_agent_version`/`dim_prompt_version`/
`dim_workflow_version`/`dim_skill`/`dim_experiment` 六张带 `tenant_id`
（`001_dim_tables.sql` 内 `grep tenant_id` 命中 6 处），`dim_tenant`/
`dim_user`/`dim_model`/`dim_model_version`/`dim_tool`/`dim_application`
六张不带（前者本身就是租户，后五者是平台级/尚未做租户区分的注册表占位
表，见 `ADR-02` §"11. 六张维度表暂无 3A 阶段上游"）——这是"哪些实体天然
是全局的、哪些是租户私有的"这一既有事实的体现，不是本 ADR 需要裁定的
命名问题：命名前缀（`dim_`）本身对租户/环境保持中立，隔离能力由列是否
存在 + 查询侧是否强制谓词决定，不是本 ADR 的范围。

## 理由

**为什么不把 `dim_/fact_` 回改成 `ods_/dwd_/dws_/ads_` 四层语义**：

1. `plan.md` §7.1 的 Key 模型/分区/分桶设计（`ADR-02` 已完整记录"结论=
   落地情况"对照表）是照着输入文档 §9 的星型模型术语（"事实表""维度表"）
   定的，回改前缀会让 `ADR-02` 的全部交叉引用（如"偏离 1"讲的 `dt` 并入
   Unique Key 段，逐张点名 `fact_agent_runs/fact_outcomes/.../ods_*/
   dwd_order_item_detail`）失去锚点，且这套设计已经真机验证通过（`ADR-02`
   §4 部署实况的 16 表对账套件全绿），没有收益、只有返工成本。
2. 用"建模对象类型"而不是"数据加工程度"作分流判据，能得到一个**提前
   可判断**、不随实现变化的规则——"这张表现在有没有被聚合过"是会变的
   实现细节，"这张表建模的是不是智能层实体"在设计阶段就能确定。反例
   证据：`fact_domain_events`（`002_fact_tables.sql:505-517`）是"原始事件
   落地层"，`fact_risk_metrics`（`002_fact_tables.sql:547-561`）上游是
   Kafka 原始 JSON 消息直接 routine load，两者按"加工程度"判断都更像
   经典语义里的 ODS，但两者建模的对象（agent 平台领域事件、风控实时
   指标）都是智能层实体，所以都留在 `fact_` 空间。`002_fact_tables.sql:550`
   原文是本仓库对"智能层事实表并入同一命名空间"这句任务原话仅有的一次
   显式代码实践："智能层事实表，命名并入同一 fact_ 命名空间（§6.5 规则
   2），不新开前缀。"本 ADR 把这句注释提升为正式规则。
3. 业务域数据（订单/商品/库存/客户/漏斗/埋点）是 3A7 才从 0 开始接入的
   新数据面，没有已验证设计的历史包袱，套用经典 ODS/DWD/DWS/ADS 语义
   （贴源→加工→聚合→应用）是这类数据本来就该走的处理管线，`dwd_
   order_item_detail` 的上游正是 `ods_order_items JOIN ods_orders JOIN
   ods_products`（`004_dwd_tables.sql:6-9`）——一次 Doris 内部
   `INSERT...SELECT` 加工，是四层递进关系的真实体现，不是命名巧合。

## 备选方案与否决理由

- **方案 A：`dim_/fact_` 全部回改为 `ods_/dwd_/dws_/ads_` 对应前缀**（如
  `fact_domain_events` 改名 `ods_domain_events`，理论上的聚合类 `fact_cost`
  改名 `dws_cost`）。否决：直接违反 `batch3A-plan.md:282`「分层命名从本
  批次第一张 DDL 就执行——命名错了后补 = 全部重建」的纪律本身——
  `dim_/fact_` 命名正是"第一张 DDL"（`001`/`002`，早于 `003`/`004`）
  建立的既成事实，此刻回改会精确触发这条纪律想避免的"全部重建"代价：
  16 张事实表 + 12 张维度表的建表语句、`routine_load.py`/`pg_sync.py`
  的全部 job key、3 个 MV 的 `FROM`/`GROUP BY` 子句、`app/analytics/
  service.py` 的查询定义、以及依赖这些表名的测试全部要同步改名。
- **方案 B：智能层与业务域两套体系分库**（如 `map_analytics_core` 存
  `dim_/fact_`，`map_analytics_biz` 存 `ods_/dwd_/dws_/ads_`）。否决：
  `000_database.sql:4` 只建了一个库，`doris_client.py:23` 的默认库配置
  也只有一个；`dwd_order_item_detail` 已经需要跨"两套体系"联表
  （`004_dwd_tables.sql:6-9` 的三表 JOIN 全部落在 `ods_` 空间内部，但
  未来若智能层要关联业务域结果——如按 `tenant_id` 把 `fact_outcomes`
  和 `ads_` 应用视图对齐核对——分库会让这类查询要么走跨库、要么放弃
  联表），本机单节点部署（ADR-01）下没有这类拆分的必要性证据，纯增加
  运维面。
- **方案 C：`dws_`/`ads_` 前缀暂不预留，等 3I0 真正建表时再定名字**。
  不否决——本 ADR 采纳的正是这个立场：`batch3A-plan.md:283`「本组只做
  ODS + 一张 DWD 验证表；DWS/ADS/指标注册表/取数服务全部在 3I，不在本
  批次夹带」，本 ADR 只把"未来 `dws_`/`ads_` 表要用这两个前缀"写成规则，
  不代 3I0 预先设计任何一张 `dws_`/`ads_` 表结构（Key 模型/分区/分桶
  留给 3I0 实测裁定，同 `ods_`/`dwd_` 这两层由 `ADR-02` 记录真机偏离
  的路径一致）。

## 后果与限制

- 新增表命名判断成本：`fact_domain_events`/`fact_risk_metrics` 这类"看起来
  像 ODS 但按规则留在 `fact_`"的表，如果后续开发者不了解本 ADR 第 3 条
  规则，容易凭直觉误判为命名错误而要求改名——本 ADR 是防止这种误判的
  权威依据，新增此类表时应在建表 DDL 注释里引用本 ADR（`002_fact_tables.
  sql:550` 已经这样做，作为本仓库的书写惯例延续）。
- `dws_`/`ads_` 前缀目前是**零实践验证**的规则——`ods_`/`dwd_` 两层已经
  在 `ADR-02` 记录了 11 处真机验证发现的 Doris 具体约束（如 Merge-on-Write
  Unique Key 表分区列必须入 key、`window` 是保留字等），`dws_`/`ads_`
  大概率会撞到同类的新约束（比如聚合表选 Aggregate Key 还是复用已验证
  的 `fact_cost` 模式、或是否直接用已有的 `mv_` 物化视图机制而不新建
  `dws_` 基表），本 ADR 只定命名前缀，不预支这部分技术风险判断。
- `008_ods_analytics_events.sql` 由并行任务持有，本 ADR 的统计口径是
  写作时刻的快照；若该文件后续变动导致与本 ADR 规则不一致，需要另开
  记录复核，本 ADR 不追踪其后续状态。
- `dim_skill` 与 `dim_agent_version`/`dim_workflow_version` 三者本该统一
  带 `_version` 后缀但 `dim_skill` 没带——这是 `ADR-02`「实施偏离 10」
  已经记录的既有不对称（`plan.md` §7.1 原文用词不一致导致），本 ADR
  不做修正（不在本任务改动范围内），且这个不对称不影响本 ADR 的分类
  规则本身：`dim_skill` 归属"智能层维度"没有歧义，产生歧义的只是后缀，
  与前缀分类规则无关。

## 未决问题

1. **指标口径（Metric Registry）部分已定案并实现（3I0，2026-08-18）**——
   `metric_specs`/`metric_versions` 与人工审批升版规则见本 ADR「3I0 实施回填」；
   Doris 真机注册/取数联调仍是 3I2 的验收工作。
2. **`dws_`/`ads_` 层的 Doris 具体建表约束未经真机验证**——3I0 建第一批
   `dws_`/`ads_` 表时，是新建按天/月滚动的 `dws_` 聚合基表（ETL 定时写入，
   同 `ods_`/`dwd_` 的批同步模式）、还是复用已经验证过的 Doris 异步物化
   视图机制（`005_materialized_views.sql` 的 `mv_` 系列，`BUILD IMMEDIATE`
   + `REFRESH AUTO ON SCHEDULE`）来实现"聚合"这件事，两条路径对建表/
   刷新/权限的处理方式完全不同，本 ADR 不裁定，留给 3I0 出方案时决定，
   届时应更新本文件或引用本文件另立记录。
3. **`ads_` 应用视图与现有 Data API 分层的关系未定案**——`plan.md:269`
   的分层图里 `ads_` 后面直接接 Data API（`plan.md:269-273`），但 Data
   API 本身（ADR-26，`plan.md:499`）也是 3I 范围、尚未落地，`ads_` 视图
   要不要对外暴露原始 SQL 查询能力、还是只服务 Data API 内部聚合，本
   ADR 不涉及，留给 3I0/3I2（Data API）联合裁定。

## 3I0 实施回填（2026-08-18）

指标口径部分已由 3I0 落地：`metric_specs` 是当前态 Authority，
`metric_versions` 是 append-only 的口径快照；指标语义变更必须提供人工审批并
自动生成 `MetricVersion + 1`。首批核心指标定义集中在
`backend/app/analytics/metrics/registry.py`，每条定义声明维度粒度及其
`dws_`/DWD 依赖表。DomainPack SignalSpec 已通过
`metric_registry:<name>` source 标识对齐；DWS 真机刷新及两周双源对照仍是
3I1-3 的验收项，未在本回填中宣称已完成。
