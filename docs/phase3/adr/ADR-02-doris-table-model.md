# ADR-02 · Doris 表模型与部署实况

日期：2026-08-18（草稿）· 状态：**草稿（随 3A2/3A7 交付，待 Fable 验收后转定案）**
上游：`docs/phase3/plan.md` §7.1/§7.2 · `docs/phase3/adr/ADR-01-doris-architecture.md` · `docs/phase3/batch3A-plan.md` §4/§9

## 决策

采纳 `plan.md` §7.2 十一维设计结论（Duplicate Key / Unique Key / Aggregate
Key / Partition / Distribution / Materialized View / Retention / Hot-Cold /
Compaction / Tenant Query / Time Window Query）作为表模型总纲，**照表实
施**；本 ADR 记录实施过程中真机验证发现的偏离项——全部是"计划没预见到
的 Doris 具体约束/坑"，不是对总纲的推翻。

## §7.2 十一维：结论 = 落地情况

| 维度 | plan.md 结论 | 落地情况 |
|---|---|---|
| Duplicate Key | 事件/step 类高频追加事实一律 Duplicate | 照办：`fact_trajectory_steps/model_calls/tool_calls/retrievals/handoffs/failures/feedback` |
| Unique Key | 有业务主键、可能回补的事实用 Unique（MoW） | 照办，但见下「偏离 1」（分区列必须入 key） |
| Aggregate Key | 仅 `fact_cost` 一类 | 照办；见下「偏离 6」（幂等重建） |
| Partition | 全部按时间 Range + 动态分区 | 照办，日/月两档，全部 `dynamic_partition.enable=true` |
| Distribution | 统一 `hash(tenant_id)` | 照办，全部表统一 |
| Materialized View | 首批三个 | 照办，见下「§4 验证证据」 |
| Retention | 明细热 90 天，聚合/维度 2 年 | 落地为具体数字，见下「偏离 8」 |
| Hot/Cold | 指向 MinIO | 资源+策略已建，未挂表，见下「偏离 9」 |
| Compaction | 3H 调优 | 未动，本批次不涉及 |
| Tenant Query | 服务层强制拼谓词 | `app/analytics/service.py` 落地，见 3A2-5 |
| Time Window Query | 分区裁剪 + (tenant_id,dt) 前缀索引 | 分区裁剪照办；显式前缀索引未加（Doris 默认按 key 列前缀，tenant_id 已是分桶+首个 key 列，天然覆盖） |

## 实施偏离（真机验证发现，按重要性排序）

### 1. Merge-on-Write Unique Key 表：分区列必须是 key 列

实测 `CREATE TABLE fact_agent_runs`（`UNIQUE KEY(run_id, tenant_id)` +
`PARTITION BY RANGE(dt)`）直接报错：

```
errCode = 2, detailMessage = Merge-on-Write table's partition column must be KEY column
```

plan.md §7.2 未提及这条 Doris 硬约束。修复：`dt` 并入全部受影响表的
`UNIQUE KEY(...)` 声明（`fact_agent_runs/fact_outcomes/fact_evaluations/
fact_rewards/fact_experiments/fact_training_samples` + 六张 `ods_*` +
`dwd_order_item_detail`），且列定义顺序相应调整（Doris 要求 key 列必须是
建表列表最前面、与 KEY 声明顺序一致的一段）。

代价：这些表的"唯一性"实际上是 `(业务主键, dt)` 组合，不是纯业务主键
——如果同一业务主键的 `dt` 计算值在两次写入间变化（正常场景不会：`dt`
一律由稳定字段确定性派生），会产生两行而不是覆盖。已确认全部摄取路径
的 `dt` 派生逻辑是确定性的（同一 `event_id`/主键永远算出同一个 `dt`），
风险可接受。

### 2. `window` 是 Doris/MySQL 保留字

`fact_outcomes`/`fact_experiments` 的 `window` 列（对齐 PG
`decision_outcomes.window`/契约字段）建表报语法错误（撞窗口函数语法）。
改名 `settle_window`——PG 侧列名不变，仅 Doris 侧改名，批同步 SQL 里
`d."window" AS settle_window` 做一次显式映射。

