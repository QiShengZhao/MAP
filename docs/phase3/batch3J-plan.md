# 三期批次 3J · Agent Integration & Control Plane（任务级实施计划）

日期：2026-08-23（v1.0，按用户要求新增）· 状态：**预拆解**（开工前按实测回填 §0）  
周期：**6 周** · 工作量约 **31 人日** · 需约 **1.0 条 Agent 接入线 + 前端/治理支援**  
上游：`docs/phase3/plan.md` §5/§6.6/§19.1c/§20 · `docs/phase3/parallel-plan.md` H13 · ADR-27

> **定位**：把 Agent 做成可治理的跨应用接入平台。ERP 继续负责电商交易，Admin 继续负责平台治理；Agent Control Plane 负责“接入哪些应用、哪些能力、哪些数据源、用什么连接方式、允许哪些动作”。MAPstore 是首个真实接入，MAPquant、MAPindustrial 及任意行业应用只需实现同一套 Manifest/Capability/Connector Contract。
>
> **不改变引擎**：3J 不重写二期四引擎（Loop/Graph/Harness/RSI），不改变 `agent/engine`、`agent/execution`、3B–3I 的评测、优化、实验、数据与训练语义；行业差异放在 Manifest、Capability 和 Connector Pack 中。

## §0 现状（开工前实测）

| 领域 | 当前状态 | 3J 缺口 |
|---|---|---|
| Agent 运行时 | 二期四引擎与三期 Eval/Experiment/Execution 已存在，Agent 服务已有运行、工作流、实验等 API | 缺统一的“应用/能力/数据源/连接器/绑定”控制面 |
| 应用接入 | ERP/Admin 有局部 Agent 配置或入口，X 应用各自理解业务接口 | 无 Agent Authority；配置容易重复、漂移、跨库耦合 |
| 数据访问 | 3I 已提供 Metric Registry/Data API；部分历史代码仍可能保留服务内直连路径 | 缺 DataSource/Connector 统一注册、allowlist、健康与撤销 |
| 凭据治理 | 部署环境已有 Secret 设施，但接入契约未统一 | 禁止控制面保存裸密码/Token；需要 `secret_ref` + 轮换 |
| 管理端 | Admin/ERP 可显示局部 Agent 配置 | 缺独立 Agent Console：应用、数据源、连接器、绑定、策略、健康、审计 |
| 数据库边界 | Agent 与平台/商城仍有历史共享基础设施 | 3J 控制面元数据进入 Agent-owned `agent_control` 逻辑库，禁止 ERP/Admin 复制 ORM |

## §1 准入判据

| 判据 | 原因 | 任务 |
|---|---|---|
| 3I Data API、3B 评测/治理、3D Experiment API 已冻结 | 连接器与 binding 不能猜接口 | 3J0 开工检查 |
| Agent API 是唯一接入面 | 避免 ERP/Admin/X 应用各自直连数据库 | 3J0/3J3 |
| Secret 只能引用不能落值 | 接入任意行业后凭据数量和权限面会快速增长 | 3J2/3J4 |
| 租户 + env + capability + operation scope 完整 | 这是跨行业、跨商家、sim/prod 不串线的最小授权单元 | 3J3/3J4 |
| 不让行业差异进入引擎 | 防止 MAPstore 特例污染 Agent 核心 | 3J7 |

## §2 组 3J0 · 契约与 Authority 冻结

| ID | 内容 | 预估 |
|---|---|---|
| 3J0-1 | Application Manifest：`application_id/name/version/tenant/env/capabilities/connector_packs/health`；未知字段 fail-loud，版本兼容矩阵显式化 | 2d |
| 3J0-2 | Capability Contract：能力名、输入输出 schema、读写性质、幂等键、超时、风险等级、审批要求、Metric/Outcome 语义 | 2d |
| 3J0-3 | Connector Contract：HTTP/API、只读 Data API、Kafka/outbox、S3/MinIO、MCP 的统一 Protocol；错误、重试、断路、审计语义 | 1d |
| 3J0-4 | Agent Control Plane Authority 与 `agent_control` 逻辑库定案；`Application/Capability/DataSource/Connector/AgentBinding/AccessPolicy` 独立模型、RLS、db binding、迁移号登记（ADR-27） | 1d |

