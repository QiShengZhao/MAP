# MAP Phase 3 · Agent Intelligence & Learning Platform
## AI Planning Context — Full Scope Edition

> 本文用于 Claude / Coding Agent 读取并生成 MAP Phase 3 的详细技术规划。
>
> Phase 3 不采用 MVP 思路。
>
> Phase 3 应尽可能一次建立完整、可扩展、长期可演进的 Agent Intelligence / Data / Learning 基础设施，避免进入 Phase 4 后因为早期抽象不足而重构核心数据协议、训练数据模型、Evaluation Contract 或 Agent Optimization Pipeline。

---

# 1. Phase 3 Positioning

MAP 当前产品架构保持：

```text
MAP
│
├── Agent Platform
│
└── X Applications
    ├── Shop
    ├── ERP
    ├── Support
    ├── SEO / Content
    └── Future Domains
```

Agent Platform 是底层能力，电商属于 X Application。

Phase 3 在 Agent Platform 之上增加新的平台层：

```text
                 X Applications
                       │
                       ▼
                 Agent Platform
                       │
                       ▼
             Agent Intelligence
                       │
        ┌──────────────┼──────────────┐
        ▼              ▼              ▼
    Data Platform    Evaluation     Learning
        │              │              │
        └──────────────┼──────────────┘
                       ▼
               Self-Optimization
                       │
                       ▼
                  Agent vNext
                       │
                       └────────────↺
```

Phase 3 最终目标：

# 从 Agent Execution Platform 演进成 Agent Learning System。

---

# 2. Phase 3 Engineering Philosophy

整个 Phase 3 使用：

```text
宏观：DDD
微观：TDD
数据：Event Driven
智能：Evaluation Driven
优化：Experiment Driven
模型：Data Driven
发布：Gate Driven
```

即：

```text
DDD
↓
Bounded Context

TDD
↓
Implementation Correctness

Event
↓
Data Connectivity

Trajectory
↓
Agent Experience

Evaluation
↓
Objective Signal

Optimization
↓
Candidate

Experiment
↓
Proof

Training
↓
Capability Learning

Gate
↓
Production Safety
```

---

# 3. Phase 3 Is NOT Minimal Scope

Claude 不应按照：

```text
先做最简单版本
↓
以后再加
```

规划 Phase 3。

应按照：

```text
先定义长期 Contract
↓
设计完整 Domain
↓
实现核心能力
↓
高级功能可以灰度关闭
```

即：

> 可以暂时不启用某项高级能力，但三期的 Schema、Domain Boundary、Event Contract、Version Contract 和扩展点必须提前设计正确。

允许：

```text
feature disabled
experimental
beta
shadow only
offline only
admin only
```

不鼓励：

```text
以后再重新设计数据结构
以后再重新设计 trajectory
以后再重新设计 dataset
以后再重新设计 model registry
以后再补 tenant isolation
以后再补 lineage
以后再补 evaluation version
```

---

# 4. Existing Foundation

MAP 当前已经拥有 PostgreSQL/RLS、Redis、Kafka、Flink、MinIO、Nacos、LLM Gateway，以及 event-relay、audit-writer、risk-consumer 等基础设施。三期必须建立在现有体系上，而不是创建独立的第二套执行平台。

当前 Agent Runtime 已经具备 Multi-Agent、Handoff、Agents-as-Tools、Memory、Skill、Checkpoint、pause/resume 等能力。

现有 Run 执行链已经产生 Message、Memory、Artifact、Usage 和事件数据，因此 Phase 3 应重点解决这些数据如何进一步成为 Trajectory、Outcome、Eval、Dataset 与 Training Signal。

---

# 5. Mandatory Phase 3 Capabilities

以下能力全部属于 Phase 3 正式范围。

不得把其中关键能力简单推迟至下一期。

