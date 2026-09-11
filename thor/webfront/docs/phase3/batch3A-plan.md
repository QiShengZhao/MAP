# 三期批次 3A · Data Foundation（任务级实施计划）

日期：2026-08-17（v1.3：v1.1 按 F-13..F-30 收口复核；v1.2 增组 3A7 业务域接入；v1.3 按二期正式结项 `phase2-closure.md` 增 3A0-8 并确认旗标已生产打开）
周期：**10 周** · 工作量约 **70 人日** · 需约 **1.4 人并行** · 并行边界见 `parallel-plan.md`
上游：`docs/phase3/plan.md` §19.1 · 输入文档 §7–§11/§26/§28/§33–§34 · `docs/phase2/decisions/topology.md`（T-BIZ4）

> 本文档的输入是 **2026-08-16 对现网代码的实测**（三路审计），不是对上游文档的转述。
> 凡与上游文档冲突处以本文档为准，冲突项列在 §0。

---

## §0 现状（实测）

| 领域 | 现状 | 要补的缺口 |
|---|---|---|
| 事件 schema | Avro `RunEvent` v2：payload 为 JSON string、**无 env / 版本四元组 / step 成本字段**（`eventbus/schemas.py:12`） | schema v3（3A0-3） |
| 领域事件 | ERP 39 种事件走 outbox→Redis pub/sub（`services/shop_erp/events.py:106-108`），**不进 Kafka**，与平台 run 事件双总线并行 | domain-events sink（3A1） |
| 结算 | `decision_outcomes` **无任何写入方**；`settle_at` 无人扫；`feeds_rsi` 永远 False | 结算器（3A0-5） |
| 版本 | `AgentDef`/`WorkflowDef`/`Skill` 无版本字段，`instructions` 就地覆盖即丢（`models.py:522-535,1545-1567,512-520`）；Playbook 只有 YAML+内存对象 | 版本表（3A0-4） |
| 轨迹 | 归档管道生产级已调度；但 `context_digest` 三字段留空（`trajectory_archive.py:76-79`）、`tool_version=1` 硬编码（`:35`）、`outcome_verdict` 永不回填（`:86-88`） | 回填 + 接注册表（3A0-6/3A5-2） |
| 指标 | `risk-metrics` 24h 即焚、消费端内存攒批即弃；`ops_metrics` 零起点（全仓无物化视图）；12 个分析端点 PG 直查 + Redis 缓存，`stats_trend` 用 service 会话旁路 RLS 后手工过滤（`api.py:4690`） | Doris + sink（3A2/3A4/3A6-3） |
| Lake | 单桶 `agent-artifacts` 混装；轨迹 `trajectories/{env}/{tenant}/{y}/{m}/{d}/` NDJSON 分区已是雏形 | 三桶 + Parquet（3A3） |
| CDC | 零；PG 未开 `wal_level=logical` | 预埋（3A2-3 附带） |
| retrieval 信号 | 无 `retrieval.*` 事件（memory 检索是普通 tool.call）——fact_retrievals 无上游 | runner 增发（3A5-1） |
| 拓扑 | T-BIZ4 定案单机 VPS、K8s 已删；数据面资源诉求必然命中其重估触发条件 | 重估定案（3A0-1） |
| 二期收口 | 二期已正式结项（`phase2-closure.md`，15d1ba9）：**六个引擎旗标已生产打开且稳定**；SEO pack 已入库（F-14）但 CI 无断言；引擎六不变量无 CI 断言；batchF 计划文档仍缺；**guard_metrics 只有手动触发点（结转-6，prod 正在裸奔）** | 3A0-2/3A0-7/3A0-8 |

## §1 准入判据（优先级严格递减）

| 类 | 判据 | 任务 |
|---|---|---|
| **正在流失数据**（不可追溯） | 事件缺 env/成本历史不可补采；样本缺 consent 合规上只能弃用；版本每覆盖一次丢一版；决策无结算每天过期 | 3A0-3 / 3A0-6 / 3A0-4 / 3A0-5 |
| **外部关键路径** | 数据面机器资源采购/租用周期不受本仓控制 | 3A0-1（第一周启动） |
| **二期硬判据无证据** | 「第二 domain 0 行引擎改动」无 git/CI 证明 | 3A0-2 |
| **结构性断点** | 双总线不通、指标层不存在、血缘零起点 | 3A1 / 3A2 / 3A6 |

---

## §2 组 3A0 · 前置（二期承接 + 不可追溯五项）

### 2.1 现状（实测）

见 §0「结算 / 版本 / 事件 schema / 二期收口」四行。补充：`agent_decisions` 唯一写入方是人工驳回端点（`services/shop_erp/api.py:921-936`，`playbook_id="legacy:{agent_type}"` 占位）；`engine/rsi/outcomes.py` 的 `summarize()` 只统计 `feeds_rsi=True`，当前恒为空集。

