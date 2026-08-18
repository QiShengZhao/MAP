# ADR-21 · 数据保留与删除级联

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §7.2/§9（ADR 清单第 21 条）·
`docs/phase3/adr/ADR-02-doris-table-model.md`（§8 Retention 落地映射 / §9
Hot-Cold 建而不挂，本 ADR 是它们的后续）·
`backend/app/infra/lake.py` 模块 docstring（生命周期策略实况）·
项目记忆 `map-phase2-batchB-state.md`（"去约束/加枚举后判据静默做错事"）

## 决策

三层存储各自的保留策略：

| 层 | 数字 | 机制 | 状态 |
|---|---|---|---|
| Doris 明细事实（日分区，15 张） | 热 90 天 | `dynamic_partition.start=-90` | ✅ 活集群验证生效 |
| Doris 聚合/业务结论/ODS/DWD（月分区，22 张） | 约 2 年 | `dynamic_partition.start=-24` | ✅ 活集群验证生效 |
| Doris 维度表（12 张，无时间轴） | 不过期 | 单分区，随表生命周期 | ✅（不是缺口，见下） |
| Lake（三桶：map-raw/map-datasets/map-models） | 不设当前对象过期 | 无 TTL 规则（仅历史版本清理卫生规则） | ✅ 维持 ADR-04/既定设计 |
| PG `run_events` | 90 天 | `governance/retention.py` 批量清理 job | ✅ 代码就绪，**flag 默认关，未在生产打开** |
| PG 其它 ~70+ 张带 `tenant_id` 表 | 未分类 | — | ❌ 本批次未覆盖，见「未决问题」 |

删除级联：`request_tenant_deletion(tenant_id, scope)` 产出计划（PG 层真查
行数 + Doris/Lake 层目标清单，标注每个目标的可执行状态）→
`execute_tenant_deletion(plan, dry_run=...)` 目前只真正执行 PG 层里明确标
为 `EXECUTABLE` 的三张表（`run_events`/`messages`/`memory_items`），Doris/
Lake 两层留接口不执行。层序 **PG → Doris → Lake**，理由见下。

---

## 1. Doris 三层保留数字：确认 ADR-02 §8 基线,补活集群验证

ADR-02 §8 已经把 `plan.md` §7.2「明细事实热 90 天；聚合/维度 2 年」翻成
了具体的 `dynamic_partition.start` 数字（-90 天粒度日分区 / -24 月粒度月
分区），当时标注"3A6-2（Retention 落地任务本体）如需调整以此为基线讨
论"。本任务复核结论：**基线不需要调整，照此确认**，新增的是**活集群
`SHOW CREATE TABLE` 读回验证**（不是只看 DDL 源文件字面值——DDL 写了不
代表集群里真的生效,这正是本 ADR「读回校验」原则要求的）。

实测（2026-08-17，`map-doris-fe-1` 活集群，37 表全部执行过
`apply_ddl.py`）：

- 9 张日分区表（`fact_agent_runs/trajectory_steps/model_calls/tool_calls/
  retrievals/handoffs/cost/failures/domain_events`）：
  `dynamic_partition.time_unit=DAY, start=-90, end=3` 全部读回一致。
- 13 张月分区表（6 张 `fact_outcomes/evaluations/rewards/feedback/
  experiments/training_samples` + 6 张 `ods_*` + `dwd_order_item_detail`）：
  `dynamic_partition.time_unit=MONTH, start=-24, end=1` 全部读回一致。
- 12 张维度表：确认**没有** `dynamic_partition` 属性（`dim_tenant`/
  `dim_user`/`dim_agent` 抽样核对,`SHOW CREATE TABLE` 里完全不出现这组
  属性）。

