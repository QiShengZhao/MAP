# ADR-22 · 通用血缘边模型（lineage_edges）

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §12.2（Full Lineage §28 全链路）· `docs/phase3/batch3A-plan.md`
3A6-1 行 + 🪝 钩子「lineage_edges 的 edge_type 枚举含全部 §28 环节」·
`docs/phase3/parallel-plan.md` §5 H8（冻结契约定义）· `docs/phase3/plan.md`
ADR 清单第 22 条

## 决策

**用一张跨批次通用的边表 `lineage_edges`（PG，PLATFORM 库）记录
`(src_type, src_id) --edge_type--> (dst_type, dst_id)` 三元关系，不建图数
据库、不建物理外键；`EdgeType` 枚举当前 15 个取值，覆盖 plan.md §28 Full
Lineage 全部相邻环节，枚举值允许追加，但两个写入函数的签名与幂等语义是
H8 冻结物，改动需走变更单。**

- 表定义：`backend/app/domain/lineage_models.py:144-167`（`LineageEdge`），
  唯一约束 `(src_type, src_id, dst_type, dst_id, edge_type)` 防重复写入
  （lineage_models.py:153-155），两条按 `(tenant_id, src_type, src_id)` /
  `(tenant_id, dst_type, dst_id)` 的复合索引服务五连问查询
  （lineage_models.py:156-157）。迁移
  `backend/alembic/versions/20260817_0113_lineage_edges.py`，活集群
  （`map-postgres-1`）已建表并挂 RLS（迁移第 59-60 行 `RLS_SQL`）。
- `src_id`/`dst_id` 是裸字符串，不建 `ForeignKey`（lineage_models.py:30-38）。
- `EdgeType` 全 15 个取值分三组（lineage_models.py:69-92）：
  1. §28 Full Lineage 相邻环节对，11 个（`USER_TO_RUN` … `DEPLOYMENT_TO_RUN`），
     本批次实际消费 0 个——仅占位。
  2. domain 侧决策概念，2 个：`TRAJECTORY_TO_DECISION`（本批次不消费）、
     `OUTCOME_TO_DECISION`（本批次消费）。
  3. AgentVersion 谱系，2 个：`AGENT_VERSION_SUPERSEDES`（本批次消费）、
     `AGENT_VERSION_HAS_COMPONENT`（本批次不消费）。
  实测校验（2026-08-17，`python -c "from app.domain.lineage_models import
  EdgeType; print(len(EdgeType.ALL))"`）：`EdgeType.ALL` 长度确为 15，与任
  务描述一致。
- 两个写入函数（`backend/app/intelligence/lineage.py`）：`record_edge`
  （async，`add`+`flush`，撞 `IntegrityError` 用 `session.begin_nested()`
  SAVEPOINT 吸收，见 lineage.py:124-149）与 `record_edge_sync`（sync，专为
  `version_models._version_before_flush` 这个不能 `await` 的同步钩子存在，
  用「先查后加」而非 SAVEPOINT，见 lineage.py:154-182）。两者幂等实现策略
  故意不同（lineage.py:24-43），共享同一份行校验与同一张表。查询原语
  `edges_from`/`edges_to`（lineage.py:187-212）分别答"这个节点产生了什
  么"（正向）与"是什么产生了这个节点"（反向），是 plan.md §14「五连问一键
  可答」验收标准的数据基础。
- H8 冻结的是这两个写入函数的**签名与幂等/best-effort 语义**，加上
  `EdgeType` 枚举本体；**枚举值本身允许追加**（`lineage.py:9-12`：「先占
  位，用的时候只需要在自己的写入点调用 `record_edge`」），冻结后改函数签
  名走变更单流程（`parallel-plan.md` 第 135 行）。

## 背景

三期要求「双向可查链照建」：`Production Output ↔ Model Version ↔ Training
Run ↔ Dataset Version ↔ Samples ↔ Original Trajectory`，以及 §28 Full
Lineage 全链路 `User → Run → Trajectory → Outcome → Evaluation → Dataset →
Training → Model → Agent Candidate → Experiment → Deployment → Run ↺`
（plan.md 第 434 行）。这条链路上的每个环节要到 3B/3D/3E/3G 才逐个落地，
链路两端分属不同批次、不同开发者、不同表——如果没有一张提前存在的通用边
表，未来每个环节都要各自发明"怎么记这条关系"，字段名/方向语义/幂等策略会
逐批次漂移（lineage_models.py:12-19）。本文件（3A6-1）补的是这张通用边
表：只记"谁指向谁、以什么关系"，不预设任何具体业务模型的外键。