### 2.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| 3A0-1 | T-BIZ4 重估定案：交易面/数据面分离方案、资源采购/租用启动，出 **ADR-01**（修订 T-BIZ4 适用范围而非废止） | 2d（+外部周期） |
| 3A0-2 | CI 增两断言：①「packs/ 变更不改 engine/」grep 判据（SEO pack 本体已入库 F-14，只补断言）②引擎六不变量断言（F遗-9） | 1d |
| 3A0-3 | 🔶 事件 schema v3：`RUN_EVENT_V3` + `DOMAIN_EVENT_V1` 定稿注册（ADR-23） | 3d |
| 3A0-4 | 🔶 版本表迁移：`agent_versions` / `workflow_versions` / `skill_versions` / `playbooks`（持久化）四表（P4） | 3d |
| 3A0-5 | 🔶 Outcome 结算器窄通路：settle 调度 + commerce 域 Resolver（P5） | 5d |
| 3A0-6 | context_digest 回填（P2）+ Sample 治理字段与 `TenantPolicy.training_consent`（P3，ADR-20） | 4d |
| 3A0-7 | 补 `docs/phase2/batchF-plan.md` 收口文档（F-1..F-30 事实回填；旗标灰度已由结项前完成并生产打开，不再是任务） | 1d |
| 3A0-8 | 🔶 **guard_metrics 定时消费器（结项结转-6）**：scheduler（注册器化后）周期评估守护指标 → 劣化调 F-24 回滚执行器 → 告警复用 burn_monitor 通道。**prod 旗标已全开而守护指标只有手动触发点（`execution/guard_metrics_hook.py`）——正在裸奔，与 3A0-1 并列第一优先** | 2d |
| 3A0-8b | 🔶 **GuardTarget 持久化 + apply 接线**（3A0-8 验收发现的收尾）：①`guard_targets` 表（序列化 apply_result/回滚位，迁移号 **0115** 缓冲号占用）+ 定时器从表加载；②四条 apply 成功路径（rsi_round/structure/text/code path）落 register——E/P 协作，E 线部分动 `packs/`。**没有它，定时器每轮评估数为 0，转-6 未真正闭环** | 3d |

### 2.3 关键任务 §47 规格展开（🔶 三项）

**TASK 3A0-3 · 事件 schema v3**

```
Bounded Context: Trajectory/Analytics    Aggregate: RunEvent/DomainEvent
Goal: Avro 事件携带 env、agent/playbook/prompt/workflow/tool 版本、step 级 tokens/cost/latency
Why: 事件侧不带则历史不可补采（P1）；Doris 全部事实表依赖这些列
Current: RUN_EVENT_V2（payload string、无 env）；领域事件无 Avro schema
Target: V3 subject 注册（BACKWARD：只追加带默认值字段）；DOMAIN_EVENT_V1 复用 outbox 信封字段
Schema: env(default "prod")、agent_version(default "")、playbook_version、prompt_version、
        workflow_version、tool_version、tokens_in/out(default 0)、cost_usd(default 0)、latency_ms(default 0)
Events: run-events 升 v3；domain-events 新建 v1
Dependencies: 无（先于 3A1/3A2）    Backward Compat: v2 消费者不受影响（默认值）
Migration: 无 DB 迁移；Schema Registry subject 演进
Tests First: serde 往返、v2 消费者读 v3、缺省值断言、env 必为 sim|prod 枚举校验
Failure Cases: 未知 env 值 fail-loud；生产者未填版本时默认空串不阻塞（记 metric 报警）
Feature Flag: EVENT_SCHEMA_V3_ENABLED（生产者侧灰度）    Rollback: 降回 v2 序列化，消费兼容
Acceptance: 新事件含全部 v3 字段；audit-writer/relay/Flink 无重启故障
```

> **3A0-3 验收记录（2026-08-17，Fable）**：已交付（11 新测试 + 39 既有全绿），两处偏差已裁定：
> ① `cost_usd` **不追加**——v2 已有同名 nullable 字段，实测 Avro 同名双字段解码静默互覆（「静默做错事」的 schema 层形态）；复用 v2 字段，flag 开时未传兜底 0.0，类型保持 nullable。规格原文的「cost_usd(double, default 0)」以此为准修正。
> ② `DOMAIN_EVENT_V1` 补 `event_id`（必填，映射 outbox `envelope["id"]`）——规格原文漏列，冻结前补齐（返修中）。
> 🔴 **部署约束**：`EVENT_SCHEMA_V3_ENABLED` 在 prod 开启的前置 = **3A5-1 env 接线完成**——当前 env 零真实调用点，先开 flag 会把 sim 事件错标为 prod，污染 env 隔离。ADR-23 正式文件随 3A0-7 落（冻结物暂为 schemas.py 顶部注释）。

> **W0 首波验收记录（2026-08-17，Fable；提交 c1106d5/1b680a7/7262100）**：
> · 3A0-3 通过（一轮返修补 event_id；12+39 测试绿）——**H1 契约冻结**。
> · 3A0-8 按交付范围通过（注册器四层等价证据、92/92 依赖测试绿、缺数据只告警不回滚）；**关键限制如实上报**：GuardTarget 为进程内存态且零生产调用方（apply 在 worker 进程、定时器在 scheduler 进程，跨进程不可见）→ 新任务 **3A0-8b**（持久化 + 接线），转-6 在 8b 落地前不算闭环。
> · 3A0-2 通过（12 断言 + 漂移检测 allowlist + diff gate）；顺手修正 `engine/__init__.py` 失效 docstring 引用；9 处文档性领域词 grandfathered 保留，Constraint↔GUARDRAILS 映射固化归入 3C6-3。
> · config.py 双泳道段并发碰撞按 §3 协议自然化解（两段独立追加），随 3A0-3 一次入库。