### 3. `fact_outcomes` 增强列（`playbook_id`/`playbook_version`）

`decision.settled` 事件契约（H2 冻结，3A0-5）只有九个字段，不含
playbook 信息。`mv_tenant_playbook_daily_hitrate`（3A2-4 交付项）需要按
剧本切片命中率，所以批同步 SQL 在 `decision_outcomes LEFT JOIN
agent_decisions` 时补了这两列进 Doris 表。**这是分析侧的增强列，不是对
H2 契约的修改**——PG 表结构、事件契约都未改动。

### 4. `fact_domain_events`：14 表之外新增第 15 张事实表

`batch3A-plan.md` §4.2 明确要求 3A2-3 做「routine load（run-events/
domain-events→事实表）」，但 `plan.md` §7.1 的十四张事实表清单里没有一张
字面对应"domain-events 原始事件落地"。新增 `fact_domain_events`
（Duplicate→改 Unique(tenant_id,dt,event_id)，原始事件落地层，供未来
回放/审计/DWD 派生用），与 3A7 的 `ods_*`（业务事实，来自 PG 批同步）并
存不冲突。

### 5. Doris routine load 不支持 Avro——domain-events 改走桥接

原计划 domain-events 直接消费（format=avro +
confluent.schema.registry.url）。实测建 job 报
`confluent.schema.registry.url is invalid property`——查证后确认：这个
Doris 版本的 routine load **只原生支持 CSV/JSON**，Avro/Protobuf 需要
额外部署「Doris Kafka Connector」（独立 Kafka Connect 组件），本次未
部署（超出单机验证的合理范围，且会引入新的运维面）。

改法：新增 `backend/analytics/ingest/domain_events_bridge.py`——复用
`app.eventbus.avro_serde.avro_decode`（只读引用，未改动 `eventbus/`）
真实解码 `domain-events`（Avro）消息，JSON 序列化后转发到新 topic
`domain-events-json`；Doris 侧对这个 JSON topic 建 routine load，机制与
run-events 系（消费 `run-events-json`）完全一致。

**已知未完成**：桥接脚本提供了 `run_bridge_once()`（验证用，有限时间窗）
和 `bridge_loop()`（常驻版），但**常驻版当前未注册进
`app.scheduling.job_modules`**——本次只追加了一行 import
（`analytics.ingest.pg_sync`，遵守任务边界的字面约束），domain-events
的持续摄取要变成生产链路，还需要再追加一行注册 `bridge_loop`，这是
验收后的已知后续任务。真实验证证据（一次性桥接跑通）见下「§4 验证
证据」。

### 6. routine load `WHERE` 子句只能引用目标表真实列

实测 `WHERE event_type IN (...)`（`event_type` 是 `COLUMNS(...)` 里的原始
抽取别名，不是目标表列）报错：

```
Unknown column 'event_type' in 'table list' in FILTER clause
```

`fact_tool_calls` 侥幸能这样写，纯粹因为它的目标表本来就有一列真名叫
`event_type`。其余四张表（`fact_agent_runs/model_calls/retrievals/
handoffs`）新增 `source_event_type VARCHAR(24)` 列专门承接原始
`event_type`，供 `WHERE` 引用（`extra_columns` 里加
`source_event_type = event_type` 映射）。

### 7. `INSERT INTO ... SELECT` 不带列名列表按物理位置对齐

`dwd_order_item_detail` 的 DWD 派生 job 因「偏离 1」把 `dt` 挪到了建表列
表第 3 位，但 `INSERT INTO dwd_order_item_detail SELECT ...`（无显式列名
列表）仍按"业务直觉顺序"把 `dt` 放在 SELECT 输出的最后——实测报
`null value for not null column, type=DateV2`（`env` 的值被当成 `dt` 插入，
类型转换失败退化成 NULL）。修复：`INSERT INTO table (显式列名...)
SELECT ...`，全部依赖列名对齐，不依赖位置。

### 8. Retention 落地映射（具体数字，plan.md 未给出）

- 按日分区表（明细事实：`fact_agent_runs/trajectory_steps/model_calls/
  tool_calls/retrievals/handoffs/failures/cost`）：
  `dynamic_partition.start = -90`（90 天热窗，对齐"明细事实热 90 天"）。
