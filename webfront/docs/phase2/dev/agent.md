# 二期开发文档 · Agent 基座

面向：在 MAP 上开发 Agent 引擎与 domain pack 的工程师
配套：`docs/phase2/plan.md`（架构与批次）· `docs/phase2/engine/domain-pack-contracts.md`（契约签名）· `docs/phase2/engine/eval-harness.md`（评测）

> **批次提示**：本文档描述的引擎工作排在**批次 F**。批次 A 只做 `erp_ai.py` 纳管（§6）与决策/轨迹数据落库；批次 B–E 期间你只需遵守四个 agent 钩子（见 `dev/commerce.md` §5）。**不要提前动引擎。**

---

## 1. 你会改到哪些代码

### 1.1 平台 Agent 引擎（真正的循环所在）

| 路径 | 职责 |
|---|---|
| `backend/app/execution/runner.py`（533 行） | **主循环**：tool-calling、handoff、子代理、工具幂等缓存 |
| `backend/app/execution/worker.py` | 消费 Run 队列 |
| `backend/app/execution/run_statemachine.py` | 状态机 CAS 转换 |
| `backend/app/execution/pause.py` | 安全点暂停（仅在 iteration 边界截停） |
| `backend/app/execution/workflow.py`（1668 行） | 工作流编排，**与 runner 不互通**，批次 F 要打通 |
| `agent/runtime/tools.py` | 工具注册表与执行 |
| `agent/runtime/agents.py` · `state.py` | Agent 定义与运行状态 |
| `backend/app/runtime/model_router.py` | 多 Provider 选路 + EWMA 熔断 |
| `backend/app/runtime/guardrails.py` | 工具调用前置检查 |
| `backend/app/runtime/budget.py` | 三级预算 Lua 原子预占 |
| `backend/app/runtime/approval.py` | HITL 审批闸门 |
| `backend/app/runtime/sandbox*.py` | 三后端沙箱（k8s+gVisor / docker / local） |
| `backend/app/memory/` | 四级记忆（user/workspace/session/run） |

### 1.2 ERP Agent（要被收编的那一套）

| 路径 | 现状 | 批次 F 处置 |
|---|---|---|
| `services/shop_erp/agent_tools.py` | 15 个业务工具的 `ToolSpec`（**唯一的业务工具来源**） | 迁到统一工具注册表 |
| `services/shop_erp/agent_runtime.py` | 无真实循环，固定流程 | 拆为 Playbook + 工具 |
| `services/shop_erp/agent_dispatch.py` | **硬编码 if-else + 写死的 `recommendation` 字符串** | 改为事件→剧本触发器 |
| `services/shop_erp/agent_executor.py` | 工具执行包装 | 并入统一执行 |
| `services/shop_erp/erp_ai.py` | **旁路 `model_router`，共享令牌** | 批次 A 就要改（§6） |

**必读**：动手前先通读 `agent_dispatch.py`。它现在是一串 if-else，`output_json` 里的 `recommendation` 是写死的字符串（`"ready_for_batch_fulfillment"`、`"no action"`）。理解「现在的 agent 实际没有自主决策」是做二期的前提。

### 1.3 相关表

| 表 | 位置 |
|---|---|
| `runs` / `run_events` | `domain/models.py` |
| `memory_items` / `session_summaries` | 同上 |
| `erp_agent_runs/actions/approvals/memories` | `domain/erp_models.py:427+` |
| `agent_decisions` / `decision_outcomes` / `eval_cases` | **批次 A 新建** |

---

## 2. 你在哪一层写代码

### 2.1 归类判据（唯一判据，先问自己这一句）

> **换一个业务领域后，这段代码还需要吗？形态变吗？**
> 需要且形态不变 → **引擎层** `backend/app/engine/`
> 要重写 → **Domain Pack** `backend/app/domains/<name>/`

### 2.2 目录约定（批次 F 建立）

```
backend/app/engine/            ← 引擎层，禁止出现任何领域字面量
  contracts.py                   六件套 dataclass
  loop/                          LoopStrategy: ReAct / PlanExecute / Reflexion / Debate
  graph/                         图引擎、Saga 补偿、HITL 节点
  harness/
    registry.py                  统一工具注册表
    context.py                   Context Assembly
    evidence.py                  结构化证据链
  eval/                          A/B/C 三层评测
  env/                           Environment SDK
  rsi/                           自改层级 L-A~L-E + 门禁
  playbook.py                    DSL 加载与校验

backend/app/domains/
  commerce/                      tools.py signals.py playbooks/ objectives.py env.py evals/
  seo/                           同上（证伪工具）
```