```text
01 Agent Trajectory Platform
02 Outcome Platform
03 Apache Doris Analytics Platform
04 Data Lake / Raw Data Layer
05 Dataset Factory
06 Evaluation Platform
07 Reward / Feedback Platform
08 Agent Optimization Platform
09 Experiment Platform
10 Prompt Optimization
11 Workflow Optimization
12 Model Routing Optimization
13 Tool Policy Optimization
14 Memory Optimization
15 RAG Optimization
16 Agent Policy Optimization
17 Synthetic Data Generation
18 Training Pipeline
19 SFT Pipeline
20 Preference Learning
21 Distillation
22 Reward Model
23 RL / Policy Learning Infrastructure
24 Model Registry
25 Model Evaluation
26 Model Deployment
27 Online / Offline Evaluation
28 Canary / A-B / Shadow
29 Drift Detection
30 Regression Detection
31 Data Governance
32 Dataset Lineage
33 Model Lineage
34 Agent Version Lineage
35 Cost Intelligence
36 Self-Improvement Governance
37 Human Feedback
38 Failure Mining
39 Hard Example Mining
40 Replay / Simulation
```

Claude 可以继续增加合理能力。

Phase 3 不以“功能数量少”为优化目标。

---

# 6. Target Architecture

```text
                         USERS
                           │
                           ▼
                    X Applications
                           │
                           ▼
                    Agent Runtime
                           │
             ┌─────────────┴─────────────┐
             │                           │
             ▼                           ▼
      Runtime Events                 Business Events
             │                           │
             └─────────────┬─────────────┘
                           ▼
                         Kafka
                           │
         ┌─────────────────┼──────────────────┐
         ▼                 ▼                  ▼
       Flink            Raw Lake          Event Archive
         │                 │
         ▼                 ▼
      Apache             MinIO/S3
       Doris               │
         │                 │
         └─────────┬───────┘
                   ▼
             Data Platform
                   │
      ┌────────────┼─────────────┐
      ▼            ▼             ▼
 Trajectory     Outcome        Dataset
      │            │             │
      └────────────┼─────────────┘
                   ▼
              Evaluation
                   │
        ┌──────────┼───────────┐
        ▼          ▼           ▼
      Reward    Analytics    Failure Mining
        │
        └──────────┬───────────┘
                   ▼
               Optimizer
                   │
       ┌───────────┼──────────────┐
       ▼           ▼              ▼
     Prompt     Workflow       Agent Policy
     Tools      Routing        Memory/RAG
       │           │              │
       └───────────┼──────────────┘
                   ▼
                Candidate
                   │
                   ▼
               Simulator
                   │
                   ▼
               Eval Gate
                   │
        ┌──────────┼──────────┐
        ▼          ▼          ▼
      Shadow     Canary       A/B
        │          │          │
        └──────────┼──────────┘
                   ▼
               Production
                   │
                   └──────────────↺


              Dataset Factory
                   │
                   ▼
          Training Dataset
                   │
        ┌──────────┼──────────────┐
        ▼          ▼              ▼
       SFT      Preference     Distillation
                  Learning
        │          │              │
        └──────────┼──────────────┘
                   ▼
              Reward Model
                   │
                   ▼
               RL / Policy
                   │
                   ▼
                Model
                   │
                   ▼
             Model Registry
                   │
                   ▼
               Model Eval
                   │
                   ▼
             Model Gateway
                   │
                   └──────────────↺
```

---

# 7. Data Architecture

三期明确引入：

# Apache Doris

Doris 是 Phase 3 Required Infrastructure。

但其职责严格定义为：

```text
OLAP
Analytics
Feature Aggregation
Agent Metrics
Trajectory Query
Outcome Analysis
Evaluation Analysis
Experiment Analysis
Training Data Discovery
```

不得承担：

```text
Order Transaction
Payment Source of Truth
Inventory Transaction
Tenant Identity
Agent Runtime State Machine
```

这些仍属于 PostgreSQL / Runtime Domain。

---

# 8. Three-Level Storage Architecture

建立：

```text
L1 Operational Data
PostgreSQL

L2 Raw / Historical Data
MinIO / S3 / Lake

L3 Analytical Data
Apache Doris
```

形成：

```text
PostgreSQL
    │
    ├── CDC
    │
    ▼
  Kafka
    │
    ├──────────→ Raw Data Lake
    │
    └──────────→ Flink
                    │
                    ▼
                  Doris
```

---