**一个需要显式说清楚的澄清**：plan.md §7.2 原文「聚合/维度 2 年」把「聚
合」与「维度」并列,容易读成"维度表也该有 2 年这个数字"。实际落地是
**维度表天生没有时间轴**——它们是 Unique Key(id) 的"当前态"表（一个
tenant/user/agent 只有一行,新事件到来是覆写而不是追加),不是按时间滚动
的日志,`dynamic_partition` 这套机制根本无法套用在没有 `dt` 分区列的表
上。「2 年」这个数字实际只落在「聚合/业务结论」那一档（月分区的 13 张
表）,不适用于维度表——这不是本任务的遗漏,是 ADR-02 §8 当时就已经这样
处理（"维度表：不分区"）,本 ADR 把这个澄清写清楚,避免后续读者按字面
去问"维度表的 2 年在哪"。

测试覆盖：`backend/tests/test_retention_deletion.py::TestDorisRetentionLive`
（`@pytest.mark.integration`），对 9 张日表 + 13 张月表逐一断言
`dynamic_partition.start`，活集群跑通（32 例全绿，见任务报告）。

---

## 2. 冷热分层：7/9 张明细表挂载成功,2 张 MoW 表结构性不兼容,1 张误设未清

### 2.1 挂载结果

`006_storage_policy.sql`（3A2 建成的 S3 Resource `doris_cold_minio` +
Storage Policy `map_cold_90d`，`cooldown_ttl=90d`）在本任务新增的
`007_storage_policy_mount.sql` 里挂到了 **7 张日分区明细表**：
`fact_trajectory_steps/model_calls/tool_calls/retrievals/handoffs/
failures/cost`——挂法是设表级 `dynamic_partition.storage_policy` 属性
（不是顶层 `storage_policy`；实测确认 `dynamic_partition` 建新分区时读的
正是这个子属性），活集群 `SHOW CREATE TABLE`/`SHOW PARTITIONS` 读回验证
生效（`RemoteStoragePolicy=map_cold_90d`）。

### 2.2 结构性限制（如实记录）：Unique Key + Merge-on-Write 表不支持 storage_policy

`fact_agent_runs`（90 天档里唯一一张 Unique Key 表）尝试挂载时,
`ALTER TABLE ... MODIFY PARTITION ... SET ("storage_policy"=...)` 被
Doris（`apache/doris:fe-4.0.8`）直接拒绝：

```
errCode = 2, detailMessage = Can not set UNIQUE KEY table that enables
Merge-On-write with storage policy(map_cold_90d)
```

这是一次**干净的拒绝**（不执行、报错、不留副作用），本任务据此把
`fact_agent_runs` 排除在挂载范围外——不是遗漏，是 Doris 版本的结构性
限制。顺带发现：月分区那 13 张"聚合/业务结论"表全部也是 Unique Key
（plan.md §7.2 的 Key 模型分类本就要求"有业务主键、可能回补的事实用
Unique"），意味着即便未来想给它们也接冷热分层，会撞同一个限制——这不
是本任务的范围遗漏，是这批表的 Key 模型选择与 Doris 冷热分层机制之间
结构性不兼容，留给未来评估是否值得为了冷热分层改用不同 Key 模型（代价
是要放弃 MoW 的部分回补语义）。

### 2.3 一个真实的 footgun（读回校验发现，与 MinIO 那条同一类型教训）

与 2.2 的"干净拒绝"不同，**表级** `ALTER TABLE ... SET
("dynamic_partition.storage_policy"=...)` **不做同样的校验**——会在
Merge-on-Write 表上"设置成功"、不报错。本任务验证阶段先对
`fact_domain_events`（也是 Unique Key MoW 表）执行了这条表级 SET（当时
还没摸清 2.2 的限制），之后想撤销时发现：

- `ALTER TABLE ... SET ("dynamic_partition.storage_policy" = "")`
  **语法层面成功、语义上是 no-op**——FE 日志明确写着
  `dynamic_partition.storage_policy is null, remove this key`（把空值
  从"本次要应用的属性差集"里剔除，不是"清空已持久化的值"）,`SHOW CREATE
  TABLE` 读回验证确认值真的没变。