**TASK 3J0-1 §47 要点**：所有契约必须带版本、tenant/env 语义；binding 必须绑定 operation scope；控制面只存 metadata 与 `secret_ref`。ERP/Admin/任意 X 应用不得导入控制面 ORM。Contract tests 先于实现。

## §3 组 3J1 · Application Registry

| ID | 内容 | 预估 |
|---|---|---|
| 3J1-1 | 应用注册/更新/停用/版本兼容：MAPstore 首批；支持 MAPquant、MAPindustrial mock manifest | 2d |
| 3J1-2 | 能力发现与声明校验：manifest schema、capability version、依赖与环境兼容矩阵 | 1d |
| 3J1-3 | 应用健康摘要：版本、最近心跳、可用 connector、注册者、变更审计 | 1d |

## §4 组 3J2 · Data Source Registry

| ID | 内容 | 预估 |
|---|---|---|
| 3J2-1 | DataSource 模型：类型、endpoint/schema/table allowlist、数据分类、tenant 映射、刷新/延迟语义、环境、`secret_ref` | 2d |
| 3J2-2 | 连接凭据引用与轮换：Secret Manager 适配、版本化引用、撤销、过期、日志脱敏；数据库不得出现 token/password 明文 | 2d |
| 3J2-3 | 只读优先：Metric Registry/Data API 作为默认取数面；禁止任意 SQL、任意 URL、任意内网回源 | 1d |

**TASK 3J2-2 §47 要点**：secret 值不能进入 API 响应、日志、轨迹、事件或审计；仅记录 secret_ref、版本、轮换时间和状态。泄露扫描为 0 才能出 3J。

## §5 组 3J3 · Connector & Binding

| ID | 内容 | 预估 |
|---|---|---|
| 3J3-1 | Connector 运行时：连接测试、超时/重试/幂等/断路器、错误分类、死信与可回放；不成功时 fail-closed，不静默直连数据库 | 3d |
| 3J3-2 | AgentBinding：application + capability + datasource + tenant + env + operation scope + expiry + approval；重复绑定幂等 | 2d |
| 3J3-3 | 调用前授权：解析 binding、scope、policy、secret_ref 与 env；撤销后下一次调用即时拒绝 | 1d |

## §6 组 3J4 · Policy / Security / Governance

| ID | 内容 | 预估 |
|---|---|---|
| 3J4-1 | 平台管理员/租户管理员分权；跨租户、跨 env、未声明能力、无审批写操作全部拦截 | 2d |
| 3J4-2 | allowlist 与数据最小化：endpoint/schema/table/field 范围；第三方响应脱敏后才可进入轨迹/事件 | 1d |
| 3J4-3 | 配置变更、授权、撤销、连接测试、secret 轮换、失败调用写审计和 lineage | 1d |

**TASK 3J4-1 §47 要点**：默认只读；写操作必须有 Capability 风险等级、operation scope 与审批证据。sim 结果永远不能触发 prod promotion；任何未知 policy 枚举 fail-loud。

## §7 组 3J5 · Health / Observability

| ID | 内容 | 预估 |
|---|---|---|
| 3J5-1 | 定时探活与手工连接测试：延迟、P95、错误率、超时、断路、最近成功、数据新鲜度 | 2d |
| 3J5-2 | 控制面审计查询与告警：binding 变更、撤销未生效、连接器连续失败、死信积压 | 1d |
| 3J5-3 | 控制面故障降级：已批准且未过期的只读 binding 可按缓存继续；禁止新增/变更授权；交易面不受影响 | 1d |

## §8 组 3J6 · Agent Console

| ID | 内容 | 预估 |
|---|---|---|
| 3J6-1 | 独立前端 `webfront/apps/agent-console`：应用、数据源、连接器、绑定、策略、健康、审计七个页面 | 3d |
| 3J6-2 | Console 只调用 Agent API；secret 只显示类型/ref/状态；支持注册、测试、授权、撤销、回滚 | 2d |
| 3J6-3 | Admin `/config`、ERP `/agent` 改为入口或只读摘要，删除重复接入事实与数据库写路径 | 1d |

## §9 组 3J7 · MAPstore 与行业扩展