# 9. Doris Data Model

Claude 必须设计至少：

```text
dim_tenant
dim_user
dim_agent
dim_agent_version
dim_model
dim_model_version
dim_prompt_version
dim_workflow_version
dim_tool
dim_skill
dim_application
dim_experiment

fact_agent_runs
fact_trajectory_steps
fact_model_calls
fact_tool_calls
fact_retrievals
fact_handoffs
fact_outcomes
fact_evaluations
fact_rewards
fact_feedback
fact_experiments
fact_cost
fact_failures
fact_training_samples
```

必须分析：

```text
Duplicate Key
Unique Key
Aggregate Key
Partition Strategy
Distribution Strategy
Materialized View
Retention
Hot / Cold Data
Compaction
Tenant Query
Time Window Query
```

---

# 10. Trajectory Platform

Trajectory 不只是 Trace。

它是 Agent Learning 的核心资产。

```text
AgentTrajectory
│
├── Identity
├── Context
├── Intent
├── Agent Version
├── Model Version
├── Prompt Version
├── Workflow Version
├── Toolset Version
│
├── Step[]
│   ├── ThoughtState
│   ├── Plan
│   ├── ModelCall
│   ├── ToolCall
│   ├── ToolResult
│   ├── Retrieval
│   ├── Observation
│   ├── Handoff
│   ├── Critique
│   ├── Reflection
│   └── Replan
│
├── Result
├── Outcome
├── Cost
├── Latency
├── Safety
├── HumanAction
└── Evidence
```

注意：

不得要求永久存储 Provider 的私有 Chain-of-Thought。

Trajectory 应保存平台拥有并允许存储的：

```text
structured decision
plan
tool decision
state transition
observation
critic result
evidence
summary
```

---

# 11. Outcome Platform

必须支持：

```text
Immediate Outcome
Delayed Outcome
Business Outcome
Human Outcome
User Feedback
System Outcome
Safety Outcome
Financial Outcome
```

因为很多 Agent 任务并不能在 Run 完成时立即知道质量。

例如：

```text
客服回答
↓
3 天后用户是否再次投诉？

推荐商品
↓
用户是否最终购买？

Agent 自动补货
↓
14 天后是否缺货下降？

SEO Agent
↓
30 天后排名是否提高？
```

所以必须有：

```text
Outcome Resolver
Delayed Outcome Scheduler
Outcome Correlation
```

---

# 12. Evaluation Platform

必须同时建设：

```text
Deterministic Eval
Rule Eval
LLM Judge
Pairwise Judge
Human Eval
Business Eval
Safety Eval
Cost Eval
Latency Eval
Replay Eval
Simulation Eval
Regression Eval
Adversarial Eval
```

支持：

```text
EvalSuite
EvalVersion
EvalDataset
EvalCase
Evaluator
EvaluatorVersion
EvalRun
EvalResult
Evidence
Threshold
Gate
```

---

# 13. Reward Platform

Evaluation 和 Reward 分开。

```text
Evaluation
=
多个指标

Reward
=
优化算法使用的目标信号
```

例如：

```text
reward =
  correctness * 0.35
+ business_value * 0.25
+ user_satisfaction * 0.20
+ safety * 0.20
- normalized_cost_penalty
- latency_penalty
```

必须支持：

```text
Scalar Reward
Multi-objective Reward
Process Reward
Outcome Reward
Human Preference
Business Reward
Safety Penalty
Cost Penalty
```

---

# 14. Dataset Factory

三期必须正式建立 Dataset Factory。

```text
Raw Experience
      ↓
Filtering
      ↓
Privacy
      ↓
Dedup
      ↓
Quality
      ↓
Labeling
      ↓
Evaluation
      ↓
Dataset Version
```

支持 Dataset 类型：

```text
SFT Dataset
Preference Dataset
Tool-use Dataset
Planning Dataset
Agent Trajectory Dataset
Failure Dataset
Hard Example Dataset
Evaluation Dataset
Regression Dataset
Reward Dataset
RAG Dataset
Synthetic Dataset
Distillation Dataset
```

必须支持：