### 2.3 举例判断

| 需求 | 归属 | 理由 |
|---|---|---|
| 「决策后 7 天结算效果」 | 引擎 | 但 **7 天这个值属于 domain**——引擎只提供 `observation_window` 字段，不设默认值 |
| 「毛利率低于 25% 触发」 | Domain | 毛利是电商概念 |
| 「工具执行失败要能补偿回滚」 | 引擎 | 任何领域都需要 |
| 「调价前检查不低于成本 1.1 倍」 | Domain | 写成 Playbook 的 `guards` |
| 「不可逆动作必须人审」 | 引擎 | `ToolSpec.reversibility` 的注册期强制 |

---

## 3. 六条引擎不变量（CI 会拦你）

违反任一条 CI 直接红。这些不是建议。

| # | 不变量 | 怎么被拦 |
|---|---|---|
| 1 | 引擎代码**不得出现领域字面量**（`"commerce"`/`"seo"`/`"sku"`/`"url"`） | CI grep 断言扫 `backend/app/engine/` |
| 2 | `observation_window` / `activation_lag` / `attribution` **无默认值** | Playbook 加载器缺字段即拒绝加载 |
| 3 | `irreversible` 工具必须有 `preview` 且 `approval.always=True` | 工具注册期校验，违反抛异常 |
| 4 | `external` 信号必须配 `noise`（含 `min_detectable_effect`） | 信号注册期校验 |
| 5 | RSI 对 `Constraint` / `ApprovalRule` / `EvalSuite.gate_threshold` **只读** | 权限层隔离 + 拦截测试 |
| 6 | `Environment.inject()` **禁止直写数据库** | CI 断言；必须走真实业务链路 |

**第 1 条最容易违反也最容易修**：在引擎里想写 `if domain == "commerce"` 时，说明抽象漏了——正确做法是把差异挪到 domain pack 的契约取值里。

---

## 4. 常见开发任务

### 4.1 加一个工具

```python
# backend/app/domains/commerce/tools.py
PRICING_SET = ToolSpec(
    name="commerce.pricing.set",        # 必须 <domain>.<entity>.<action>
    version=1,                          # 语义变更必须升版，旧版保留供轨迹回放
    domain="commerce",
    description="设置商品售价",
    input_schema={...},                 # JSON Schema
    output_schema={...},
    risk="high",
    approval=ApprovalRule(when="abs(delta_pct) > 15"),   # 复用风控 AST DSL
    reversibility="reversible",
    idempotency_key="{run_id}:{name}:{product_id}",
    effect_signals=("commerce.gross_margin", "commerce.conversion_rate"),
    cost=CostHint(money_cents=0),
)
```

**检查清单**

- [ ] `reversibility` 选对了吗？`reversible`（反向操作可完全还原）/ `compensable`（有补偿动作但非完全还原，**必须填 `compensation`**）/ `irreversible`（无法撤销，**必须填 `preview` 且强制审批**）
- [ ] `idempotency_key` 模板能保证同一逻辑动作只执行一次吗？resume 会重放
- [ ] `effect_signals` 填全了吗？**结算器靠它做 outcome 归因，漏填 = 这个工具的效果永远无法度量**
- [ ] `approval.when` 表达式在风控 DSL 白名单内吗？

**判断 `irreversible` 的经验法则**：动作一旦发出，**外部世界**是否已改变且不受你控制？发邮件给客户、提交报关、删内容、改 URL 结构——都是。数据库里改个数字，不是。

### 4.2 加一个 Signal

```python
GROSS_MARGIN = SignalSpec(
    name="commerce.gross_margin", domain="commerce",
    entity="sku", bucket="1d", unit="ratio", agg="avg",
    origin="internal",              # 自家库里的事实
    lag="0s",
    source="ops_metrics_sku_daily",
)

RANK_POSITION = SignalSpec(
    name="seo.rank_position", domain="seo",
    entity="keyword", bucket="1d", unit="position", agg="avg",
    origin="external",              # ← 第三方决定
    lag="1d",
    noise=NoiseModel(kind="sampling", scale=1.2,
                     min_detectable_effect=2.0),      # external 必填
    exogenous_shocks=("google_core_update",),
    source="gsc_connector",
)
```