> **W0 第二波验收记录（2026-08-17，Fable；提交 7b694cf/b9e5e97）**：
> · 3A0-4 通过（before_flush 会话级监听——对规格「service 层收口」的偏离有据，接受；版本行存**前像**；`is_default` 裁定为非内容列——统一 ORM/批量两路径语义，routes_agent 兄弟重置的 Core UPDATE 绕过问题就地消解）。`created_by/change_reason` 暂空（session.info 通道已留，api 侧接线归 3C0-1 审计留痕一并做）。
> · 3A0-5 通过——**H2 契约冻结**（decision.settled 九字段 + feeds_rsi 语义，settler.py docstring）；「窄通路=管子接好等来水」如实定位：候选集在 Playbook 引擎写 executed 决策前为空。外生冲击注册表零调用方 → 并入 3A0-8b。
> · **迁移链跨会话冲突两次均在协议内化解**：0111 重挂 0117 之后（我方未提交侧改链）、3B 的 0137 自行重挂 0116 之后——链条 0110→0117→0111→0116→0137 单头，零 merge 迁移。号序≠链序已成惯例，记入 §4。

> **W0 第三波验收记录（2026-08-17，Fable；提交 2d0bc64/aab9ec6/cea013e + batchF 文档）**：
> · 3A0-8b 通过——**转-6 闭环**（guard_targets/exogenous_shocks 落表，四条 apply 通路中心化注册，最小可重建载荷有实证；顺手修「过期清扫 commit 被吞」真 bug）。残余「重建回滚位→runtime 服务内容」接线属既有缺口，归 3C。staging 真机演练列入部署清单（随 3A0-1）。
> · 3A0-6 通过（1 返修：归档落 decision_id + 归档→结算端到端拼合测试）——consent 闸「读样本记录不回查现行政策」是不追溯认定的正确构造；objective_id 结构性不可达，归 Playbook 引擎侧（3C）。
> · 审查自引入缺陷一处（PIPELINE_KEYS 平铺 TTL 致慢周期管道闪断）自修复（cea013e），如实记账。
> · 3A0-7 通过：`docs/phase2/batchF-plan.md` 追溯性收口，F-1..F-30 与提交 1:1 核对无缺号，二期文档惯例断点闭合。
> · 组 0 收官：**P1–P5 全部落地、H1/H2 冻结、转-6 闭环**；迁移链再经两次冲突（0115/0112）自愈，终态单头 0112。剩 3A0-1（外部资源，用户侧）。

> **W1 首波验收记录（2026-08-17，Fable；提交 45180da/4dbb1d7/9ef6fff/f4a25bd/e8e663b）**：
> · 3A1 通过——domain-events 双写（Redis 逐字节不变、Kafka 独立位点 `kafka_published_at` + 不相交查询、flag 默认关）+ 影子对比工具；顺带揪出并修复 3B 已提交 0140 的 SQLite 反模式（跨线主干修复 45180da，3B 待确认）。
> · 3A6-1 通过——**H8 冻结**（EdgeType 15 值全覆盖 §28 + 两钩子）；settler/版本监听两写入方幂等策略各有据；「CATALOG 会话写 PLATFORM 表」债务已文档化，进 3H 分库复核。
> · 3A5 通过——retrieval/model.call/saga 事件 + env 实证常量（Runner/Workflow 纯 prod 路径）；**`EVENT_SCHEMA_V3_ENABLED` 的 prod 前置解除**；Σmodel.call==Run.usage 对账不变量有测试。验收裁定：成本四元组经 bus 契约层提升进 v3 顶层列（e8e663b，Runner.emit 签名不动）。已知缺口记账：Critic 模型调用无遥测且不进 usage（既有，归 3B 成本口径核查）、workflow agent 节点模型调用因 db_lock 并发约束无遥测（归 3C6-2 Run 解耦）。
> · 迁移链本波再经两次跨会话重挂（0114→0140、0113→0114），终态单头 0113；跨会话测试期望集漂移两次（divergence/sim_regression timer），均一行修正。
> · **W1 剩余**：3A1-3 影子两周调度、3A2（Doris——真机等 3A0-1）、3A3 Lake 分桶、3A4 Flink sink、3A7 业务域 ODS、3A6-2 retention、3A6-3 端点迁移。