- 按月分区表（业务结论事实：`fact_outcomes/evaluations/rewards/feedback/
  experiments/training_samples` + 六张 `ods_*` + `dwd_order_item_detail`）：
  `dynamic_partition.start = -24`（约 2 年，对齐"聚合/维度 2 年"——这批
  表虽非严格意义的预聚合，但业务结论粒度、保留价值与维度表更接近）。
- 维度表：不分区（单分区，随表生命周期，符合"小表 broadcast"）。

这一映射是本任务的裁定，不是 plan.md 逐字规定的数字，3A6-2（Retention
落地任务本体）如需调整以此为基线讨论。

### 9. Hot/Cold 存储策略：建而不挂

`doris_cold_minio`（S3 Resource）+ `map_cold_90d`（Storage Policy）已建
且真实连通验证过（`CREATE RESOURCE` 会主动 `pingS3`，验证过程踩了两个
真坑，见下「§4 部署实况」），但**未在任何表上启用**——`plan.md` §7.2
把 Compaction/冷热调优明确划进 3H（"先通再硬化"），提前挂载在单节点/
单副本表上，一旦触发 cooldown 迁移，本机验证阶段反而会把简单问题复杂
化（S3 迁移失败模式多、可观测性差）。

### 10. `dim_skill` 上游 = `skill_versions`（继承自 plan.md 的不对称，非本任务引入）

`plan.md` §7.1 原文「`dim_skill` - Skill 版本表(P4)」——三张版本类维度表
（`dim_agent_version`/`dim_workflow_version`/`dim_skill`）里唯独
`dim_skill` 命名没带 `_version` 后缀，但 upstream 按字面仍是版本表
`skill_versions`（不是 `skills` 主表）。本任务照字面实现，只记录这个
不对称，不做修正（改动命名超出本任务授权范围）。

### 12. `fact_risk_metrics`：第 16 张事实表 + risk-metrics「实际不是 Avro」的发现（3A4-1）

治「`risk-metrics` 24h 即焚、消费端内存攒批即弃」（`plan.md` §2.2 断点 4 /
`batch3A-plan.md` §4.4「3A4-1」）。任务下达时的前提是"`risk-metrics` 是
Avro（`eventbus/schemas.py::RISK_METRIC_V1`），Doris routine load 不支持
Avro，所以要像 domain-events 那样新开一个 `risk-metrics-json` 桥接
topic"——**实测这个前提不成立**：

- `backend/flink/risk_job.py` 的 `KafkaSink` 用的是 `SimpleStringSchema` +
  `json.dumps(...)`，从来没有调用过 `avro_encode()`。
- `eventbus/schemas.py` 的 `SUBJECTS["risk-metrics-value"] = RISK_METRIC_V1`
  只是 schema registry 的**声明性契约**（这个 dict 本身不驱动任何序列化行
  为），全仓 grep `avro_encode\(` 只有两处调用点——`"run-events-value"`
  （`eventbus/bus.py`）和 `"domain-events-value"`（`analytics/ingest/
  test_producer.py`），从未传过 `"risk-metrics-value"`。
- `app.eventbus.risk_consumer.py`（docker-compose 里跑着的生产服务
  `risk-consumer`）直接 `json.loads(m.value)` 消费这个 topic——如果它真是
  Confluent Avro wire format（首字节固定 `0x00`），这行代码会对每条消息
  抛异常，而这是条一直在跑的生产链路。

三处证据互相印证：`risk-metrics` 从上线第一天起就是纯 JSON，`RISK_METRIC_V1`
这个 Avro schema 声明只是**未落地的意图**，不是运行时事实。据此改变实施
路线：**不新开 `risk-metrics-json` 桥接 topic**，直接对既有 `risk-metrics`
建 `format=json` 的 routine load（`rl_fact_risk_metrics`，见
`backend/analytics/ingest/routine_load.py`）。这跟 domain-events 的处理
（真 Avro，需要 `domain_events_bridge.py` 转码，见「偏离 5」）看似同构、
实则不同——不能把"个案 A 需要桥接"当成"这一类问题都需要桥接"的通用结论,
每次都要拿实测证据核对前提，不能照搬结构相似的旧方案。