```text
Dataset Lineage
Dataset Version
Dataset Diff
Dataset Split
Dataset Quality Score
Dataset Policy
Dataset Retention
Dataset Export
```

---

# 15. Synthetic Data Platform

加入：

```text
Scenario Generator
Task Generator
Adversarial Generator
Failure Generator
User Simulator
Environment Simulator
Synthetic Trajectory
Synthetic Preference
```

但 Synthetic Data 必须明确标记：

```text
source=synthetic
generator_model
generator_version
generation_prompt
generation_time
quality_score
```

不得和真实 Production Data 无标记混用。

---

# 16. Optimization Platform

Self-Optimization 必须成为正式平台能力。

至少包括：

```text
Prompt Optimizer
Few-shot Optimizer
Workflow Optimizer
Tool Optimizer
Model Router Optimizer
Memory Optimizer
RAG Optimizer
Context Optimizer
Planning Optimizer
Agent Policy Optimizer
Cost Optimizer
Latency Optimizer
```

统一接口：

```text
OptimizationJob
    │
    ▼
OptimizationObjective
    │
    ▼
Search Space
    │
    ▼
Candidate[]
    │
    ▼
Evaluation
    │
    ▼
Ranking
```

---

# 17. Optimization Algorithms

Claude 应规划：

```text
Grid Search
Random Search
Bayesian Optimization
Bandit
Evolutionary Search
Population Based Search
LLM-generated Candidate
Gradient-free Prompt Search
Preference-based Optimization
```

未来允许扩展：

```text
RL
Multi-Agent Optimization
Meta-learning
```

---

# 18. Experiment Platform

必须建设统一实验系统：

```text
Experiment
├── Control
├── Variant
├── Cohort
├── Traffic Policy
├── Metric
├── Guardrail Metric
├── Stop Condition
└── Result
```

支持：

```text
Offline
Replay
Simulation
Shadow
Canary
A/B
Multi-Armed Bandit
Progressive Rollout
```

---

# 19. Training Platform

三期正式包含模型训练。

不是 Optional。

最低能力：

```text
TrainingJob
TrainingConfig
TrainingDataset
Checkpoint
Trainer
TrainingMetric
Artifact
ModelVersion
```

支持：

```text
SFT
Preference Optimization
Distillation
Reward Model Training
RL / Agent Policy Training
Tool-use Training
Planning Training
```

---

# 20. SFT

重点训练数据：

```text
high quality answer
correct tool call
correct plan
correct routing
successful trajectory
human corrected result
```

要求记录：

```text
base_model
dataset_version
training_config
seed
checkpoint
metrics
code_version
```

---

# 21. Preference Learning

支持生成：

```text
chosen
rejected
```

来源：

```text
Human Preference
Business Outcome
Eval Ranking
A/B Result
Successful vs Failed Trajectory
Expert Correction
```

具体算法通过 Adapter 层支持，不锁死某一个实现。

---

# 22. Distillation Platform

目标：

```text
Strong Expensive Model
        ↓
Generate / Label
        ↓
High Quality Dataset
        ↓
Smaller MAP Model
```

重点场景：

```text
Intent Classification
Tool Routing
Query Rewrite
RAG Ranking
Customer Support
Structured Extraction
Planning
Critic
```

---

# 23. Reward Model

正式建设 Reward Model Pipeline：

```text
Preference Data
      ↓
Reward Dataset
      ↓
Reward Model Training
      ↓
Reward Evaluation
      ↓
Reward Model Registry
```

Reward Model 必须版本化。

---

# 24. RL / Policy Learning

三期至少建立完整基础设施和一条可运行的受限路径。

可以针对：

```text
Tool Selection
Model Selection
Routing
Planning
Workflow Decision
```

而不是一开始尝试训练通用 Foundation Model。

---

# 25. Model Registry

建立：

```text
Model
ModelVersion
ModelArtifact
ModelCapability
ModelBenchmark
ModelCost
ModelProvider
ModelDeployment
```

同时管理：

```text
External Models
Open-weight Models
Fine-tuned Models
Distilled Models
Reward Models
Embedding Models
Rerank Models
Judge Models
```

---

# 26. Model Lineage

必须能够追踪：