批次里两个真实写入方各自搭乘既有写入路径的顺风车，不是独立的边写入任务：
`OutcomeSettler._backfill_trajectory`（结算产出 Outcome→Decision 边）与
`version_models._version_before_flush`（AgentDef 版本更新产出
AgentVersion(n)→AgentVersion(n-1) 边）。

## 理由

### 1. 为什么是边表，不是图数据库

血缘链横跨 PG 的全部四个逻辑库（PLATFORM/CATALOG/ORDER/SUPPORT）与未来的
Doris/Lake——事实表、数据集、模型这些"节点"根本不在 PG 里
（lineage_models.py:32-34）。plan.md §14「五连问一键可答」这条验收标准，
本质只需要"给定一个节点，一跳正向/反向遍历"这个能力，`edges_from`/
`edges_to` 两个 SQL 查询原语已经覆盖（lineage.py:64-69, 187-212）。引入图
数据库意味着新增一整套存储技术栈（备份、HA、权限模型、运维知识）来换取当
前用不到的多跳图遍历优势，文档与代码都没有讨论过这个选项，本 ADR 据代码
体现的设计取向复述其否决理由，不代表原始决策讨论确实比较过图数据库这一
项——**这一点未验证**，只能确认最终选择是边表而非图数据库。

### 2. 为什么不建物理外键

`src_id`/`dst_id` 设计成裸字符串是因为血缘链横跨全部逻辑库，将来还跨物理
存储介质（PG/Doris/Lake）；与仓库既有先例
`PreferencePair.rejected_decision_id`、
`AnnotationTask.target_decision_id`（跨逻辑库不建物理外键）同一判据，是
其"更彻底的版本"（lineage_models.py:35-38）。

### 3. EdgeType 枚举封闭性的代价

H8 冻结的不是枚举值本身（值允许追加），而是两个写入函数的签名/幂等语义；
这意味着接入一个新环节的代价很低（在自己的写入点调 `record_edge` 并在枚
举里补一个值），但**已知代价**是：15 个值里有 13 个（11 个 §28 相邻对 +
`TRAJECTORY_TO_DECISION` + `AGENT_VERSION_HAS_COMPONENT`）目前只是设计意
图层面的占位——没有一次真实写入检验过它们的字段填法（比如
`USER_TO_RUN` 边的 `src_id` 该填 `users` 表的哪个字段、是否需要额外上下
文）在实践中是否真的可行，这一点在真正的写入方接入之前**未验证**。

### 4. `lineage_edges` 实况：活集群真实行数为 0（已验证，非未验证的推测）

已直接查询活库验证（2026-08-17，`map-postgres-1`，`SELECT count(*) FROM
lineage_edges` → `0 rows`；`SELECT count(*) FROM lineage_edges GROUP BY
edge_type` → 空结果集）。这不是 bug，是两条真实写入方各自的触发条件均未
在生产数据里被命中过——已逐一核实：

- **`OUTCOME_TO_DECISION`**（`settler.py:482-485`，写入方①）：只在结算器
  扫到 `status='executed'` 的 `AgentDecision` 时触发。`settler.py` 模块
  docstring 原话（第 89-92 行）："当前没有任何 domain 的 Playbook 引擎在
  生产真正写 status="executed" 的 AgentDecision（批次 F 才落地），所以本
  结算器在真实生产环境里现在扫到的候选集是空的"。已验证：活库
  `agent_decisions` 共 1 行，`status='executed'` 的行数为 0
  （2026-08-17 实测）。
- **`AGENT_VERSION_SUPERSEDES`**（`version_models.py` 的 `before_flush`
  钩子，写入方②）：只在同一 `AgentDef` 被编辑到第 ≥2 个版本时触发（首次
  编辑产出 version=1，没有前一版本可指，不产出边，见
  `test_lineage_edges.py:227-232`）。已验证：活库 `agent_versions` 共 1
  行（2026-08-17 实测），即目前没有任何 `AgentDef` 曾被编辑出第二个版
  本，这条写入路径的触发条件同样从未被命中。

结论：`lineage_edges` 处于"schema/索引/唯一约束/RLS 均已在活集群生效，两
条写入路径代码也各自有单元测试覆盖通过，但生产数据从未真正触发过其中任
何一条"的状态——是"表在、无写入方触发"，不是"代码有 bug 导致写不进去"，
也不是只有"结算器还没结算过"一个原因（两条路径都各自空转，缘由不同）。

### 5. 两套幂等实现的原因