> **W1 数据面波验收记录（2026-08-17，Fable；提交 c64e54e/10908e6/3A2 波）**：
> · **3A0-1 定案**：ADR-01——数据面本机 Docker、64G 宿主；顺带清场：本机原有 ~30 个他项目容器（含占着 9000/9092/5432/6379 的同名中间件）经用户授权全部 stop，恢复清单在 scratchpad。
> · 3A3 通过（真实 MinIO）——三桶 + Parquet 双写 + 事件归档。验收修三处：**漏 `lake` 导入会被外层 except 吞成静默不写**、集成断言靠固定 run id 的陈旧对象**假绿**（清桶后重验 24/24）、作业清单漏登记。MinIO 该版本**静默丢弃** `AbortIncompleteMultipartUpload` 生命周期规则（读回校验发现）。
> · 3A2/3A7 通过（真机复核，非采信报告）：FE+BE healthy（FE 2G→3G，实测 99.7% OOM 风险后上调，现 68%）；`SHOW TABLES`=**37**（12 dim/15 fact/6 ods/1 dwd/3 mv）；routine load 实数据 3/6/6/4 且 3 行 `success=false` 提取正确；pg_sync 14 job 行数与 PG 一致且重跑幂等；对账 16/16 活数据绿、Doris 停机时正确 skip。**11 项真机偏离**入 ADR-02（MoW 分区列须入 key、`window` 保留字→`settle_window`、routine load WHERE 只见目标列、`INSERT...SELECT` 按位置对齐）。
> · 3A5 遗留 flake 定位并根治（`caplog` 依赖 root 传播被全局 logging 状态污染；行为断言一直是对的）——**全量套件 exit 0**。
> · 新任务 **3A2-6**（domain-events 连续摄取收口）：不在验收时顺手注册未验证的循环。

> **W1 收官 · 批次 3A 出口逐条对表（2026-08-17，Fable）——主体完成，出口未全绿，不签字**
>
> | # | 判据 | 实况 |
> |---|---|---|
> | 1 | P1–P5 全部上线 | ✅ |
> | 2 | `feeds_rsi` 真实样本 >0 | ✅ **=1**（decision_outcomes 1 行，学习链首条真实结算） |
> | 3 | 0 行引擎改动判据 CI 绿 | ✅ |
> | 4 | 事件进 Doris ≤5min | ✅ routine load 实测 |
> | 5 | PG↔Doris 对账 | ✅ 16/16（期间修掉 6 条孤儿，见下） |
> | 6 | 双总线影子对比零差异 | ⚠️ **未达**：机制在、首份真实报告已出，但含两处已解释漂移；两周窗口未跑（墙钟约束） |
> | 7 | 三分析端点迁移一致 | ⚠️ **2/3**：`analytics/overview` 因 `analytics_events` 无 ODS 表未迁（需新 DDL + pg_sync job） |
> | 8 | ADR 定稿 | ⚠️ **3/9**：ADR-01/02/21 已定案；03(CDC)/04(Lake)/20(Tenant Training Policy)/22(Lineage)/23(Event Schema v3)/24(Event Bus) 待补 |
> | 9 | 业务域 ODS + 分层命名 | ✅ 6 表 + 分层前缀全覆盖 |
>
> **本波真机验证暴露、且已修的问题**（纸面 DDL 一个都发现不了）：
> · `pg_sync` **只 upsert、从不传播删除** → PG 删过的行永久留在 Doris，对账漂移（实测 `SUM(total_cents)` PG=1314999 vs Doris=1318701，**差 3702 是金额分值不是行数**——原文只写"差 3702"，写 ADR-03 时被指出有歧义，见 `deletion.py:52`；顺藤查出 6 条孤儿含派生 DWD 一条）。已清扫恢复；**归属已定**：稳态漂移归 pg_sync 未来的对账清扫，删除触发的漂移归 `deletion.py` 直删（ADR-21）。
> · compose 里 kafka 端口映射 `19092:9092` 指向**容器无监听端口**（真实监听 29092/19092）；docker-proxy 照样接受 TCP，客户端表现为「连得上、bootstrap 立刻断」——**两个并行会话各自误判为 Windows 网络坑并绕过**。改 `19092:19092` 后宿主直连通过。
> · Doris 在 **MoW 表**上表级 `dynamic_partition.storage_policy` **静默接受且不可撤销**（分区级有校验、表级没有）；`fact_domain_events` 误设后属性清除与删分区两条路都被挡，最终 DROP + 重建才干净。与 MinIO 静默丢生命周期规则同一形态。
> · `risk-metrics` **本就是纯 JSON 不是 Avro**（三条独立证据），任务书前提被执行者推翻——直接建 format=json routine load，不需要桥接 topic。
>
> **并行事故**：一会话在共享树 `git stash`，卷走仍在运行会话的 flink 改动（对方已重做且更完整，无净损失，stash@{0} 留存）。协议已补禁令（parallel-plan §3-12）。
>
> **3A 收尾清单**：①判据 6 的两周影子窗口（墙钟，需开 `DOMAIN_EVENTS_KAFKA_ENABLED` 后自然积累）②`ods_analytics_events` DDL + pg_sync job → 迁 `analytics/overview` ③补 6 篇 ADR ④`ods_*` 表补 `create_history_partition`（3A6-3 实测：历史日期数据会让整批 executemany 失败且被 `run_all` 吞成 `-1`）⑤Lake `events/` 前缀混租户 → 无法按租户删（ADR-21 已记）。