```text
Production Output
      ↓
Model Version
      ↓
Training Run
      ↓
Dataset Version
      ↓
Samples
      ↓
Original Trajectory
```

反向也必须可查。

---

# 27. Agent Version Registry

Agent 本身也必须正式版本化：

```text
AgentVersion
├── Prompt
├── Workflow
├── Model Policy
├── Toolset
├── Skillset
├── Memory Policy
├── RAG Policy
├── Guardrails
├── Eval Result
└── Deployment State
```

---

# 28. Full Lineage

最终形成：

```text
User
 ↓
Run
 ↓
Trajectory
 ↓
Outcome
 ↓
Evaluation
 ↓
Dataset
 ↓
Training
 ↓
Model
 ↓
Agent Candidate
 ↓
Experiment
 ↓
Deployment
 ↓
Run
 ↺
```

任何一步都可以追踪前因后果。

---

# 29. Failure Intelligence

必须建立：

```text
Failure Taxonomy
Failure Cluster
Root Cause
Failure Signature
Regression Signature
Hard Example
```

自动发现：

```text
Prompt Failure
Tool Failure
Model Failure
RAG Failure
Memory Failure
Planning Failure
Workflow Failure
Timeout
Cost Explosion
Loop
Hallucination
Policy Failure
Business Failure
```

---

# 30. Self-Optimization Loop

三期正式实现：

```text
Observe
  ↓
Collect
  ↓
Evaluate
  ↓
Diagnose
  ↓
Generate Candidate
  ↓
Offline Eval
  ↓
Replay
  ↓
Simulation
  ↓
Safety Gate
  ↓
Shadow
  ↓
Canary
  ↓
A/B
  ↓
Promotion
  ↓
Observe
  ↺
```

---

# 31. Autonomous Optimization Levels

定义自优化级别：

```text
L0 Manual

L1 AI Suggestion

L2 AI Generate Candidate
   Human Approve

L3 AI Generate + Offline Eval
   Human Deploy

L4 AI Generate + Eval + Experiment
   Policy Auto Promote

L5 Closed-loop Optimization
   within protected boundaries
```

Phase 3 架构必须支持 L0-L5。

Production 是否启用 L4/L5 由 Policy 决定。

---

# 32. Protected Core

以下区域永远不能由 Self-Optimization 自动修改：

```text
Authentication
Authorization
Tenant Isolation
RLS
Secret Handling
Billing Ledger
Payment Integrity
Audit Integrity
Eval Gate
Promotion Policy
Safety Boundary
Root Policy
Training Data Access Policy
```

---

# 33. Data Governance

必须覆盖：

```text
PII Classification
Sensitive Data
Tenant Ownership
Retention
Deletion
Right to Forget
Training Consent
Data Masking
Data Export
Data Lineage
Dataset Approval
Cross-tenant prohibition
```

尤其：

> 某租户的 Agent 数据是否允许训练共享模型必须是明确 Policy，而不是默认行为。

---

# 34. Training Data Governance

每条训练 Sample 应可包含：

```text
sample_id
tenant_id
source
consent_scope
trajectory_id
dataset_id
privacy_class
redaction_version
label_source
quality_score
created_at
retention
```

---

# 35. Feature / Signal Platform

三期可以建设统一 Signal Layer：

```text
Agent Signals
Business Signals
User Signals
Risk Signals
Cost Signals
Quality Signals
```

支持：

```text
offline feature
online feature
window aggregate
historical feature
experiment feature
```

如果最终不需要独立 Feature Store，也必须通过 ADR 明确为什么。

---

# 36. Online Intelligence

实时链路：

```text
Agent Event
   ↓
Kafka
   ↓
Flink
   ↓
Realtime Metrics
   ↓
Routing / Risk / Optimization Signal
```

现有 Flink 已经承担实时窗口指标角色，三期应扩展而不是另造一套流计算平台。

---

# 37. Offline Intelligence

离线链路：

```text
Raw Lake
   ↓
Doris
   ↓
Analysis
   ↓
Dataset Factory
   ↓
Training / Eval
```

---

# 38. Observability

三期增加：