新表 `fact_risk_metrics`（第 16 张，`fact_domain_events` 是第 15 张，见
「偏离 4」）：`DUPLICATE KEY(tenant_id, dt, metric)`，按天分区
（`dynamic_partition.start=-90`，日分区表统一口径），`hash(tenant_id)` 4
桶（低基数 topic，同 `fact_handoffs`/`fact_failures` 的桶数选择）。
`dims_json` 列是维度扩展预留位——`risk_job.py` 当前恒发 `dims: {}`，未启
用，不是遗漏。

风控实时判定路径（`risk_consumer.py` 的内存攒批 `WindowBuckets`）**行为不
变**——本任务不改 `risk_consumer.py`（任务边界明确排除），routine load
只是给 `risk-metrics` topic 多接了一个独立消费组（`doris_rl_fact_risk_metrics`），
Kafka 原生支持同一 topic 被多个消费组各自独立消费，互不干扰，同
`run-events-json` 早已是 `rl_fact_agent_runs`/`rl_fact_model_calls` 等
六个 routine load job 共享同一 topic 的既有模式。

### 13. checkpoint 迁 S3（MinIO）：真机验证与两个环境坑（3A4-2）

`FLINK_CHECKPOINT_URI` 指向 `s3://map-flink-checkpoints/checkpoints/`——
新建独立桶（不复用 `map-raw`）：Flink checkpoint 是运维态、由 Flink 自己
按 `state.checkpoints.num-retained` 滚动清理的临时状态文件，跟 `map-raw`
"一旦写入不做原地改写"的不可变 Lake 语义（`app/infra/lake.py` 模块
docstring）不是一回事，混进同一个桶会让 Lake 的"不可变前缀约定"名不副
实。桶用 `docker exec map-minio-1 mc mb local/map-flink-checkpoints`
手工建的（同「偏离 9」`map-doris-cold` 的先例——CREATE 类操作要求桶提前
存在）。

配置侧：`backend/flink/configure-flink.sh` 只在 `FLINK_CHECKPOINT_URI`
真是 `s3://` 前缀时才追加 `s3.endpoint`/`s3.path.style.access`/
`s3.access-key`/`s3.secret-key` 四项（不污染本地 `file://` 路径）；
`use_path_style=true` 必须显式开——原因与「偏离 9」的 Doris 冷存储 S3
Resource 一致（MinIO 没有 virtual-hosted 寻址需要的通配 DNS）。
`flink-s3-fs-hadoop-1.18.1.jar` 已在 `backend/flink/Dockerfile` 里下载
进 `/opt/flink/lib`（这版 Dockerfile 早于本任务就已就位，本任务未改这
段），无需新增插件。

**真机验证踩到的两个坑（如实记录）**：

1. `configure-flink.sh` 的 shebang 行被本机某个环节转成了 CRLF
   （`#!/bin/bash\r\n`），容器 `exec` 报 `no such file or directory`——
   这是 CRLF 场景下经典的"解释器名字多了一个 `\r`，内核找不到这个可执行
   文件"症状，不是脚本内容本身的问题。用 `tr -d '\r'` 清洗后重新 build
   即解决。`git show HEAD:...` 确认仓库里提交的版本本来就是纯 LF——是
   本机某个写回环节（不是本任务的编辑操作本身）引入的 CRLF，具体机制
   未查证到底，但现象和修复方法已经确认且可复现。
2. `docker-compose.yml` 里 `kafka` 服务的 `ports: ["19092:9092"]`
   实际上映射错了容器端口——`KAFKA_ADVERTISED_LISTENERS` 把
   `PLAINTEXT_HOST` 端口设成了 `19092`（不是 `9092`），Confluent 镜像在
   未显式设置 `KAFKA_LISTENERS` 时会让实际监听端口跟随
   `ADVERTISED_LISTENERS` 里的端口号（容器内真正监听 `29092`/`19092`，
   `9092` 上没有任何进程）。宿主 `19092→9092` 的转发因此打到一个空端口，
   TCP 层面能连上（docker-proxy 先接受连接再尝试转发到后端），但后端
   连接失败后立即被关闭，表现为"连接建立、发第一个请求后立即断开"。
   这不在本任务允许改动的服务范围内（`kafka` 不是 flink 相关服务，边界
   明确「别动别人的服务」），**未修复**，只记录现象和根因，供接手这个
   映射的批次参考。本任务的验证绕过办法：不走宿主端口，改用
   `docker exec map-kafka-1 kafka-console-producer/consumer --bootstrap-server
   localhost:29092`（容器内网端口，一直工作正常）直接生产/消费验证事件。