| ID | 内容 | 预估 |
|---|---|---|
| 3J7-1 | MAPstore Manifest + Connector Pack：商品/订单/库存默认走 Data API，写操作按能力和审批开放 | 2d |
| 3J7-2 | mock MAPquant/MAPindustrial：只提供 Manifest、Capability、Connector，不修改 `agent/engine`、`agent/execution`、3B–3I | 1d |
| 3J7-3 | 行业扩展指南：新应用接入清单、契约版本、secret、租户/env 映射、健康、回滚和审计 | 1d |

## §10 组 3J8 · 验收与收口

| ID | 内容 | 预估 |
|---|---|---|
| 3J8-1 | 契约/集成/租户隔离/env 隔离/权限/secret 泄露/撤销/幂等/连接失败/回滚测试 | 2d |
| 3J8-2 | 独立 `agent_control` 迁移、RLS、db boundary、备份恢复与删除级联演练 | 1d |
| 3J8-3 | Agent Console/API/OpenAPI、部署 runbook、ADR-27、行业接入指南定稿 | 1d |

## §11 排期与依赖

```
周1    3J0 契约/Authority/ADR-27/迁移登记
周2    3J1 Application Registry · 3J2 Data Source Registry
周3    3J3 Connector & Binding
周4    3J4 Policy/Security · 3J5 Health/Audit
周5    3J6 Agent Console · 3J7 MAPstore + mock 行业样例
周6    3J8 集成、边界测试、回滚演练与验收
```

依赖：3A 的 env/版本/事件契约；3B 的评测、治理、审计契约；3D 的 Experiment/Promotion/rollback API；3I 的 Metric Registry/Data API。3J 可与 3G 前半并行，但 3J0 必须在上述契约冻结后开工；3J8 完成后才允许 3G 做多应用自动实验与 3H 做接入安全终验。

## §12 出口验收（全绿才算 3J 完成）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | Agent 接入 Authority 唯一 | 架构测试：ERP/Admin/X 应用无控制面 ORM、连接配置和数据库凭据；所有注册/绑定走 Agent API |
| 2 | MAPstore 可接入 | Console 注册 → DataSource → Connector test → Binding → Agent 调用商品/订单/库存允许能力；审计链完整 |
| 3 | 任意行业可扩展 | mock MAPquant/MAPindustrial 仅新增 Manifest + Connector Pack；无需改 Agent 四引擎与 3B–3I 核心测试 |
| 4 | 安全边界 | 裸凭据扫描 0；任意 SQL/任意回源/跨租户/跨 env/无审批写操作 100% 拦截 |
| 5 | 撤销与回滚 | binding/secret 撤销下一次调用生效；连接器版本可回滚；审计含操作者、时间、原因、摘要 |
| 6 | 健康可观测 | 探活、P95、错误率、断路、数据新鲜度、死信可查询并可告警；控制面故障不伤交易面 |
| 7 | 独立数据库 | 所有控制面表登记 `agent_control`；RLS、迁移、备份恢复、删除级联通过 |
| 8 | 回归不变 | 二期四引擎、`agent/main.py` 既有路由、3B–3I 定向测试全绿；无 `agent/engine` 业务特例 |
| 9 | 文档齐套 | ADR-27、OpenAPI、Console 使用说明、行业接入指南、部署/回滚 runbook 完成 |

## §13 风险与边界

| 风险 | 缓解 |
|---|---|
| 🔴 控制面变成业务网关 | 只管理注册/连接/授权/健康/审计；订单、支付、库存、量化策略、工业控制仍由各应用 Authority 负责 |
| 🔴 凭据泄漏或任意回源 | `secret_ref` + Secret Manager + allowlist + 脱敏；无任意 SQL/URL/内网回源 |
| 🟠 Admin/ERP 重复事实 | 架构测试断言唯一 Authority；旧入口只链接/展示摘要 |
| 🟠 行业差异污染引擎 | Capability/Connector Pack 隔离差异；四引擎只消费稳定契约 |
| 🟡 控制面不可用 | 缓存已批准只读 binding；禁止新增授权；故障告警和恢复后重验 |

## §14 明确不做（留给后续）

通用 Agent/插件市场；任意业务无契约接入；把第三方数据库账号复制到商城/Admin；X 应用直连 `agent_control`；重写二期四引擎或三期 3B–3I 核心契约；自动批准高风险写操作。

🔴 契约表达不了的，记录进 ADR-27 待决项，不改契约。