> **W2 收尾波 · 出口复核（2026-08-17，Fable）——8/9 绿，判据 6 受墙钟阻塞，仍不签字**
>
> 收尾清单五项：②③④⑤ 全部完成并真机验证；① 未做，原因见下。
>
> | # | 判据 | W1 | W2 | 依据 |
> |---|---|---|---|---|
> | 6 | 双总线影子对比零差异 | ⚠️ | ⚠️ **仍未达** | 见下「判据 6 为什么这一轮做不了」 |
> | 7 | 三分析端点迁移一致 | ⚠️ 2/3 | ✅ **3/3** | 同数据分别走 PG/Doris 路径构造最终 JSON，**逐字节一致**；测试 17/17 |
> | 8 | 九篇 ADR 定稿 | ⚠️ 3/9 | ✅ **9/9** | 补 03/04/20/22/23/24/25，全部转「已定案」；注意判据要的是 01/03/04/20/21/22/23/24+25，**不含 02** |
>
> 其余判据（1/2/3/4/5/9）维持 W1 的绿，本波复跑对账套件 16/16 仍绿。
>
> **判据 6 为什么这一轮做不了（不是没做，是做不了）**：影子对比需要真实双写流量，而流量来自应用层。实测 compose 里**只有基础设施在跑，api/worker/scheduler/shop-erp 一个都没起**，没有 domain 事件生产者，开旗标也积累不出任何东西。且两周是墙钟约束，本会话内无解。另外此刻不宜起应用层——`pg_sync` 是无旗标的常驻注册 job，一起就会与正在做 PG↔Doris 行数对账的并行任务抢同一批数据。**结论：判据 6 的前置是「部署应用层 + 起两周表」，属于运维动作，不是开发缺口。**
>
> **本波真机验证暴露的问题**（同样纸面发现不了）：
> · **本机有两个 MinIO，3A3 的 Lake 验证跑在了错的那个上**。`map3a3-minio-verify`（手工 `docker run`，0.0.0.0:19000）持有全部 Lake 桶；compose 部署里的 `map-minio-1`（127.0.0.1:29000）**一个 Lake 桶都没有**。且前者因 git-bash 的 MSYS 路径改写实际服务 `D:/setup/Git/data`（容器可写层），挂载的卷是空的——`docker rm` 即永久丢数据。Lake 改造已全部改以 `map-minio-1` 为准。**连带更正**：compose 里「19000/19001 被本机其它进程占用」这句永久注释不实，占用者正是这个我方临时容器（16:50 创建，端口 remap 19:57 提交）——与 kafka `19092:9092` 同一形态：**我们自己制造的障碍被当成环境事实**。
> · **`rl_fact_domain_events` 被 W1 那次「MoW 冷存策略修复」静默杀掉**。DROP TABLE 把 routine load 置为 CANCELLED（`msg='table does not exist'`），表重建后 Doris 不会自动恢复；而 `SHOW ROUTINE LOAD`（不带 ALL）**不列 CANCELLED**，所以复核时看到「6 个全 RUNNING、一切正常」，实际 `fact_domain_events` 一直 0 行入库。**修一个东西静默弄坏相邻的东西。** 已恢复，生命周期陷阱与恢复办法写进 `routine_load.py`。
> · **Flink 的 S3 checkpoint 只活在容器内存里**：`.env` 与 compose 默认值都还是 `file://`，`docker compose up -d` 一重建就静默退回本地盘。已固化，并补 `minio-init` 幂等建桶（桶不存在时 Flink 是静默失败）。
> · **Avro BACKWARD 兼容是死代码**：`set_compatibility()` 与 `SCHEMA_COMPAT_MODE` 全仓除声明处外无任何调用/读取点，Schema Registry 显示的 BACKWARD 只是它自身默认值。**我们以为有的 schema 演进护栏只靠人工纪律**（记入 ADR-23）。
> · **`analytics/overview` 买家分解此前很可能从未在真 Postgres 上跑通**：`GROUP BY meta["product_id"]` 用裸 json 表达式——PG 的 `json`（非 `jsonb`）无相等/GROUP BY 算子直接报错；补 `.as_string()` 后 SELECT/GROUP BY 各建一次表达式又生成两个 bind 占位符再报 GroupingError。两个 bug 都只在换用真 asyncpg 后暴露，SQLite 测试永远发现不了。
> · **又一次差点假绿**：`ods_analytics_events` 初版漏 `create_history_partition`，当时 PG 163 / Doris 163 对得上，**纯因测试数据全在当月**。补挂后用可证伪方式重做对账（插 95 天前的历史行）才算数。
>
> **本波新增的未决项**（不阻塞 3A，但要有人认领）：
> · **没有任何东西监控 routine load 存活**——一个 job 被取消 = 该表静默断流，不报警也不出现在默认列表里。应接进 `pipeline_health.py`（用 `SHOW ALL ROUTINE LOAD` 判 State）。
> · **本机验证库从未跑过迁移**：`alembic_version` 表不存在、`pg_policies` 为 0、全部表 `relrowsecurity=f`。RLS 只在 alembic 迁移里施加（`db.py::RLS_SQL`），库是 `create_all()` 建的。**不是生产缺陷**，但意味着**本机上所有「RLS 隔离验证通过」的结论都是空的**——通过的是应用层谓词。要不要在本机装 RLS（`RLS_SQL` 幂等可单独执行）有连带风险（FORCE + GUC 未设会让查询返空），留给用户决定。
> · 事件信封缺 `tenant_id` 时落 `_unassigned` 哨兵前缀，这类事件按定义无法按租户删除（ADR-21 已记）。
> · `fact_agent_runs`/`fact_domain_events` 因 MoW 结构性不兼容冷存分层（ADR-21 已记，非遗漏）。