```text
Data Pipeline Observability
Dataset Observability
Eval Observability
Optimizer Observability
Training Observability
Model Observability
Experiment Observability
```

必须可以查询：

```text
为什么这个 Agent Version 上线？

使用了哪个 Dataset？

哪个 Eval 通过？

哪个 Experiment 证明它更好？

当前为什么回滚？
```

---

# 39. Drift Detection

加入：

```text
Input Drift
Task Drift
Outcome Drift
Reward Drift
Model Drift
Tool Drift
Retrieval Drift
Cost Drift
Latency Drift
```

发生 Drift：

```text
Detect
 ↓
Alert
 ↓
Eval
 ↓
Candidate / Retrain
```

---

# 40. Continuous Training

预留完整：

```text
Data Window
 ↓
Dataset Build
 ↓
Quality Gate
 ↓
Training
 ↓
Model Eval
 ↓
Shadow
 ↓
Canary
 ↓
Production
```

支持：

```text
manual
scheduled
threshold-triggered
drift-triggered
performance-triggered
```

---

# 41. Disaster / Rollback

所有智能系统对象必须版本化：

```text
Prompt
Workflow
Agent
Model
Dataset
Reward Model
Eval
Optimizer
Policy
```

支持：

```text
rollback
pin
freeze
disable
replay
reproduce
```

---

# 42. DDD Bounded Contexts

至少设计：

```text
Trajectory Context
Outcome Context
Evaluation Context
Reward Context
Dataset Context
Analytics Context
Optimization Context
Experiment Context
Training Context
Model Registry Context
Deployment Context
Governance Context
```

必要时 Claude 可以继续拆。

---

# 43. Capability Redundancy Policy

Phase 3 允许能力冗余。

例如同时存在：

```text
Offline Eval
Replay Eval
Simulation Eval
Online Eval

Rule Judge
LLM Judge
Human Judge
Business Judge

Raw Lake
Postgres
Doris
```

因为用途不同。

但是：

# 不允许 Authority Redundancy。

必须明确：

```text
Postgres
= Transaction Source of Truth

Raw Lake
= Immutable / historical source

Doris
= Analytical source

Dataset Registry
= Dataset metadata authority

Model Registry
= Model authority

Experiment Service
= Experiment authority
```

---

# 44. TDD Requirement

每个功能 Task 必须按照：

```text
RED
↓
GREEN
↓
REFACTOR
```

测试至少覆盖：

```text
Domain Unit Test
Application Test
Contract Test
Integration Test
Data Quality Test
Migration Test
Replay Test
Idempotency Test
Tenant Isolation Test
Failure Injection Test
Regression Test
Performance Test
```

Agent Intelligence 特殊增加：

```text
Eval Regression Test
Dataset Leakage Test
Training Reproducibility Test
Model Regression Test
Experiment Assignment Test
Reward Consistency Test
```

---

# 45. Phase 3 Suggested Batches

## 3A — Data Foundation

```text
Trajectory
Outcome
Event Schema
Raw Lake
Doris
CDC
Lineage
Data Governance
```

## 3B — Evaluation Intelligence

```text
Eval Platform
Reward
Failure Mining
Replay
Simulator
Benchmark
Human Feedback
```

## 3C — Optimization Platform

```text
Prompt
Workflow
Tool
Routing
Memory
RAG
Planning
Agent Policy
```

## 3D — Experiment Platform

```text
Shadow
Canary
A/B
Bandit
Promotion
Rollback
Drift
```

## 3E — Dataset & Training Platform

```text
Dataset Factory
Synthetic Data
SFT
Preference
Distillation
Reward Model
```

## 3F — Policy Learning

```text
RL
Process Reward
Tool Policy
Planning Policy
Routing Policy
```

## 3G — Continuous Intelligence

```text
Continuous Eval
Continuous Training
Continuous Optimization
Auto Candidate
Auto Experiment
Controlled Auto Promotion
```

## 3H — Hardening

```text
Scale
HA
Cost
Security
Governance
Disaster Recovery
Benchmark
Load
Chaos
```

---

# 46. Planning Granularity

Claude 生成 Phase 3 实施规划时，不要只输出：