`record_edge`（async）用 `add`+`flush` 再靠 SAVEPOINT 兜底 `IntegrityError`，
是仓库已有先例（`app.scheduling.scheduler._append_new_tracking_events`、
`app.api.routes_platform` 同款写法，lineage.py:26-31）。`record_edge_sync`
必须存在，是因为 `version_models._version_before_flush` 这个钩子本身是同
步回调，即使背后是 `AsyncSession` 也不能 `await`（lineage.py:18-22）；它
改用「先查后加」而非 flush/SAVEPOINT，是因为 `before_flush` 触发时 session
正处于一次外层 flush 的准备阶段，手工再调用 `flush()`/`begin_nested()`
是否安全没有 SQLAlchemy 官方文档背书（lineage.py:32-38）。这个「先查后
加」的降级实现只在已知调用方特征（`src_id` 永远是本次 flush 新生成的
`uid()`，不可能撞历史行）下安全，不是通用并发安全实现，仅限
`record_edge_sync` 这一条路径（lineage.py:38-43, 164-171）。

## 备选方案与否决理由

- **图数据库**——否决：引入新存储技术栈的运维成本（备份/HA/权限模型都要
  重新建一套），而当前血缘查询需求（五连问=一跳正向/反向遍历）不需要图数
  据库的多跳查询优势，一张 PG 表配合两个 SQL 查询原语已满足验收标准（见
  「理由」第 1 条）。
- **物理外键**——否决：血缘链跨 4 个逻辑库 + 未来 Doris/Lake，外键无法跨
  库/跨存储介质生效，与仓库既有先例（`PreferencePair`/`AnnotationTask` 的
  裸 id 字段）一致（见「理由」第 2 条）。
- **每个环节各开一张专用边表**——文档没有直接讨论过这个方案，不编造已被
  否决的具体论证；但从"通用边表"这一设计选择本身可以反推：一张通用表让
  "任何后续批次的对象只要知道自己的 `(type, id)` 就能挂边，不需要认识对
  方的 ORM 类"（lineage_models.py:18-19）,这是选边表时明确写出的设计目
  的，专表方案会打破这个跨批次解耦目的。

## 后果与限制

- **13/15 个 EdgeType 取值零验证**：占位的 §28 相邻环节 edge_type 的字段
  填法只存在于设计意图（docstring），未经一次真实写入检验（见「理由」第
  3 条）。
- **`lineage_edges` 目前无法回答任何真实的血缘问题**：`edges_from`/
  `edges_to` 两个查询原语本身逻辑正确（`test_lineage_edges.py` 单元测试
  覆盖，均通过），但查询的是一张空表——plan.md 第 710 行「五连问一键可
  答」这条验收标准在**功能**上已经打通（写入/查询代码都在、测试都绿），
  在**数据**上暂时没有内容可答，这是当前活集群的真实状态,不是本 ADR 自
  行推测。
- **写入路径的会话归属存在一处文档与代码不一致**（如实记录，供后续核实）：
  `lineage_models.py` 第 47-54 行「已知限制」一节称"settler.py 的
  Outcome→Decision 边写在 CATALOG 会话"，并据此论证"物理分库前是安全
  的（回落到 PLATFORM 同一物理连接）"；但实际代码
  `settler.py:455-489`（`_backfill_trajectory`）里 `record_edge` 调用发生
  在 `async with db_mod.session_for(PLATFORM) as pdb:` 块内（settler.py
  第 477 行），是 **PLATFORM** 会话，不是 CATALOG 会话——这与 `settler.py`
  自己模块 docstring 第 14-18 行"（PLATFORM 会话，独立事务——两库不通，
  失败只记日志…）"的说法一致。`lineage_models.py` 引用的交叉引用段落
  "`app.intelligence.lineage` 模块 docstring「跨会话写入的当前可行性」一
  节"经核实**在 `lineage.py` 中不存在**——已通读该文件全文（`lineage.py`
  共 213 行），没有这个标题的段落，是一处失效的交叉引用。本 ADR 按实际
  代码行为（PLATFORM 会话）记录，`lineage_models.py` 该处描述判定为**过
  时/不准确**，本次任务文件边界不包含 `lineage_models.py`，未做修正，留
  待有权限改 `domain/` 的批次核实并更正该模块 docstring。

## 未决问题

1. **剩余 13 个占位 edge_type 何时接入写入方**：卡在各自的上游对象本身还
   没有落地（Run/Trajectory/Evaluation/Dataset/Training/Model/Candidate/
   Experiment/Deployment 等要到 3B–3G 才逐步存在），不是本批次能解决的。
2. **`TRAJECTORY_TO_DECISION` 边的写入方未落实**：`lineage_models.py` 第
   80-82 行称该边"由验收者随 3A5 协调"，本次检索没有找到证据表明 3A5 相
   关代码里已经有函数写这条边——是否已经协调、协调结果是什么，仍是空白。
3. **`lineage_models.py` 模块 docstring 关于 settler.py 写入会话的描述不
   准确**：见「后果与限制」，需要有权限修改 `domain/` 的批次核实并更正。
