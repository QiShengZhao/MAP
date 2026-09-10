# ADR-03 · CDC 策略

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §16（ADR 清单第 03 条"ADR CDC"，批次 3A，预置建议
"outbox→Kafka + 批同步为主；`wal_level=logical` 预埋；Debezium 升级条件明
示"）· `docs/phase3/batch3A-plan.md` §3.3/§4.2/§4.3/L-E 段（"Debezium
CDC（升级条件写入 ADR-03）"）· `backend/analytics/ingest/pg_sync.py`（现状
实现）· `backend/app/intelligence/governance/deletion.py` 模块 docstring
「未决问题①」（3A6-3 验收实证与归属裁定）· `docs/phase3/adr/
ADR-21-data-retention.md` §6.1（同一实证的复述）

## 决策

三期数据面 PG→Doris 同步**不上 Debezium/PG 逻辑复制类真 CDC**，维持
`backend/analytics/ingest/pg_sync.py` 的分钟级批量 SELECT→INSERT（Doris
Unique Key 表 upsert 语义）。PG 已按 ADR-03 预埋 `wal_level=logical`
（`docker-compose.yml:140`），但当前不启用逻辑复制槽/发布订阅，只是为未
来切 CDC 省一次数据库重启代价。

## 背景

- `plan.md` §16 ADR 清单第 03 条给的预置建议方向即"批同步为主，CDC 预
  埋"，本 ADR 是该方向的定案与实况记录。
- `docker-compose.yml:138-140` 的 postgres service 已经带上
  `command: ["postgres", "-c", "wal_level=logical"]`，注释原文："ADR-03
  预埋：CDC（Debezium）按 ADR-03 触发条件后置，但 wal_level=logical 现在
  就开——等真需要时再改数据库参数要重启，不如现在顺手做（3A2-3 附
  带）"。
- `pg_sync.py` 现状（模块 docstring `pg_sync.py:1-18`）：13 个 PG→Doris
  批同步 job（`ALL_PG_JOBS` = 6 张 `dim_*` + `fact_outcomes` + 6 张
  `ods_*`，见 `pg_sync.py:257-258`）+ 2 个 Doris 内部 `INSERT...SELECT`
  job（`dwd_order_item_detail`/`fact_cost_rollup`，见
  `DORIS_INTERNAL_JOBS`，`pg_sync.py:273-318`）。每个 job 的 `pg_sql`
  （如 `pg_sync.py:69-70`、`157-168` 等全部 job 定义）都是**无增量游标的
  全表 SELECT**——不是"自上次同步以来变更过的行"，是每一轮都把整张源
  表重新拉一遍、整批 `INSERT` 进 Doris（`run_pg_job`，
  `pg_sync.py:321-334`）。`SYNC_INTERVAL_SEC` 默认 60 秒
  （`pg_sync.py:41`），`pg_sync_loop` 常驻循环每轮跑 `run_all()`
  （`pg_sync.py:384-395`）。
- Doris 目标表是 Unique Key 模型，对已存在 key 值的 `INSERT` 天然是
  upsert（`pg_sync.py:8-9` 模块 docstring），这是本机制不需要
  `ON DUPLICATE KEY` 语法、也不需要区分"新增"和"更新"的原因——但也正
  因为它是"周期性全量快照式 upsert"而不是真正的变更事件流，它继承了
  upsert 语义的固有盲区：**只能覆盖"值变了"，覆盖不了"行没了"**（见
  下「后果与限制」）。

## 理由

**为什么现在不上真 CDC：**

1. `outbox`（ERP 领域事件双写 Kafka，见 ADR-24）+ `pg_sync.py` 批同步已
   经覆盖了当前全部需要落 Doris 的 PG 上游（dim/fact/ods 三类），
   `batch3A-plan.md:349`："Debezium/Connect 部署｜ADR-03 触发条件｜
   outbox+批同步已覆盖；单机组件克制"。
2. Debezium/Kafka Connect 是独立的额外部署组件（Connect 集群、
   connector 插件、offset 存储），本机 compose 栈已经有 20+ 服务
   （ADR-01 记录的本机实况），ADR-01 定的验收口径是"事件进 Doris
   ≤5min"——`SYNC_INTERVAL_SEC=60s` 的批同步早已满足这个 SLA，真 CDC
   带来的秒级/毫秒级时延收益在当前分析场景下不构成引入新组件的必要理
   由。
3. `wal_level=logical` 已经预埋（`docker-compose.yml:140`），真正要切
   CDC 时不需要再为改这一个参数重启数据库，只剩接入 Debezium/Connect
   组件本身的成本——预埋这一步已经做完，不是本 ADR 还欠的账。

**什么条件下必须上真 CDC（本 ADR 定案的触发条件，`plan.md` 原文要求
"Debezium 升级条件明示"）：**

- **删除/软删除的实时传播成为硬需求**——见下方「后果与限制」的已知缺
  陷，当前删除漂移的兜底是最终一致性对账（尚未实现）或删除级联的按需
  直删，都不是"PG 删除后 N 秒内 Doris 必然同步删除"的实时保证。如果分
  析/合规场景要求这种实时保证（比如"删除请求生效后必须立刻在 Doris
  层不可见，不能等对账周期"），批同步+对账的模式在架构上做不到，必须
  上真 CDC。
- **批同步的全表扫描开销超过源表可承受范围**——当前 `pg_sql` 均为无游
  标全表 `SELECT`（`pg_sync.py` 全部 job 定义），源表行数增长后每 60
  秒一次的全表扫描会线性变重；真 CDC 只读变更（WAL），不随源表总量增
  长而增长单次同步成本。
