# 三期批次 3H · Hardening（任务级实施计划）

日期：2026-08-16 · 状态：**本地工具已收口 / 真实环境验收待运行**
周期：**6 周** · 工作量约 **26 人日** · 需约 **0.9 人并行**
上游：`docs/phase3/plan.md` §19.8/§20 · 输入文档 §45(3H)/§50/§51 · 全部前序批次出口

> 本批次 = 三期收口：§45 3H 全项（Scale/HA/Cost/Security/Governance/DR/Benchmark/Load/Chaos）+ plan §20 全部出口指标终验。
> 纪律：**硬化不引入新能力**——本批次发现的能力缺口记录进四期输入，不现场加活。

> 2026-08-24 本地更新：负载、备份恢复、ACL 与四类 Chaos 已形成统一的
> fail-closed 演练接口和定向测试，见
> [`batch3H0-4-local-hardening-verification.md`](evidence/batch3H0-4-local-hardening-verification.md)。
> 这些接口只接受 `hardening-*` 专用 `sim` scope 和 injected authority；真实基础设施
> 报告、持续窗口、RTO/RPO 与生产验收仍按本计划出口单独执行。

---

## §0 现状（预期基线，开工前实测复核）

| 领域 | 3G 末预期 | 已知薄弱点（2026-08-16 已可预判） |
|---|---|---|
| Kafka | 单 broker + ZooKeeper + RF=1 + PLAINTEXT 无 ACL（`config.py:188`，二期形态未动） | 多租户数据平台无 ACL 是硬项（plan P3-D12） |
| Doris | 单节点 FE+BE（3A 起步形态） | 无副本；备份未演练 |
| S3 | 单 root 凭据（`ObjectStorage` 现状）；桶策略未细化 | 消费者最小权限缺失 |
| 监控 | OTEL trace + pipeline_health 心跳 + Doris 指标；**无 Prometheus/Grafana**（compose 无此组件，二期实测） | 告警面依赖各平台自报 |
| 治理 | consent/删除级联/holdout/L-X 各自有测试 | 未做过端到端审计演练 |
| 双闭环 | 已通（3D/3E）+ 已自动化（3G） | 规模与故障韧性未验证 |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 终验 | plan §20 平台出口指标尚有未逐项复核者 | 3H6 |
| 规模 | 输入文档 §51「亿级 Trajectory 下 Contract 是否成立」需压测证据 | 3H0 |
| 安全 | PLAINTEXT/单凭据/无 ACL 在数据平台不可带入长期运行 | 3H1/3H2 |

---

## §2 任务

| 组 | ID | 内容 | 预估 |
|---|---|---|---|
| 3H0 Scale/Load | 3H0-1 | 🔶 规模压测：合成负载推演亿级轨迹（分区裁剪/routine load 吞吐/compaction/查询 SLA）；结算器与消费者批量上限验证；**Data API（3I）并发与缓存穿透压测**；出「Contract 在目标规模成立」报告（§51 判据） | 4d |
| | 3H0-2 | Benchmark 基线固化：关键查询/管道延迟基线入回归（性能回归可检测） | 2d |
| 3H1 HA | 3H1-1 | Kafka 生产级化评估与实施（P3-D12）：KRaft 迁移评估、RF 提升、**ACL 落地**（消费者按 group 最小权限）；Doris 副本/FE 高可用评估（单机约束下取可达上限，结论进 ADR-01 修订） | 4d |
| 3H2 Security | 3H2-1 | 数据面安全复审：S3 分桶策略与最小权限凭据拆分（raw/datasets/models 各自凭据）；Doris 查询服务层越权测试；训练产物供应链检查（生成工具/模型 artifact 校验和） | 3d |
| 3H3 DR | 3H3-1 | 备份恢复演练：PG（已有机制复核）+ Doris 快照 + Lake 版本化前缀 + Registry 元数据导出；**RTO/RPO 目标定案并实测** | 3d |
| 3H4 Chaos | 3H4-1 | 故障注入演练：消费者宕机（DLQ/重放）、Doris 不可用（分析降级、交易面无感——ADR-01 分离收益验证）、训练中断恢复（checkpoint）、结算器落后追赶 | 3d |
| 3H5 Governance/Cost | 3H5-1 | 治理审计演练：consent 拦截抽查、租户删除级联端到端（PG/Lake/Doris/Dataset 四层 + 审计留痕）、跨租户零泄漏扫描 | 3d |
| | 3H5-2 | Cost Intelligence 完整口径（能力 35 收口）：step→run→租户→平台四级成本对账；judge/训练/实验成本单列；成本异常告警 | 2d |
| 3H6 终验 | 3H6-1 | plan §20 全指标逐项复核 + 双闭环终验报告 + 三期收口文档（`docs/phase3/summary.md`，含 40 项能力终态矩阵） | 2d |

**TASK 3H0-1 §47 要点**：Domain Rules——压测数据带 `env=sim` 且租户为压测专用租户，压测后按删除级联清理（顺便验证 3H5-1）；压测不打生产 Kafka topic（影子 topic）。Acceptance：目标规模下查询 P95 达标、routine load 无积压、compaction 稳态。

**TASK 3H4-1 §47 要点**：Failure Cases 即任务本体；每场演练出 runbook 修订。Rollback：演练窗口显式公告，全部注入可一键停止。

## 排期

```
周1   3H0-1
周2   3H0-2 · 3H1-1 起
周3   3H1-1 完 · 3H2-1
周4   3H3-1 · 3H4-1 起
周5   3H4-1 完 · 3H5-1..2
周6   3H6-1 · 三期收口
```

## 出口验收（= 三期 Definition of Done 终验）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | plan §20 平台出口指标全绿 | 逐项复核表入 summary.md |
| 2 | 双闭环终验（优化环 prod ≥1 次；训练环 shadow ≥1 次；3G 自动化各 ≥1 次） | lineage 反查报告 |
| 3 | 规模报告：目标规模下 Contract 成立 | 3H0-1 报告 + 性能基线入回归 |
| 4 | Kafka ACL 生效、S3 凭据拆分 | 越权访问演练被拒 |
| 5 | RTO/RPO 实测达标 | 恢复演练记录 |
| 6 | 删除级联四层端到端 + 跨租户零泄漏 | 演练 + 扫描报告 |
| 7 | Chaos 四场演练完成且 runbook 更新 | evidence/ 存档 |
| 8 | 三期收口文档 + 40 项能力终态矩阵 | `docs/phase3/summary.md` 存在 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 压测暴露 Contract 级问题（分区/Key 模型撑不住目标规模） | 这正是 3H 存在的意义：修 = 改 ADR-02 + Doris 表重建（成本可控；PG/事件 Contract 已按 §51 标准设计） |
| 🟠 单机约束下 HA 上限低 | 如实记录可达上限与残余风险，触发条件写入 ADR-01 修订（不为 HA 引入 K8s——plan §11 边界） |
| 🟠 硬化期间演练与生产冲突 | 演练窗口化；数据面演练不触交易面（ADR-01 分离收益） |

## 明确不做

新能力（一律记四期输入）；K8s/多集群（plan §11 边界）；Prometheus/Grafana 体系引入（观测缺口如构成阻塞，作独立决策提请，不在硬化批次夹带）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
