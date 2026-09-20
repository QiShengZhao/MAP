-- 3A6-2 · Retention 落地：把 006_storage_policy.sql 建好但未挂表的
-- map_cold_90d 冷存储策略挂到「明细类事实表」（plan.md §7.2「明细事实热
-- 90 天」那一档，即全部 dynamic_partition.time_unit=DAY / start=-90 的
-- 事实表）。ADR-21 记录完整裁定；本文件只留可复核的 DDL 结论。
--
-- 挂法：只设 ``dynamic_partition.storage_policy`` 这个表级属性（不是
-- ``storage_policy`` 顶层属性）——实测验证过，dynamic_partition 建新分区
-- 时读的正是这个子属性；挂上之后，未来由动态分区调度器自动建出的分区会
-- 自带该 storage_policy，不需要每天手工追加。已经在挂载前建好的历史分区
-- 不会被这条 ALTER 追溯覆盖（Doris 的行为，非本文件疏漏）——那批分区在
-- 本机验证时已用 ``ALTER TABLE t MODIFY PARTITION p... SET
-- ("storage_policy"="map_cold_90d")`` 逐个补挂过一次（一次性操作，不是可
-- 重复执行的 DDL，未入库；未来新环境首次部署时表刚建好通常还没有历史分区
-- 需要补，可以不做这一步）。
--
-- 幂等性：ALTER TABLE ... SET (...) 对同一个值重复执行不报错（本机实测
-- 验证过两次重复设同一值），符合 apply_ddl.py 每次全量重跑的用法。
--
-- **限制（如实记录，读回校验发现）**：Doris（本仓 apache/doris:fe-4.0.8）
-- 不允许在启用 Merge-on-Write 的 Unique Key 表上挂 storage_policy——
-- ``ALTER TABLE ... MODIFY PARTITION ... SET ("storage_policy"=...)``
-- 会直接报错 "Can not set UNIQUE KEY table that enables Merge-On-write
-- with storage policy"，是一次干净的拒绝，不是本文件要处理的坑。
--
-- 但表级 ``ALTER TABLE ... SET ("dynamic_partition.storage_policy"=...)``
-- **不做同样的校验**，会在 Unique Key MoW 表上"设置成功"而不报错——这是本
-- 任务验证阶段踩出来的一个真实footgun，记入 ADR-21：一旦在这类表上误设，
-- 目前没有找到任何 ALTER TABLE SET 语法能把它清空（空字符串会被 FE 特判为
-- "跳过此 key"而不是"清空"，SHOW CREATE TABLE 读回验证过；用几个候选哨兵
-- 值（NONE/none/default_storage_policy）也都被拒绝或同样不生效），唯一
-- 已知的干净修复是 DROP 重建该表——本仓的 fact_domain_events 在验证过程
-- 中被误设中招，因误设修复涉及 DROP TABLE（破坏性操作，本次会话的权限闸
-- 门拒绝了自动执行），留档为未决项，见 ADR-21「未决问题」。
--
-- 因此本文件**只对确认兼容的表**挂载（Duplicate Key 全部 + 唯一一张
-- Aggregate Key 表 fact_cost；逐张在本机用 MODIFY PARTITION 探测过
-- 兼容性，不是从 Key 模型推断的）：
--   fact_trajectory_steps / fact_model_calls / fact_tool_calls /
--   fact_retrievals / fact_handoffs / fact_failures / fact_cost
--
-- 明确不挂（Unique Key + MoW，Doris 结构性不兼容，不是遗漏）：
--   fact_agent_runs（90 天明细档，但 Unique Key MoW）
--   fact_domain_events（同上。**已于 2026-08-17 验收时修复**：属性清除、
--     禁用动态分区后删分区两条路都被 Doris 挡下或被静默恢复，最终按上面
--     写的唯一干净路径 DROP + 重跑本目录 DDL 重建，SHOW CREATE TABLE 复核
--     无残留。9 行合成验证数据一并清掉，可由 analytics/ingest 重新产出。）
--   以及全部「聚合/维度 2 年」MONTH 档表（fact_outcomes/evaluations/
--   rewards/feedback/experiments/training_samples、六张 ods_*、
--   dwd_order_item_detail）——这批表在 plan.md §7.2 的 Key 模型分类里本来
--   就一律是 Unique Key（"有业务主键且可能回补/修正的事实"），即便未来想
--   给它们也接冷热分层，一样会撞同一个 MoW 限制，是结构性不兼容，不是本
--   任务的范围遗漏。

USE thor_analytics;

ALTER TABLE fact_trajectory_steps SET ("dynamic_partition.storage_policy" = "map_cold_90d");
ALTER TABLE fact_model_calls      SET ("dynamic_partition.storage_policy" = "map_cold_90d");
ALTER TABLE fact_tool_calls       SET ("dynamic_partition.storage_policy" = "map_cold_90d");
ALTER TABLE fact_retrievals       SET ("dynamic_partition.storage_policy" = "map_cold_90d");
ALTER TABLE fact_handoffs         SET ("dynamic_partition.storage_policy" = "map_cold_90d");
ALTER TABLE fact_failures         SET ("dynamic_partition.storage_policy" = "map_cold_90d");
ALTER TABLE fact_cost             SET ("dynamic_partition.storage_policy" = "map_cold_90d");