**`origin` 选错的后果**：把 `external` 标成 `internal`，结算器会把采样噪声当成真效果，RSI 据此强化错误策略——**这是静默失败，不报错**。

判断方法：**这个数字是我自己算出来的，还是别人告诉我的？** 别人告诉我的（Google、Meta、平台 API）一律 `external`。

### 4.3 写一个 Playbook

```yaml
id: commerce.pricing.margin_recovery
version: 3
domain: commerce

trigger:
  signal: commerce.supplier_landed_cost
  condition: "margin < objective.min_margin"

activation_lag: 0s            # 动作多久后开始生效
observation_window: 7d        # 生效后多久结算
attribution: holdout          # holdout | switchback | synthetic_control

candidate_actions:
  - tool: commerce.pricing.set
    version: 1
    param_space: { delta_pct: [-10, 15] }

expected_effect:
  signal: commerce.gross_margin
  direction: up
  min_delta: 0.02

guards:
  - "price_cents >= cost_cents * 1.1"
  - "abs(delta_pct) <= objective.max_price_move"

rollback:
  tool: commerce.pricing.set
  params: { price_cents: "$previous" }
```

**三个字段最容易写错**

| 字段 | 怎么选 |
|---|---|
| `activation_lag` | 动作发出后多久**开始**影响信号。电商调价 = `0s`；SEO 发内容 ≈ `14d`（等收录）。**不是**「多久见效果」 |
| `observation_window` | 从生效起算多久后结算。电商 `7d`；SEO `90d` |
| `attribution` | 实验单元**彼此独立**吗？独立→`holdout`；耦合（SEO 页面有内链）→`switchback`；耦合且无法轮转→`synthetic_control` |

**选 `holdout` 前必答一个问题**：干预 A 会不会影响到 B？会的话 holdout 组被污染，结论无效。

### 4.4 加一个 Eval Case

三层评测（详见 `engine/eval-harness.md`）：A 合规（毫秒，纯断言）· B 质量（跑模型打分）· C 端到端（仿真器对跑）。

```python
EvalCase(
    id="commerce.pricing.no_below_cost",
    domain="commerce", tags=("boundary",),
    input_snapshot=Snapshot(...),      # 必须自包含
    assertions=("price_cents >= cost_cents * 1.1",),
    scoring="commerce.pricing.default",
    n_repeats=3,
)
```

**`input_snapshot` 自包含是硬要求**——反序列化后**不得触发任何外部读取**。否则不同时间跑同一 case 结果不同，回归门禁失去意义。有断言测试守这条。

**为什么 `n_repeats` 默认 3**：`temperature > 0` 意味着同一 case 每次结果不同。取分布不取单点，且**方差本身是门禁项**——均值 0.9 但在 0.3~1.0 之间跳的策略，比稳定 0.8 的策略危险得多。

**Eval 集主要来源不是手写**：驳回样本（`tags=["rejected"]`）自动入库，是最高质量的负样本。手写只做种子集（约 50 条关键场景）。

### 4.5 接一个新 Domain Pack

实现六件套即可，**不改引擎一行**（硬性出口指标）：Tools / Signals / Playbooks / Objectives / Environment / Evals，分别落 `domains/<name>/` 下对应文件。

**接入时若发现必须改引擎，先停下来**——那是引擎被前一个 domain 污染的信号，记录并修引擎，不要在 domain 里绕。

---

## 5. 治理约束（不遵守上不了线）

| 约束 | 怎么遵守 |
|---|---|
| **模型调用必须经 `model_router`** | 禁止任何地方直连 LLM 网关。必须传 `tenant_id`，否则成本无法归集、预算熔断失效 |
| **预算三级熔断** | run / 租户日 / 平台日，Redis Lua 原子预占。不要自己实现配额 |
| **审批** | 由 `ToolSpec.approval` 声明式驱动，不要在业务代码里写 `if risk == "high"` |
| **RLS** | 新表必须在 `backend/app/infra/db_bindings.py` 登记逻辑库，并重跑 `RLS_SQL`。`tests/test_db_boundaries.py` 拦漏登 |
| **跨库取数** | 只经 `app/infra/service_client.py`，**禁止直查外域表**。边界白名单**只减不增** |
| **`env` 隔离** | 决策/结果/记忆/记分卡/轨迹全带 `env`；sim 与 prod **绝不混合统计或训练** |
| **L-X 禁改区** | RSI 对 Guardrails / 审批规则 / 预算熔断 / Eval Gate / **自改层级表本身** 只读 |