```text
3A
3B
3C
```

必须继续拆：

```text
Epic
 ↓
Capability
 ↓
Bounded Context
 ↓
Aggregate
 ↓
Use Case
 ↓
Contract
 ↓
Schema
 ↓
Migration
 ↓
Task
 ↓
Test
```

---

# 47. Required Task Specification

每一个 Task：

```text
TASK-ID

Phase:
Batch:
Bounded Context:
Aggregate:

Goal:

Why:

Current State:

Target State:

Domain Rules:

Schema:

API:

Events:

Dependencies:

Backward Compatibility:

Migration:

Tests First:

Failure Cases:

Performance Requirement:

Security:

Tenant Isolation:

Observability:

Metrics:

Feature Flag:

Rollback:

Acceptance Criteria:

Definition of Done:
```

---

# 48. Claude Must Perform Gap Analysis

Claude 必须扫描：

```text
README.md
docs/phase1/
docs/phase2/
backend/
agent/
services/
webfront/
docker-compose.yml
migrations
tests
```

然后建立：

```text
Existing
Partial
Missing
Conflicting
Deprecated
Planned
```

矩阵。

不能因为文档写了某能力，就默认代码已经实现。

不能因为代码存在某模块，就默认它已经达到生产级。

---

# 49. Architecture Decision Records

至少需要 ADR：

```text
ADR Doris Architecture
ADR Doris Table Model
ADR CDC
ADR Raw Lake
ADR Trajectory Schema
ADR Outcome Model
ADR Dataset Storage
ADR Dataset Versioning
ADR Evaluation Runtime
ADR Reward Architecture
ADR Feature Store
ADR Optimization Search
ADR Experiment Assignment
ADR Training Runtime
ADR GPU Scheduling
ADR Checkpoint Storage
ADR Model Registry
ADR Model Serving
ADR Continuous Training
ADR Tenant Training Policy
ADR Data Retention
ADR Lineage
```

---

# 50. Phase 3 Definition of Done

三期不是做到：

```text
Doris 跑起来了
训练了一个模型
Agent 能改 Prompt
```

就结束。

真正 DoD：

```text
Agent executes
      ↓
Trajectory captured
      ↓
Outcome correlated
      ↓
Doris / Lake available
      ↓
Evaluation generated
      ↓
Reward calculated
      ↓
Failure identified
      ↓
Dataset generated
      ↓
Optimizer creates candidate
      ↓
Candidate evaluated
      ↓
Experiment validates
      ↓
Production promoted
      ↓
New production data
      ↺
```

并且另一条：

```text
Trajectory
   ↓
Dataset Factory
   ↓
SFT / Preference / Distillation / Reward / RL
   ↓
Model Registry
   ↓
Model Eval
   ↓
Deployment
   ↓
Agent Runtime
   ↓
Trajectory
   ↺
```

两条闭环都必须在 Phase 3 架构中成立。

---

# 51. Final Design Principle

三期宁可：

```text
能力先完整
高级功能先关闭
```

也不要：

```text
核心 Contract 先做残缺
以后重新迁移整个数据平台
```

所以 Claude 在设计时需要问：

> “如果 MAP 未来达到亿级 Agent Trajectory、多 X Application、多租户、多模型、自训练、自优化，这个 Contract 是否仍然成立？”

如果答案是否定的，应当在 Phase 3 就解决。

---

# 52. Instruction to Claude

先分析仓库，不立即编码。

执行顺序：

```text
Repository Audit
      ↓
Phase 1/2 Architecture Reconstruction
      ↓
Gap Analysis
      ↓
Ubiquitous Language
      ↓
DDD Context Map
      ↓
Data Architecture
      ↓
Doris Architecture
      ↓
Learning Architecture
      ↓
Self-Optimization Architecture
      ↓
Training Architecture
      ↓
ADR
      ↓
TDD Matrix
      ↓
Dependency Graph
      ↓
Detailed Phase 3 Plan
      ↓
Architecture Review
      ↓
Implementation
```

最终产出必须足够详细，使后续 Coding Agent 可以在不重新发明架构的情况下逐 Batch 实施。