**TASK 3A0-4 · 版本表迁移**

```
Bounded Context: Deployment/Governance    Aggregate: AgentVersion/WorkflowVersion/SkillVersion/Playbook
Goal: 四张版本表；主表更新时自动落版本行；Playbook 从 YAML 加载态获得持久化 Authority
Why: instructions 就地覆盖即丢（P4）；回滚执行器（3D3）与全部 lineage 的前置
Schema: 各表含 id/entity_id/version/内容快照(JSON)/created_by/created_at/change_reason；
        版本号自增且 (entity_id, version) 唯一；存量数据回填为 v1
Migration: 迁移号 **0111**（parallel-plan §4 于 2026-08-17 重定基线：实况 head=0110，0109/0110 已被二期 F-28/B-E-1 占用）；登记 db_bindings→PLATFORM
Tests First: 更新主表自动 +1 版本；并发更新版本连续性；回填 v1 幂等；RLS 隔离
Failure Cases: 直写主表绕过版本钩子 → 以统一 service 层收口，测试断言无旁路
Feature Flag: 无（记录类，常开）    Rollback: 只加表不改主表结构，可安全回退
Acceptance: 改一次 AgentDef.instructions 产生一条 agent_versions；dim_agent_version 可同步
```

**TASK 3A0-5 · Outcome 结算器窄通路**

```
Bounded Context: Outcome    Aggregate: DecisionOutcome/OutcomeResolver
Goal: scheduler 周期扫 agent_decisions 中 settle_at 到期未结算者 → 调 domain Resolver 取观测值
      → 写 DecisionOutcome(verdict) → 回填 AgentTrajectory.outcome_verdict 与 feeds_rsi
Why: 学习链源头断点（P5）；RSI/Reward/Preference/背离监控共同前置
Current: 表在、无写入方；contracts.Playbook.settle_offset_seconds 已表达观测窗口
Domain Rules: verdict ∈ hit/miss/inconclusive/confounded；expected_direction+min_delta 判定；
      baseline_source=history（3D 前）；confounded 规则库最小集（数据缺失/外生事件标记）
Events: decision.settled（domain-events，v1）
Dependencies: 3A0-3（事件）    Migration: 无新表
Tests First: 到期结算/未到期不动/重入幂等（Unique(decision_id,window)）/verdict 四态各一例/
      feeds_rsi 仅 hit|miss 置 True/租户与 env 隔离
Failure Cases: Signals 取数失败 → inconclusive + 重试上限；驳回决策（status=rejected）不结算；
      多窗口（7d/30d/90d）各自独立行
Performance: 单批 ≤500 决策/轮，落后告警    Feature Flag: OUTCOME_SETTLER_ENABLED（默认开 staging）
Rollback: 关 flag 即停，无副作用    Observability: 结算延迟/成功率进 pipeline_health
Acceptance: feeds_rsi=True 真实样本 >0；rsi/outcomes.summarize() 吃到真实数据
```

### 2.4 关键约定

- **P1–P5 全部在本组完成，不许滑批**——这是本批次存在的第一理由。
- 3A0-1 若资源两周内不落地：3A2 全组用**本机 compose 单节点 Doris** 先行表模型开发，不阻塞；切换只是重部署。
- consent 默认 `none`；历史无 consent 数据显式标记 `consent_scope=absent`，**不做追溯认定**。

---

## §3 组 3A1 · 事件总线合一

### 3.1 现状（实测）

outbox 发布循环（`events.py:81-119`）：轮询 + 指数退避 + DEAD 终态 + Redis publish；信封已有 schema_version/trace_id/aggregate 字段。Kafka 侧 `ensure_topics()` 集中管理 topic。

### 3.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| 3A1-1 | `domain-events` topic（12 分区 / 30d 保留 / key=tenant_id）+ DOMAIN_EVENT_V1 Avro 化 | 2d |
| 3A1-2 | outbox 发布循环加 Kafka sink（**双写**：Redis 保留 SSE；Kafka 失败不阻塞 Redis 路径，独立重试位点列 `kafka_published_at`） | 2d |
| 3A1-3 | 影子消费对比两周（Kafka 侧 vs outbox 表逐条核对）→ 出对比报告 → 下游（Doris/结算）切 Kafka | 2d |

### 3.3 关键约定

- **PG outbox 表仍是唯一事实源**（ADR-24）；Kafka 是传输，不是 Authority——双写 ≠ Authority Redundancy。
- 消费者对未知 event_type **fail-loud 进 DLQ**，不静默跳过（「静默做错事」预防）。

---

## §4 组 3A2 · Doris

### 4.1 现状（实测）

零存量。上游就绪度：run-events（有）、domain-events（3A1）、PG 批同步源表（decisions/outcomes/版本表）随 3A0 齐备。