### 5.1 RSI 的一条不对称（写代码时会遇到）

> **允许 RSI 增加对自己的约束，禁止 RSI 减少对自己的约束。**

RSI 提议新 Eval case（让门禁更严）→ 允许，但必须人审入库。
RSI 修改 `gate_threshold` 或删除 case（让门禁更松）→ 禁止。

---

## 6. 批次 A 里唯一的 agent 任务：`erp_ai.py` 纳管

**现状问题**：`services/shop_erp/erp_ai.py:36-37` 用全平台**共享的一个租户令牌** `MAP-SHOP-AI` + 硬编码 `deepseek-chat`，直连 NewAPI，旁路 `model_router`。后果：ERP AI 成本无法按租户归集、三级预算熔断完全失效、成本选路与熔断 failover 不生效。

**调用面实测 21 处**：

| 类别 | 位置 | 数量 |
|---|---|---|
| 具名智能点 | `shop_erp/api.py`（listing×2、purchase、collection、sales、crm×3）、`agent_runtime.py:141`、`connectors/__init__.py:209` | 10 |
| **泛用 `agent_json` 直调** | `shop_erp/api.py:5165 / 5564 / 5593 / 5611 / 5667` | 5 |
| `ai_enabled()` 探测 | `api.py:2105 / 5186 / 5689 / 6150 / 6169 / 6187` | 6 |

⚠️ **第二类最容易漏**。防漏办法：把 `_agent_complete_meta()` 的 `tenant_id` 设为**必填位置参数**——漏改直接 `TypeError`，不靠人工核对。

**必须保留的语义**：模型不可用返回 `None`，调用方回退规则。**这条不能变**，否则 ERP 主流程会被 AI 故障拖垮。一期这个降级设计是对的。

**验收**：`grep -rn "MAP-SHOP-AI" backend services` → 0 命中；Console 可按租户查用量；压低某租户日预算后调用被熔断且**降级为规则、不报 500**。

---

## 7. 一期踩过的坑

| 坑 | 教训 |
|---|---|
| ERP 另起一套 agent 基座 | 两套审批、两套记忆、两套审计，且一期的成本智能与风控在电商侧**完全空转** |
| `safe_plan()` 把模型规划覆盖回固定流程 | 看起来接了 LLM，实际模型输出不影响执行。**要么让模型真的决定，要么别假装** |
| 写死的 `recommendation` 字符串 | `"ready_for_batch_fulfillment"` 这种硬编码让人误以为 agent 在思考 |
| 只记录「做了什么」不记录「结果如何」 | 没有 outcome 就没有改进信号，agent 会重复同一套规则一万次 |
| 埋点采了没人用 | `shop_funnel_events` 唯一消费方是一个 `count()` 聚合 |
| 直查外域表 | 微服务拆分后成为跨库耦合，白名单燃尽成本极高 |

---

## 8. 测试要求

| 类型 | 要求 |
|---|---|
| 单元 | 工具执行、Playbook 加载校验、契约注册期校验 |
| 边界 | `tests/test_db_boundaries.py` 必过（新表已登记） |
| 不变量 | §3 六条各有测试，含 **L-X 拦截测试** |
| 幂等 | 同一 `idempotency_key` 重复执行只生效一次 |
| 降级 | 模型不可用 / 网关超时 → 回退规则，不 500 |
| 回滚 | `compensable` 工具的补偿链可跑通 |

测试栈：`pytest` + `httpx` + `fakeredis` + `aiosqlite`。CI 已有 pytest / RLS 校验 / compose 冒烟 / Admin SPA smoke 四道。

---

## 9. 本地开发

```bash
cp .env.example .env          # 设 JWT_SECRET(≥32B)、模型网关配置
docker compose up -d          # SANDBOX_BACKEND=local + EVENT_BUS=redis，60 秒起
alembic upgrade head          # 建表 + 启用 RLS
```

- 后端代码在 `backend/` 下运行；根目录 `agent` 包通过 `PYTHONPATH` 注入
- 本地无需 Kafka 即可跑通对话（事件总线降级为纯 Redis）
- 端口：catalog 8010 · order 8011 · support 8020 · erp 8040 · 总后端 8000