- 尝试的候选哨兵值（`NONE`/`none`/`default_storage_policy`）全部被显式
  拒绝（`... doesn't exist` / `cooldown type need to be cooldownTtl`）。
- 禁用再重新启用 `dynamic_partition.enable` 也不会重置这个残留值（属性
  是增量合并,不是整体替换）。

这与项目此前记录的 MinIO 生命周期规则"写不报错、读回发现没生效"是**同
一种坑的两个方向**（那边是"设置了但没生效",这边是"清空了但没生效"）——
再次印证 ADR-21 要求的纪律：**任何生命周期/存储策略类的 ALTER，必须
`SHOW CREATE TABLE`/`SHOW PARTITIONS` 读回校验，不能只看命令是否报错**。

**未决**：`fact_domain_events` 目前处于 `dynamic_partition.storage_policy
="map_cold_90d"` 的残留误设状态（不是本任务设计的行为）。已知能干净修
复的办法是 `DROP TABLE` 后按 DDL 重建（该表当时只有 4 行验证用测试数
据）——但 `DROP TABLE` 是破坏性操作，本次会话的自动化权限闸门拒绝了未
经用户确认的执行，因此**留档为未决项**，不是本任务未尽力处理。风险评
估：该属性残留的已知后果是"动态分区调度器未来给这张表创建新分区时可能
撞上同一条 MoW 限制"（未在活集群上等到真实触发去验证，`p20260817..
p20260820` 四个既有分区当前覆盖到系统日期 +3 天，短期内不会触发新建）；
在此之前修复（人工确认后 `DROP TABLE fact_domain_events` 再
`apply_ddl.py` 重建）是推荐动作，需要人工执行。

### 2.4 未验证但设计上合理的其它 Doris 表

`dim_user`（无 `tenant_id`，用户可能跨租户共享成员身份）、
`dim_model`/`dim_model_version`/`dim_tool`/`dim_application`（全局目录，
本就不含 `tenant_id`）——均不在冷热分层与删除级联的讨论范围内，不是
遗漏（详见 `deletion.py` 模块 docstring）。

---

## 3. Lake「不可变长存」的理由 + 与「删除请求」的边界

`app/infra/lake.py` 既有设计（3A3-1，本任务未改动机制本身）：三个桶都
不设当前对象的时间过期规则，唯一配置的生命周期规则是清理版本化对象的
历史版本（`NoncurrentVersionExpiration`，三桶都没开版本化，此刻对任何
当前对象都不生效，是面向未来的卫生规则）。

**理由**（本任务确认维持,不新增改动）：

1. Raw Lake 是训练/评测/回放数据的源头真相——任何自动 TTL 都意味着"某
   一天，某条轨迹/事件突然不可重放了"，而这条数据当时是否还有价值（比
   如被选进某个 Dataset 版本、被某个 Eval case 引用）在写入时刻无法预
   知。Doris/PG 的明细可以设 TTL，是因为它们各自都有更上游的可重新推
   导来源（Doris 明细可以从 Lake 重新灌，PG `run_events` 的业务结论已
   固化在别处）；Lake 本身没有更上游的来源，一旦按 TTL 删了就是真的没
   了。
2. `plan.md` §9 ADR 清单第 21 条原文已经把方向定了（"Lake 不可变长
   存"），本 ADR 不是重新拍板，是把这个决定落成可执行的策略配置并解释
   清楚。

**"不可变长存"是保留/TTL 轴上的决定,不是删除请求轴上的豁免**——这是
本任务需要显式澄清的一点，否则会被误读成"Lake 数据永远不能删,包括合
规删除请求"：

- **保留（Retention）轴**：自动的、按时间的、无差别的过期机制——Lake
  在这条轴上选择"不设"（数据不会因为老了就自动消失）。
- **删除（Deletion）轴**：显式的、按请求的、有明确发起人和依据的操
  作——一次合法的租户删除请求**必须能够**走到 Lake 层,否则整套删除级
  联设计对需要"被遗忘权"合规能力的场景就是不成立的。`LAKE_TARGETS`
  （`deletion.py`）把 Lake 层标为 `INTERFACE_ONLY`（本批次不执行,接口
  已设计）而不是"排除在外"，正是这个原因——它属于删除轴，不属于保留
  轴，两条轴不能混为一谈。

---

## 4. 删除级联：层序、不可逆性、红线表清单

### 4.1 层序：PG → Doris → Lake（`app/intelligence/governance/deletion.py` 模块 docstring 有完整论证，摘要如下）

1. **PG 先**——PG 是租户仍可能被实时访问的活跃落点，先清 PG 立刻切断这
   种可能性。
2. **Doris 次之**——Doris 由 PG 单向派生（`pg_sync.py` 只读源反向灌
   入），PG 先净空能保证不会出现"Doris 删完、下一轮同步又把数据灌回
   来"的回退。
3. **Lake 最后**——对象删除是代价最高、最不可逆的一步（S3/MinIO 无回
   收站，`lake.py` 没开 Object Lock，连误删的纠正性恢复都做不到），放
   在最后保证只有前两层都已确认无误才会触碰。

### 4.2 不可逆性

`3A6-2` 交付时，本批次唯一的真删路径是 PG 层、`dry_run=False` 时。**三
期 3A 收尾清单第⑤项（2026-08-17）起，Lake 层的 `events/`/`trajectories/`
两条前缀也接入了真删**（见 §6.6）——PG、Lake 两层在 `dry_run=False` 时
都是真删，**没有软删除标记、没有回收站、没有 undo**（Lake 层甚至没有
Object Lock，连误删的纠正性恢复都做不到）。`execute_tenant_deletion`
默认 `dry_run=True`，调用方必须显式传 `dry_run=False` 才会真删，这是本
模块唯一的安全网，不是可跳过的建议步骤——对 Lake 层而言，`dry_run=True`
同样是一次真实的 `list_prefix()` 调用，不是伪造的静态数字。Doris 层维
持 interface-only，`skipped_layers` 现在恒为 `("doris",)`（此前是
`("doris", "lake")`），避免调用方把"函数返回了"误读成"Doris 也处理完
了"。

### 4.3 红线表清单

与 `retention.py` 共用同一份关键字硬闸（`_DENYLIST_KEYWORDS`）：表名命
中 `order/payment/invoice/ledger/payout/refund/billing/audit/
transaction/charge/credit/coupon/tax/shipment/settlement/reward/
outcome/seller` 任一关键字，一律拒绝被标记为可自动执行（`retention.py`
里连注册都会被拒绝；`deletion.py` 里允许出现在计划里但状态锁定为
`EXCLUDED_RED_LINE`，代表性样本：`agent_decisions`/`decision_outcomes`/
`usage_records`/`billing_accounts`，以及全部订单/支付/账本/审计类
表）。这些表**是否要删、要匿名化、还是因为法定留存期必须延后删除**，是
产品/法务判定，不是工程能单方面自动执行的决定——本批次的立场是"让运营
者在计划里看得见这些表、知道工具选择不碰它们"，不是"假装它们不存
在"或"擅自处理"。

---

## 5. PG 明细表清理（`retention.py`）：首批范围与默认关闭

首批只纳管 `run_events`（Agent Runtime 原始事件流水，90 天，对齐 Doris
明细事实同一数字）。`RETENTION_SWEEPER_ENABLED` 默认 **False**——删除类
后台任务默认关是纪律：开错了没有 undo，"先跑起来再说"在这里不是可用
策略。批量删除按 `(cutoff, batch_size)` 分批、每批独立 commit，避免长
事务；`DEFAULT_MAX_BATCHES_PER_TICK` 防止单轮 tick 陷进长循环。窗口边
界是严格小于（`ts < cutoff`，恰好等于边界的行保留，测试覆盖）。

---

## 6. 未决问题（诚实记录，不是遗漏后找借口）

### 6.1 Doris 通用漂移修复的归属（3A6-3 验收实证，本 ADR 正式记录裁定）

**实证**：`analytics/ingest/pg_sync.py` 只做 upsert、从不传播删除——PG
里删掉的行永久留在 Doris。3A6-3 验收时发现一条测试订单在 PG 删除后仍留
在 `ods_orders`（金额对账 PG=1314999 / Doris=1318701），连带
`ods_order_items`/`ods_products`/`dim_tenant`/`dim_user`/
`dwd_order_item_detail` 共 6 条孤儿行（已用一次性脚本清扫，非常态机
制）。

**裁定**：两类漂移分属不同负责方——

- **稳态漂移**（任何原因导致的 PG 删除，不限于租户删除请求）：
  `pg_sync.py` 自身的责任，需要增加一趟周期性"Doris 有而 PG 无则删"的
  对账清扫（不在本任务文件边界内，留给能改 `analytics/ingest/
  pg_sync.py` 的批次）。
- **删除级联触发的漂移**：`deletion.py` 自己的 `Doris` 层步骤直接对该
  `tenant_id` 产出 `DELETE FROM <table> WHERE tenant_id = ...`，不依赖
  pg_sync 的最终一致性对账（合规删除需要立即、可核实的执行证据）。

两条机制并存，不互相替代，详见 `deletion.py` 模块 docstring。

### 6.2 `dwd_order_item_detail` 必须与源 ODS 表同批处理

已在 `DORIS_TENANT_SCOPED_TABLES` 里与 `ods_orders`/`ods_order_items`
放在同一份清单（测试断言覆盖），不依赖"源表清完、下游会自动跟着清"的
假设——该假设对这张一次性 `INSERT ... SELECT` 物化的表不成立。

### 6.3 `fact_domain_events` 的误设残留（见 §2.3）

需要人工确认后 `DROP TABLE` + `apply_ddl.py` 重建。

### 6.4 PG 层的完整租户数据清单未覆盖

`app.infra.db_bindings.TABLE_DB` 里带 `tenant_id` 的表约 70+ 张，本任务
只对三张明确安全的表做了 `EXECUTABLE` 分类，另外列了几张红线表作为代
表性样本——**不是穷举**。`DeletionPlan.known_incomplete` 字段显式恒为
`True`，防止调用方把"计划产出了"误读成"这是租户的完整数据清单"。完整
普查需要跨多个业务域负责人签字，是独立任务。

### 6.5 Doris DELETE 语句未在活集群验证执行效果

`build_doris_deletion_statements()` 产出的 `DELETE FROM <table> WHERE
tenant_id = ...` 语句本批次只设计、未执行（任务边界：本批次执行器只做
PG 层真删）。Doris 对 Unique/Duplicate Key 表的行级 DELETE predicate 机
制与本 ADR §2 讨论的 storage_policy/MoW 限制是完全不同的机制，理论上不
受影响，但"理论上"不等于"验证过"，留给下一个有权限做 Doris 执行验证
的批次。

### 6.6 Lake `events/` 前缀混装多租户，无法干净地按租户前缀删除——**已解决（三期 3A 收尾清单第⑤项，2026-08-17）**

**修复前的实际形态**（本次任务先复核、后修复，如实记录复核结论）：
`eventbus.event_archiver.event_archive_key()` 按 `(topic, env, 小时)` 三
元键攒批，落 `events/{topic}/{env}/{yyyy}/{mm}/{dd}/{HH}/{batch_id}.ndjson`
——路径里没有 `tenant_id` 段，同一个 (topic, env, 小时) 组合下命中的**全
部**租户的事件行混装进同一个 NDJSON 对象。`deletion.py` 的
`LAKE_TARGETS` 因此把这条前缀标成 `EXCLUDED_RED_LINE`（本节修复前的状
态），"按租户删除"这个合规要求在 events/ 这条前缀上做不到。复核确认：
`trajectories/` 前缀（`trajectory_archive.py`）本就以 `{env}/{tenant_id}/`
开头，不受这个问题影响；只有 `events/` 这一条前缀混装。Parquet 副本
（trajectory 归档的双写）与本问题无关——events/ 归档只有 NDJSON 一种格
式，不存在 Parquet 路径。

**修复方案——重新设计 key 布局，攒批键加入 `tenant_id`**：

```
修复前：events/{topic}/{env}/{yyyy}/{mm}/{dd}/{HH}/{batch_id}.ndjson
修复后：events/{env}/{tenant_id}/{topic}/{yyyy}/{mm}/{dd}/{HH}/{batch_id}.ndjson
```

`env`/`tenant_id` 提到路径最前两段，与 `trajectories/{env}/{tenant_id}/...`
同一段序——两条 Lake 前缀因此能共用同一套"按 (env, tenant_id) 枚举前
缀"的删除逻辑，删除级联不需要为两条前缀各写一套拼接规则。`topic` 退到
`tenant_id` 之后：按租户删除时不需要知道该租户产生过哪些 topic 的事
件，一个 `events/{env}/{tenant_id}/` 前缀已经覆盖该租户在这个 env 下的
全部 topic。攒批键相应从 `(topic, env, 小时)` 三元键变成 `(topic, env,
tenant_id, 小时)` 四元键（`event_archiver.py::_run_once`）——代价是同样
的事件总量会拆成更多、更小的对象（租户越分散，对象数越多），这是"按
前缀删除不需要读对象内容"这个合规能力的必要代价，是刻意取舍，不是性能
回归。两个 topic（`run-events`/`domain-events`）的事件信封本就恒带
`tenant_id`（前者是 `build_run_event` 的必填 kwarg，后者是
`DOMAIN_EVENT_V1` 的必填字段），缺失时退化到哨兵前缀 `_unassigned`
并记 warning，不静默把数据质量问题误记进某个真实租户的删除范围。

**存量迁移——选"重写 key"，不是"保留旧前缀、删除时降级为全扫描"**：
后者意味着要为 events/ 永久维护两条并行的删除代码路径（新布局前缀删
除、旧布局整对象读出按行过滤重写），且旧布局对象存在的每一天，"删除
某租户"这句承诺对那批数据都不成立——合规缺口被无限期延后，不是被解
决。选择一次性重写：`app/infra/lake.py::migrate_legacy_event_objects()`
列出 `events/` 前缀下段数匹配旧布局（8 段，第 2 段是已知 topic 名）的
对象，逐个读出 NDJSON、按每行事件自带的 `tenant_id` 分组、每组重新落
一个新布局对象，全部新对象写成功后才删旧对象（半途失败宁可旧对象重复
存在等下次重跑，不会出现"删了旧的、新的没写全"的数据丢失窗口，天然幂
等）。

**存量迁移的真机执行范围（如实记录一个前提变化）**：本任务执行期间由
协调者复核发现，本机此前存在两个 MinIO 实例——docker-compose 定义的
`map-minio-1`（`127.0.0.1:29000`，持久卷 `map_miniodata`，是真实部署里
存在的那一个）与上一轮 3A3 agent 手工 `docker run` 起的一次性容器
`map3a3-minio-verify`（`19000`，命令行被 git-bash 的 MSYS 路径改写坑
过，数据落在容器可写层、不在任何持久卷上）。此前 `test_lake.py` 默认
连的是后者，3A3 声称的"真机验证通过"验的是这个一次性容器，不是部署里
的 MinIO——`map-minio-1` 在本任务开始时**没有任何 Lake 桶、没有任何存
量对象**。因此"本机 MinIO 里已经有按旧布局写入的对象"这个前提在真实
部署实例上不成立；`19000` 那批数据是一次性验证产物，不是生产存量，本
任务未将其纳入迁移范围（协调者裁定不迁，理由：它不属于任何 compose
定义的服务，其存续与否不影响"部署里的 MinIO 数据能否按租户删除"这个
合规问题本身）。`migrate_legacy_event_objects()` 已在 `map-minio-1`
上用手工写入的旧布局对象（模拟修复前 `event_archiver` 的真实产出形
态）真机跑过 `dry_run=True`/`dry_run=False` 两条路径，读回验证：旧对
象消失、按租户拆出的新对象内容正确、互不混装（见
`test_lake.py::test_migrate_legacy_event_objects_rewrites_mixed_tenant_object`
与任务报告的真机输出记录）。真实部署此后如果积累了修复前的存量对象，
运维直接调用这个函数即可完成迁移，不需要额外开发。

**删除级联接入**：`LAKE_TARGETS` 里 `events/{env}/{tenant_id}/` 与
`trajectories/{env}/{tenant_id}/` 两条前缀均已从"只设计接口"改为
`TargetStatus.EXECUTABLE`，`execute_tenant_deletion()` 真正执行 Lake
层删除（`_execute_lake_layer()`，按 `app.eventbus.schemas.ENV_VALUES`
枚举 prod/sim 展开前缀，`dry_run=True` 走 `list_prefix()` 计数、
`dry_run=False` 走 `delete_prefix()` 真删）——层序仍是 §4.1 论证的
PG → Doris → Lake，Doris 维持 interface-only（见 §6.5）。跨租户误删验
证已在 `map-minio-1` 上真机跑过：删除租户 A 后，A 的 events/trajectories
对象前缀列举为空，租户 B 的同类对象一个不少（`test_retention_
deletion.py::TestDeletionLakeIntegration::test_cross_tenant_deletion_
removes_only_target_tenant`）。

### 6.7 `object_storage.py` 缺"按前缀列出对象"能力——**已解决（同上批次，未改动 object_storage.py 本身）**

`app/infra/object_storage.py` 仍然不在本批次允许改动的文件范围内，也
仍然没有新增 `list_objects`/`delete_objects` 这类方法——但删除级联需要
的"按前缀列出/删除对象"能力已经在 `app/infra/lake.py` 里补上
（`list_prefix()`/`delete_prefix()`），实现方式是借用
`object_storage._client()` 拿到底层 aioboto3 S3 客户端直接发
`list_objects_v2`/`delete_objects`——这不是本模块发明的新访问方式，
`test_lake.py` 此前的真机验证用例（`test_ensure_buckets_idempotent` 等）
已经在这么做，只是把测试里的手法提升成了正式模块级 API。这条缺口对
"删除级联能不能真正执行 Lake 层"这个问题已经不再是阻碍；`object_
storage.py` 本身要不要补一个更通用的公开方法（而不是让调用方伸手进
`_client()`），仍是留给未来批次的独立决定，不是紧迫问题。

### 6.8 审计落点是结构化日志，不是数据库表

本任务文件边界不允许改 `domain/` 或 alembic（新表/新枚举值都做不到），
`retention.py`/`deletion.py` 的审计因此落在
`logging.getLogger("governance.retention"/"governance.deletion")` 的结
构化日志行，不是可 SQL 查询的表。已知代价：不能直接查"历史上删过多少
次/删了哪些行"，只能查日志聚合系统。后续如果要落成真表（或扩展
`app.domain.lineage_models.EdgeType` 的冻结枚举——枚举值允许追加，但
本任务没有改 `domain/` 的文件权限），需要专门的、被授权碰 `domain/` +
alembic 的批次。