### 11. 六张维度表暂无 3A 阶段上游（新识别的钩子，非 batch3A-plan 原有清单）

`dim_model`/`dim_model_version`/`dim_prompt_version`/`dim_tool`/
`dim_application` 五张表在 3A 阶段没有可同步的 PG 上游（Model
Registry/PromptVariant 持久化/统一工具注册表/应用注册表均未建成）；
`dim_experiment` 是 `batch3A-plan.md` §9 明确点名的钩子。前五张是本任务
在真机实施后新识别的同类缺口——DDL 已建、空表，无摄取代码，记入这里
避免被误当作"漏做"。`MODEL_PROVIDERS_JSON` 配置本可以给 `dim_model` 做
一次性种子导入，但默认值是 `"[]"`（未配置），本次未做（留给有真实模型
清单时再接）。

## §4 部署实况（真机验证记录）

### 镜像与版本

`apache/doris:fe-4.0.8` / `apache/doris:be-4.0.8`（Docker Hub
`docker.1ms.run` 镜像加速拉取后本地 retag；直连 `registry-1.docker.io`
在本机环境持续超时，是环境层面的已知限制，非 Doris 本身问题）。

### 端口（宿主发布端口，容器内部端口不变）

本机另有一套无关的 docker-compose 项目（`postgres-server`/`kafka-server`
等容器名）占用了默认端口，实测冲突后改端口：

| 服务 | 默认端口 | 本次实际宿主端口 | 说明 |
|---|---|---|---|
| postgres | 5432 | **5433** | 容器内仍 5432 |
| redis | 6379 | **6380** | 容器内仍 6379 |
| kafka（PLAINTEXT_HOST） | 9092 | **19092** | 容器内网仍 `kafka:29092` |
| nacos | 8848/9848 | **18848/19848** | |
| minio | 9000/9001 | **29000/29001**（19000/19001 也被占用，二次改） | |
| doris-fe http/query | 8030/9030 | 8030/9030（未冲突） | |
| doris-be webserver | 8040 | 8040（未冲突） | |

验收当天（用户授权停掉本机其余 30 个无关容器后）上述端口已经空出，
按协调方指示**未回改**（churn 风险大于收益），以上表为最终状态。

### Doris 网络拓扑

`doris-fe`/`doris-be` 双网卡：`doris-net`（新建，静态子网
`172.30.0.0/24`，FE=`.10`/BE=`.11`——`FE_SERVERS`/`BE_ADDR` 只认 IPv4，
容器名会被 entrypoint 脚本的正则校验直接拒绝）+ `default`（compose 项目
默认网络，用于解析 `minio`/`kafka`/`schema-registry` 容器名——只挂
`doris-net` 时 BE 发起的 `CREATE RESOURCE` pingS3 报
`UnknownHostException: minio`，实测坑）。

### 内存实测

FE `-Xmx1536m` 起初配 `mem_limit=2g`，`docker stats` 实测常驻
**99.7%**（几乎无安全余量），上调到 `mem_limit=3g`（堆不变）后回落到
39.5%。BE `mem_limit=4g` + `be.conf` 显式 `mem_limit=2560m`（避免容器内
读到宿主机总内存算出过大默认值），实测常驻 ~27%，余量充足。

### 健康检查两处实测坑

1. FE 健康检查原写 `mysql ... SELECT 1`——这个 Doris 版本连常量查询也会
   路由到 BE 节点执行，零 BE 时报 `No backend available as scan node`，
   而 BE 的 `depends_on` 又等 FE healthy 才启动，构成死锁。改用
   `/api/health` HTTP 接口（不依赖 BE 是否注册）。