- **分析时延要求收紧到批同步撑不住的量级**——如果未来场景要求"事件发
  生后数秒内可查"（比当前 ADR-01 的 5 分钟口径紧一个数量级以上），60s
  批量拉取的机制本身就是瓶颈，不是调小 `SYNC_INTERVAL_SEC` 能解决的
  （全表扫描的开销不允许无限调小间隔）。

以上任一条件命中，即触发重开本 ADR、评估引入 Debezium（PG 逻辑复制插
件，如 `pgoutput` 或 `wal2json`）+ Kafka Connect 的方案。

## 备选方案与否决理由

- **现在就上 Debezium/PG 逻辑复制**：否决。当前上游数据量与时延要求
  （≤5min）用批同步即可满足，引入 Debezium/Connect 是本机单节点验证
  阶段不必要的额外运维面（部署、监控、connector 版本升级、offset 存储
  的可靠性都是新增故障域），`batch3A-plan.md:349` 的"单机组件克制"是
  本批次的一贯纪律，不只针对 CDC。
- **批同步改成增量游标（按 `updated_at`/序列号过滤）而非全表 SELECT**：
  本次未做，是本 ADR 交付时的已知设计局限（不是遗漏后找借口）——现有
  `ALL_PG_JOBS` 全部 job 定义均为无 `WHERE` 增量条件的全表查询，若要改
  成增量，需要逐张表确认"是否有可靠的单调递增游标列""硬删除的行怎么
  办"（增量游标天然读不到被物理删除的行，这与下面的已知缺陷是同一类
  问题），属于需要重新设计 `pg_sync.py` 同步语义的改动，超出本 ADR 补
  写任务的文件边界（`analytics/ingest/pg_sync.py` 不是本任务允许改动
  的文件）。
- **用 `pg_sync.py` 的对账清扫替代真 CDC 解决删除问题**：不是否决，是
  当前选定路径的一部分（见下方「后果与限制」归属裁定）——但需要明确
  这不是 CDC 的等价替代，对账清扫仍是最终一致性（周期性批量差集），
  不是变更事件的实时传播，二者在"删除的可见延迟"这个维度上不是同一
  量级的保证。

## 后果与限制

**已知缺陷（3A6-3 验收实证，如实记录）**：`pg_sync.py` 只做 `INSERT`
（upsert），从不传播 PG 侧的删除——PG 里删掉的行会永久留在 Doris，不
会自动消失。3A6-3 验收对账时发现：一条测试订单
（`total_cents=3702`）在 PG 删除后，Doris 的 `ods_orders` 仍留着它，
金额对账 `PG=1314999` / `Doris=1318701`（差值 3702，即该笔已删除订单
本身的金额，**不是"3702 行"的行数差**——任务书原文"实测差过 3702
行"这一措辞与代码实况不一致，以 `deletion.py:43-46` 与
`batch3A-plan.md:132` 的原始记录为准，详见任务回报）；连带
`ods_order_items`/`ods_products`/`dim_tenant`/`dim_user` 与派生表
`dwd_order_item_detail` 各有孤儿行，共 6 条（含一条派生 DWD，
`deletion.py:41-46`，`batch3A-plan.md:132`）。已用一次性脚本清扫，非常
态机制，不是常驻兜底。

**归属裁定**（`deletion.py` 模块 docstring「未决问题①」，
`deletion.py:38-65`，本 ADR 确认维持）：

- **稳态漂移**（任何原因导致的 PG 删除，不限于租户删除请求）：归
  `pg_sync.py` 自身未来要补的一趟周期性"Doris 有而 PG 无则删"对账清
  扫——**尚未实现**，不在本 ADR 补写任务的文件边界内（
  `analytics/ingest/pg_sync.py` 不允许本任务改动），是明确记录、留给
  下一个有权限动这个文件的批次的缺口。
- **删除级联触发的漂移**：归 `deletion.py` 直接对该 `tenant_id` 产出
  `DELETE FROM <table> WHERE tenant_id = ...` 语句
  （`build_doris_deletion_statements()`，`deletion.py:249-254`），不依
  赖 pg_sync 的最终一致性对账。这条 DELETE 语句本身**本批次只设计、未
  在活 Doris 上验证执行效果**（`deletion.py:218-219`）。

两条机制并存、不互相替代——在稳态对账清扫真正实现之前，任何不经过
`deletion.py` 显式级联的 PG 删除（比如运维手工清一条脏数据），造成的
Doris 侧孤儿行没有自动兜底机制，只能靠人工发现后一次性清扫（如
3A6-3 那次）。

**其它限制**：

- 全表批同步的开销随源表行数线性增长（见「触发条件」一节），当前上游
  表规模下可接受，未设监控阈值。
- `pg_sync_loop` 单轮同步内单个 job 失败不中断其余 job（`run_all` 的
  try/except，`pg_sync.py:355-376`），失败 job 的结果记为 `-1`——这意
  味着某张表同步失败时不会阻塞其它表，但也意味着失败是静默的（只进日
  志，见 `pg_sync.py:363`），需要外部监控读日志或读 `run_all()` 返回值
  才能发现。

## 未决问题

- **`pg_sync.py` 的稳态对账清扫尚未实现**——归属已裁定（见上），但代
  码本身留给下一个有权限改 `analytics/ingest/pg_sync.py` 的批次。
- **Doris 层 DELETE 语句未在活集群验证执行效果**——`build_doris_
  deletion_statements()` 产出的语句本批次只设计未执行
  （`deletion.py:218-219`），Doris 对 Unique/Duplicate Key 表的行级
  DELETE predicate 机制未经验证。
- **批同步改增量游标是否值得做，本 ADR 不拍板**——当前全表扫描在什么
  行数量级会成为实际瓶颈，需要真实运行数据支撑评估，本次没有这类生产
  负载数据。