### 4.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| 3A2-1 | Doris 部署（compose，ADR-01 定的形态；FE+BE 单节点起步，冷存储指向 MinIO） | 2d |
| 3A2-2 | DDL 入仓版本化（`analytics/ddl/`）：12 维 + 3A 波次 10 事实表（`plan.md` §7.1，含 dim_experiment/fact_evaluations 等空表先建） | 4d |
| 3A2-3 | 接入管道：routine load（run-events/domain-events→事实表）+ PG 批同步（decisions/outcomes/版本表→dim/fact，分钟级）；**顺手开 PG `wal_level=logical`（预埋，ADR-03）** | 4d |
| 3A2-4 | 首批 3 个 MV（租户×日成本 / 租户×剧本×日命中率 / 模型×日调用与失败率）+ **PG↔Doris 对账测试**（行数+金额，Data Quality Test） | 3d |
| 3A2-5 | 分析查询服务层（统一拼租户谓词 + env 谓词，禁止透传原始 SQL） | 2d |
| 3A2-6 | **domain-events 连续摄取收口**（3A2 验收立项）：Doris routine load 不支持 Avro（真机报错实证），`analytics/ingest/domain_events_bridge.py` 已有 Avro→JSON 桥且**一次性模式已验证**；本任务=连续 `bridge_loop()` 的验证 + 开关 + 注册（DLQ/位点/重启语义按 relay/audit consumer 骨架）。**开工前置**：`DOMAIN_EVENTS_KAFKA_ENABLED` 开 staging（否则无源可消费） | 2d |

### 4.3 关键约定

- Key/分区/分桶严格按 `plan.md` §7.1；偏离须先改 ADR-02，不许代码先行。
- **Doris 职责禁区**（输入文档 §7）写进 ADR-02 与 review checklist：不承担交易/支付/租户身份/Runtime 状态机。
- 对账不平 → 阻塞出口验收，不允许「先上线后补账」。

---

## §5 组 3A3 · Raw Lake

| ID | 内容 | 预估 |
|---|---|---|
| 3A3-1 | 三桶分层：`map-raw` / `map-datasets` / `map-models`；不可变前缀 + 生命周期策略（ADR-04/21） | 2d |
| 3A3-2 | 轨迹 Parquet 双写（NDJSON 保留；同分区布局） | 2d |
| 3A3-3 | 事件归档 job：Kafka（两 topic）→ `map-raw/events/{topic}/{env}/{dt}/` NDJSON | 2d |

约定：现有 `agent-artifacts` 桶不动（artifact/checkpoint 原地）；轨迹归档新写入切 `map-raw`，旧对象不搬迁（记录分界时间）。

## §6 组 3A4 · Flink 扩展

| ID | 内容 | 预估 |
|---|---|---|
| 3A4-1 | 指标 sink：`risk-metrics` → Doris（治「24h 即焚」；risk_consumer 实时判定逻辑不动） | 2d |
| 3A4-2 | checkpoint 迁 S3（`FLINK_CHECKPOINT_URI` 已支持，改配置 + 恢复验证） | 1d |

## §7 组 3A5 · 信号补齐

| ID | 内容 | 预估 |
|---|---|---|
| 3A5-1 | runner 增发 `retrieval.*`（召回条目数/分数/来源 memory_ids）与 `model.call` step 事件（v3 成本字段落值） | 2d |
| 3A5-2 | 轨迹 `tool_version` 接统一工具注册表（替换 `_LEGACY_TOOL_VERSION=1`） | 1d |

约定：`model.delta` 流式事件不进轨迹归档（保持现状）；step 成本以 `model.call` 聚合为准，run 级 `Run.usage` 口径不变（对账测试覆盖两口径一致性）。

## §8 组 3A6 · 血缘与治理

| ID | 内容 | 预估 |
|---|---|---|
| 3A6-1 | `lineage_edges` 通用边表 + 首批写入方（Trajectory→Decision、Outcome→Decision、AgentVersion→组件版本）（ADR-22） | 3d |
| 3A6-2 | Retention 落地：Doris 分区 TTL、Lake 生命周期、PG 明细清理任务；**删除级联设计**（租户删除请求 → Lake/Doris/PG 三层，留审计）（ADR-21） | 3d |
| 3A6-3 | 分析端点第一批迁 Doris（stats/overview、stats/trend、analytics/overview）：显式租户谓词 + 新旧对照测试（治 C-5 旁路 RLS 先例） | 3d |

---

## §9 组 3A7 · 业务域接入与数仓分层约定（v1.2 新增，数据中台 3I 的前置）

### 9.1 现状（实测）

业务数据（orders/order_items/products/inventory/customers/shop_funnel_events/analytics_events）全在 PG OLTP，无任何同步与分层；12 个统计端点直查这些表（`services/shop_erp/api.py:4635-4742`）。3A2-3 的批同步管道与 3A1 的 domain-events 流即其接入通道，本组只是扩接入面 + 定分层约定。

### 9.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| 3A7-1 | 业务域 ODS 批同步：六域表（orders/order_items/products/inventory/customers/funnel）→ Doris `ods_*`（复用 3A2-3 管道；含 env 与租户列；对账测试覆盖） | 4d |
| 3A7-2 | 🔶 数仓分层命名约定定稿（`ods_/dwd_/dws_/ads_` 前缀，智能层事实表并入同一命名空间；**ADR-25 与 3I0 共用**）+ DWD 首表 `dwd_order_item_detail`（订单明细宽表，验证分层链路） | 2d |

### 9.3 关键约定