2. BE 健康检查原写 `(exec 3<>/dev/tcp/...)`——`CMD-SHELL` 走
   `/bin/sh`，这个镜像的 `/bin/sh -> dash`，不支持 `/dev/tcp`（bash 专属
   语法），健康检查恒定失败但服务其实正常。改用 `CMD` 数组形式显式点
   `bash`。

### 冷存储 S3 Resource 两处实测坑

1. Bucket 必须提前建好——`CREATE RESOURCE` 会主动 `pingS3`（PUT/HEAD/
   DELETE/LIST/multipartUpload 全套权限探测），桶不存在直接建资源失败。
   `docker exec map-minio-1 mc mb local/map-doris-cold` 手工建的。
2. `use_path_style=true` 必须显式加——不加，Doris 按 AWS 默认的
   virtual-hosted 寻址把 bucket 名拼进主机名（请求
   `map-doris-cold.minio:9000`），MinIO 没有对应通配 DNS，报
   `UnknownHostException`。

### 端到端验证证据（`backend/analytics/ingest/test_producer.py`）

真实发布到 Kafka 的事件（3 个 run × 5 事件 = 15 条 v3 run-events + 4 条
domain-events，Avro 真实编码），routine load 落表后 `SELECT COUNT(*)`
逐一核对：

| 表 | 预期 | 实际 |
|---|---|---|
| fact_agent_runs | 3（run.completed） | 3 |
| fact_model_calls | 6（2×3） | 6（含 3 条 `success=false` 合成失败信号） |
| fact_tool_calls | 6（2×3） | 6 |
| fact_handoffs | 0（未产生该类事件） | 0 |
| fact_retrievals | 0（未产生该类事件） | 0 |
| fact_domain_events | 4（经桥接） | 4 |

三个 MV（`REFRESH ... COMPLETE` 手动触发验证，`BUILD IMMEDIATE` +
`ON SCHEDULE EVERY 10 MINUTE` 是生产态刷新方式）：
`mv_tenant_daily_cost`/`mv_model_daily_calls_failure_rate` 数字与源表
手算完全一致；`mv_tenant_playbook_daily_hitrate` 因当时无 `fact_outcomes`
playbook 数据暂空（PG 批同步补数据后已有 1 行，见下）。

PG→Doris 批同步（`backend/analytics/ingest/pg_sync.py::run_all()`）：
真实起了空库→`Base.metadata.create_all()` 建表→
`_seed_pg_for_verify.py` 灌一租户完整数据（tenant/user/agent/
agent_version/product/inventory/customer/order/order_item/decision/
outcome）→ 跑一轮同步，12 个 PG 源表 job + 2 个 Doris 内部派生 job
（`dwd_order_item_detail`/`fact_cost_rollup`）全部成功，行数与 PG 源表
逐一相符；**二次运行验证幂等**（`dwd_order_item_detail`/`fact_cost`
行数不因重跑翻倍）。`backend/tests/test_doris_reconciliation.py`
16 个用例（6 张 ods/dim 行数对账 × N + 金额对账 + DWD 结构对账）**全部
真实通过**（非 mock）；`DORIS_QUERY_PORT` 指向不可达端口时 16 个用例
全部 `skip`（不是 fail），验证过 CI 侧安全性。

## 待决问题

1. `domain_events_bridge.bridge_loop()` 未接入 scheduler 常驻运行——
   domain-events 摄取目前只有"跑一次验证脚本"的证据，不是生产常驻链路。
2. `use_path_style`/冷存储策略只做到"建好待用"，真实 cooldown 迁移未
   验证过（3A6-2/3H 落地时需要补一次真实迁移验证）。
3. `dim_model` 等五张维度表的 3A 阶段空表状态，是否需要在 3B/3D/3E 到
   来前先做一次性占位导入（如 `MODEL_PROVIDERS_JSON`），留给下一批次
   决定。
4. ODS 六域表 env 派生口径（products/inventory/customers 固定 `prod`）
   是否需要更细粒度（如按租户 `TenantPolicy` 判定），3I 数仓分层任务
   评估。