- **分层命名从本批次第一张 DDL 就执行**——命名错了后补 = 全部重建（不可追溯项的近亲）；3A2-2 的 DDL 按此约定回改。
- 本组只做 ODS + 一张 DWD 验证表；DWS/ADS/指标注册表/取数服务全部在 3I，不在本批次夹带。
- 业务域同步是**只读旁路**：对 OLTP 无写、无 schema 变更，失败不影响交易面。

## 🪝 后续批次钩子（本批次 Definition of Done 的一部分）

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| `dim_experiment` / `fact_evaluations` / `fact_rewards` / `fact_training_samples` 空表先建 | 3A2-2 | 3B/3D/3E 接入时改 DDL 版本 |
| `decision.settled` 事件进 domain-events | 3A0-5 | 3B Business Eval / 背离监控无订阅源 |
| lineage_edges 的 edge_type 枚举含全部 §28 环节 | 3A6-1 | 后续平台接入改枚举（静默做错事风险） |
| Sample 治理字段全 12 项（含暂不消费的 label_source/redaction_version） | 3A0-6 | 3E Dataset Factory 建表返工 |
| consent 三态含 `own_models`（三期只用 none/shared 判定） | 3A0-6 | 租户自有模型训练（后续）改枚举 |
| 全部 DDL 走 `ods_/dwd_/dws_/ads_` 命名（v1.2） | 3A2-2/3A7-2 | 3I 数仓分层与指标注册表要重建表 |
| ODS 六域表含 env 与租户列（v1.2） | 3A7-1 | 3I 的 DWS/报表无法按 env 隔离 |

## 排期与依赖

```
周1    3A0-1(定案+启动采购) · 3A0-8(裸奔止血) · 3A0-2 · 3A0-3
周2    3A0-4 · 3A0-5 起 · 3A1-1
周3    3A0-5 完 · 3A0-6 · 3A1-2
周4    3A0-7 · 3A1-3(影子两周起) · 3A2-1
周5-6  3A2-2 · 3A2-3 · 3A3-1..3
周7    3A2-4 · 3A4-1..2
周8    3A2-5 · 3A5-1..2
周9    3A6-1..3 · 3A7-1
周10   3A7-2 · 对账/验收/缓冲 · batch3B/3I 前实测复核
```

依赖：3A0-3 → 3A1/3A2/3A5；3A0-4 → dim 同步与 3A6-1；3A0-5 → fact_outcomes；3A1-3 影子期与 3A2 并行不阻塞。

## 出口验收（全绿才进 3B）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | P1–P5 全部上线 | 新事件含 v3 字段；`select count(*) from decision_outcomes` >0；改 AgentDef 产生版本行；样本治理字段存在；新轨迹 context_digest 非空率 ≥95% |
| 2 | feeds_rsi 真实样本 >0 | SQL + `rsi/outcomes.summarize()` 单测跑真实数据 |
| 3 | 0 行引擎改动判据 CI 绿 | CI 日志含两断言通过 |
| 4 | 事件进 Doris ≤5min | 注入标记事件计时 |
| 5 | PG↔Doris 对账通过 | Data Quality Test 套件绿 |
| 6 | 双总线影子对比零差异 | 对比报告入 `docs/phase3/evidence/` |
| 7 | 三个分析端点 Doris 版与 PG 版结果一致且带租户谓词 | 对照测试 + grep 无裸 SQL |
| 8 | ADR-01/03/04/20/21/22/23/24 + ADR-25（分层命名部分）定稿 | 文件存在且状态=已定案 |
| 9 | 业务域 ODS 六表可查且对账通过；全部 DDL 遵循分层命名（v1.2） | 对账套件绿 + DDL grep 无未加前缀表 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 数据面资源延期 | 本机单节点先行；切换=重部署，DDL/管道代码不变 |
| 🟠 Doris 学习曲线（团队首个 OLAP 组件） | 3A2-1 起即写 runbook；对账测试兜底正确性 |
| 🟠 双写增加 outbox 循环故障面 | Kafka sink 失败不阻塞 Redis；独立位点独立重试 |
| 🟡 v3 字段生产者漏填 | 默认值不阻塞 + 漏填率 metric 报警 |

## 与并行会话的边界

| 文件/区域 | 归属 |
|---|---|
| `eventbus/` `analytics/` `intelligence/` `backend/flink/` | 本批次独占 |
| `domain/models.py` 新表段、alembic 新迁移号 | 先声明再占用（并行会话协作协议，冲突改挂并记录） |
| `services/shop_erp/api.py` | 只动三个分析端点，不碰其余（6299 行大文件，最小 diff） |

## 明确不做（顺延）

| 项 | 去向 | 理由 |
|---|---|---|
| Debezium/Connect 部署 | ADR-03 触发条件 | outbox+批同步已覆盖；单机组件克制 |
| fact_evaluations/rewards/experiments/training_samples 数据接入 | 3B/3D/3E | 空表先建，上游未生 |
| 全部 12 个分析端点迁移 | 3B 起随平台逐步 | 先证明三个的正确性范式 |
| Doris 多副本/HA | 3H | 先通再硬化 |

🔴 本批次若发现契约表达不了某类东西，**记录进 ADR 待决项，不改契约**（沿二期 batch0-plan §8 纪律）。
