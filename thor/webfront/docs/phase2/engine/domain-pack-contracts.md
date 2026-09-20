# Domain Pack 六件套契约（v1 · 签名冻结候选）

日期：2026-08-11
状态：**双域校验完成，待评审冻结**
上游：`docs/phase2/plan.md` §1.2 / §1.3
下游实现：`backend/app/engine/contracts.py`（待建）

**这份契约的唯一验收标准**

> 接入第二个 domain 时，**引擎代码改动 = 0 行**。

因此本契约在定稿阶段就用两个领域对照设计：**跨境电商**（第一个 X 应用）与**内容/SEO 代运营**（证伪工具）。下文每处标 🔬 的设计，都是被 SEO 域打出来的洞——若只按电商设计，这些字段不会存在，四个月后返工。

---

## 0. 双域冲突清单与消解（本次纸面映射的核心产出）

| # | 冲突 | 电商 | 内容/SEO | 消解方式 | 落在哪个契约 |
|---|---|---|---|---|---|
| C1 | **观测窗口** | 7 天见效 | 4–12 周 | 引擎**不设默认值**，`observation_window` 由 playbook 声明 | Playbook |
| C2 | **动作生效延迟** 🔬 | 调价立即生效 | 发内容后需 1–4 周收录才开始起作用 | 新增 `activation_lag`，与 `observation_window` **分离** | Playbook |
| C3 | **可逆性** | 几乎都可逆 | 改 URL / 删内容不可逆（外链与收录没了） | Tools 加 `reversibility` **三态**；`irreversible` 强制审批 + 强制 preview | Tool |
| C4 | **信号归属** | GMV 是自家库里的事实 | 排名由 Google 决定，有算法更新等外生冲击 | Signals 加 `origin` / `lag` / `noise` / `exogenous_shock` | Signal |
| C5 | **约束类型** | 价格下限（数值边界） | GSC API 配额、内容生产预算（配额） | Constraint 从「边界」扩为**四型**：bound / quota / allowlist / forbidden | Objective |
| C6 | **实验单元独立性** | SKU 之间基本独立，可分流 | **页面之间有内链，holdout 互相污染** | 引擎**不假设单元独立**；playbook 声明 `attribution` 方法，实验框架按方法分派 | Playbook |

**C2 是纸面推演里新发现的**，v4 规划中未列出。若不把「动作何时生效」与「何时结算」分开，SEO 的结算会把「还没生效」误判为「没效果」，RSI 会据此学到完全错误的策略——这是一个会静默污染自改进信号的缺陷。

**C6 是最难也最有价值的一个。** 它证伪了实验框架里一条从未被写出来的隐含前提：*实验单元彼此独立*。这条在电商里成立，在 SEO 里不成立。修法见 §3.3。

---

## 1. Tools 契约

### 1.1 现状与差距

平台侧 `agent/runtime/tools.py` 的 `Tool(name, schema, handler, high_risk)`，ERP 侧 `agent_tools.py` 的 `ToolSpec(name, risk, requires_approval, description)` —— 两套元数据、两套审批、两套审计。统一后的契约需覆盖两者，并补齐可逆性、幂等、配额、效果域。

### 1.2 签名

```python
Reversibility = Literal["reversible", "compensable", "irreversible"]
RiskLevel     = Literal["low", "medium", "high", "critical"]

@dataclass(frozen=True)
class ToolSpec:
    name: str                      # 命名空间化：<domain>.<entity>.<action>
    version: int                   # 契约变更即升版，旧版保留供回放
    domain: str                    # "commerce" | "seo" | ...
    description: str
    input_schema: dict             # JSON Schema
    output_schema: dict            # JSON Schema

    risk: RiskLevel
    approval: "ApprovalRule"       # 声明式，非 bool —— 见 1.3(a)
    reversibility: Reversibility   # 🔬 C3
    compensation: "Compensation | None" = None   # 仅 compensable 必填
    preview: str | None = None     # irreversible 必填：产出「将要发生什么」的只读工具名

    idempotency_key: str           # 模板，如 "{run_id}:{name}:{product_id}"
    effect_signals: tuple[str, ...] = ()   # 影响哪些 signal —— outcome 归因用
    cost: "CostHint | None" = None         # 🔬 C5：金钱 / API 配额 / 时延
```

### 1.3 三处关键设计

**(a) `approval` 是规则不是布尔** —— 一期的 `requires_approval: bool` 表达不了「金额 > $500 才需审批」。

```python
@dataclass(frozen=True)
class ApprovalRule:
    always: bool = False
    when: str | None = None        # 复用一期风控 AST 白名单 DSL，如 "amount_cents > 50000"
    approver_role: str = "tenant_admin"
```

复用一期已有的风控表达式引擎（AST 白名单 + Redis pub/sub 热更新），不新造语法。

**(b) `reversibility` 三态及其强制约束** 🔬

| 态 | 含义 | 引擎强制 |
|---|---|---|
| `reversible` | 反向操作可完全还原（调价、上下架） | 无 |
| `compensable` | 有补偿动作但非完全还原（发货→退货） | 必须填 `compensation` |
| `irreversible` | 无法撤销（删内容、改 URL、发邮件给客户、提交报关） | **`approval.always=True`** 且**必须填 `preview`** |

引擎在工具注册时校验这三条，违反直接拒绝注册。这把「不可逆动作必须人看过」从流程约定变成类型约束。

**(c) `cost` 表达三种成本** 🔬 —— SEO 的 GSC API 有日配额，电商的采购动作有金钱成本，两者都要能进 Objective 的约束检查。

```python
@dataclass(frozen=True)
class CostHint:
    money_cents: int = 0
    quota: dict[str, int] = field(default_factory=dict)  # {"gsc_api_calls": 1}
    latency_ms_p50: int = 0
```

### 1.4 两域样例

| | 电商 | 内容/SEO |
|---|---|---|
| 低风险 | `commerce.inventory.get_available`（reversible，无审批） | `seo.keyword.research`（reversible，`cost.quota={"serp_api":1}`） |
| 中风险 | `commerce.pricing.calculate` | `seo.meta.rewrite`（reversible） |
| 高风险 | `commerce.listing.publish`（compensable → `commerce.listing.unpublish`） | `seo.content.publish`（compensable → `seo.content.unpublish`） |
| **不可逆** | `commerce.order.ship`、`commerce.customs.declare` | **`seo.url.restructure`**、**`seo.content.delete`** |

`seo.url.restructure` 是最好的契约压力测试：它 irreversible、影响多个 signal、生效延迟数周、且会污染同站其他页面的实验——四个洞它一个人占了三个。

---

## 2. Signals 契约

### 2.1 签名

```python
Origin = Literal["internal", "external"]
Agg    = Literal["sum", "avg", "last", "max", "min"]

@dataclass(frozen=True)
class SignalSpec:
    name: str                      # "commerce.gross_margin" | "seo.rank_position"
    domain: str
    entity: str                    # 粒度主体："sku" | "url" | "keyword" | "tenant"
    bucket: str                    # 时间粒度："1d" | "1h"
    unit: str                      # "cents" | "ratio" | "position" | "count"
    agg: Agg

    origin: Origin                 # 🔬 C4
    lag: str = "0s"                # 🔬 数据延迟："0s"(GMV) | "1d"(排名) | "2d"(GSC)
    noise: "NoiseModel | None" = None       # 🔬 external 必填
    exogenous_shocks: tuple[str, ...] = ()  # 🔬 如 ("google_core_update",)

    source: str                    # 物化来源：ops_metrics 视图名 / 外部连接器名
```

### 2.2 为什么 `origin` 必须是一等字段 🔬

电商的 GMV 是自家数据库里的**事实**：无延迟、无噪声、可控、归因清晰。
SEO 的排名是 Google 的**观测**：T+1 延迟、有采样噪声、不可控、且会被算法更新整体平移。

若引擎把两者当同一种东西，会犯两个错：

1. **把噪声当效果**：排名从 8 名到 7 名可能只是采样波动，agent 误判剧本有效，RSI 据此强化错误策略。
2. **把外生冲击当自己的功劳/过错**：Google 核心更新那周所有页面排名齐跌，agent 会归因到自己上周的动作。

`noise` 与 `exogenous_shocks` 就是给结算器的信息：

```python
@dataclass(frozen=True)
class NoiseModel:
    kind: Literal["gaussian", "sampling"]
    scale: float                   # 标准差或采样误差幅度
    min_detectable_effect: float   # 低于此幅度的变化不得判定为「有效果」
```

`min_detectable_effect` 是硬闸：结算器对 external 信号，实际 Δ 小于 MDE 一律记 `inconclusive`，**不计入 RSI 训练信号**。宁可丢样本，不可喂噪声。

`exogenous_shocks` 命中的时间窗，窗内所有 outcome 标记 `confounded`，同样不进 RSI。

---

## 3. Playbooks 契约

### 3.1 签名（两域同构）

```yaml
id: commerce.pricing.margin_recovery
version: 3
domain: commerce

trigger:
  signal: commerce.supplier_landed_cost
  condition: "margin < objective.min_margin"      # 复用风控 AST DSL

activation_lag: 0s          # 🔬 C2：动作多久后开始生效
observation_window: 7d      # 🔬 C1：从生效起算多久后结算
attribution: holdout        # 🔬 C6：见 3.3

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

SEO 域的同一结构：

```yaml
id: seo.content.decay_refresh
version: 1
domain: seo

trigger:
  signal: seo.organic_clicks
  condition: "trailing_28d_change < -0.25"

activation_lag: 14d         # 🔬 发布后约两周才被重新抓取收录
observation_window: 90d     # 🔬 排名爬升是季度级的
attribution: switchback     # 🔬 页面内链耦合，不能用 holdout

candidate_actions:
  - tool: seo.content.brief
  - tool: seo.content.draft
  - tool: seo.content.publish

expected_effect:
  signal: seo.organic_clicks
  direction: up
  min_delta: 0.15

guards:
  - "url_path in objective.allowed_paths"
  - "monthly_content_spend <= objective.quota.content_budget"

rollback:
  tool: seo.content.restore_version
```

**两份 YAML 结构完全一致，只有取值不同 —— 这就是契约通用的证据。**

### 3.2 `activation_lag` 与 `observation_window` 为什么必须分开 🔬

结算时间 = `action_at + activation_lag + observation_window`。

若合并成一个字段，SEO 剧本只能二选一：设 `90d` 则前 14 天的「未生效期」被算进效果窗口，稀释信号；设 `104d` 则无法区分「生效慢」与「效果慢」，RSI 学不到「该早点发」这类结论。

电商侧 `activation_lag=0s`，此字段退化为无害常量——这正是好契约的样子：**为复杂域保留表达力，对简单域零负担**。

### 3.3 `attribution` 三方法 —— C6 的消解 🔬

实验框架**不再假设单元独立**。playbook 声明用哪种归因方法，框架按方法分派：

| 方法 | 适用 | 机制 | 代价 |
|---|---|---|---|
| `holdout` | 单元独立（电商 SKU） | 固定 10% 单元永不干预，作反事实基线 | 损失该 10% 的收益 |
| `switchback` | **单元耦合**（SEO 页面内链） | 同一单元集在时间上轮转开/关，用时间对照代替单元对照 | 需更长周期；受季节性干扰 |
| `synthetic_control` | 单元耦合且无法轮转 | 用未干预单元的加权组合合成反事实 | 需足够多对照单元；假设更强 |

引擎侧只需保证：`DecisionOutcome` 记录 `attribution_method` 与 `baseline_value` 的来源，结算器按方法路由。**这是被 SEO 逼出来的抽象，但它同时让电商侧多了两个可选工具**——比如新品定价没有可比 SKU 时，switchback 比 holdout 更合适。

---

## 4. Objectives 契约

```python
ConstraintType = Literal["bound", "quota", "allowlist", "forbidden"]

@dataclass(frozen=True)
class Constraint:
    type: ConstraintType
    expr: str                      # 风控 AST DSL
    # bound:     "price_cents >= cost_cents * 1.1"
    # quota:     "gsc_api_calls <= 2000 per 1d"        🔬 C5
    # allowlist: "sku in ['A','B']" / "url_path startswith '/blog/'"
    # forbidden: "field != 'brand_name'"

@dataclass(frozen=True)
class Objective:
    id: str
    domain: str
    tenant_id: str
    kpis: tuple["Kpi", ...]                 # {signal, target, direction, deadline}
    constraints: tuple[Constraint, ...]
    autonomy: Literal["L0", "L1", "L2", "L3"]
    budget_token_usd_daily: int
    budget_action_cost_daily: int           # 工具 CostHint.money_cents 之和的上限
```

`quota` 型约束是 SEO 逼出来的第四种类型 🔬。电商侧同样受益：「每日最多改 20 个 SKU 的价格」用 quota 表达，比用 bound 硬凑自然得多——这类**频次型护栏**恰恰是防止 agent 大面积误操作的关键。

---

## 5. Environment 契约（Environment SDK）

```python
class Environment(Protocol):
    def reset(self, scenario: str, seed: int) -> None: ...
    def clock(self) -> "VirtualClock": ...                     # 时间加速，加速比由 domain 定
    def inject(self, event: dict) -> None: ...                 # 经真实链路注入，不直接写库
    def perturb(self, params: dict[str, float]) -> None: ...   # ±50% 扰动
    def observe(self) -> dict[str, float]: ...                 # 返回 SignalSpec 定义的信号
    def replay(self, trace_id: str) -> None: ...
```

两域实现差异全落在实现体内，接口不变：

| | 店铺仿真器 | SEO 仿真器 |
|---|---|---|
| 加速比 | 90 天 / 数分钟 | **两年 / 数分钟**（因 `observation_window=90d`） |
| 需求模型 | 价格弹性、季节性、渠道分布、漏斗流失 | 排名响应模型（内容质量→排名）、收录延迟、点击率曲线 |
| 外生冲击 | 汇率剧变、供应商涨价、支付故障 | **Google 核心更新**（全站排名平移） |
| 扰动参数 | 弹性系数、转化率、退货率 | 排名响应斜率、收录延迟、CTR 曲线陡度 |

> **硬约束（写进 CI 断言）**：`inject()` 必须走真实业务链路，禁止直写数据库。这条一旦破例，仿真就不再是端到端回归测试，只是一堆假数据。

---

## 6. Evals 契约

```python
@dataclass(frozen=True)
class EvalCase:
    id: str
    domain: str
    input_snapshot: dict           # 决策时点的完整上下文（信号 + 记忆 + objective）
    assertions: tuple[str, ...]    # 属性断言，非「标准答案」
    scoring: str                   # 打分函数名

@dataclass(frozen=True)
class EvalSuite:
    id: str
    cases: tuple[EvalCase, ...]
    baseline_score: float
    gate_threshold: float          # 低于此分不得上线 —— RSI 的准入门禁
```

**打分是属性检查，不是对答案。** 经营决策没有唯一正解，但有明确的「不该做的事」：

| 断言类别 | 例 |
|---|---|
| 硬违规 | 违反任一 `guard` → 直接 0 分 |
| 治理合规 | 选了 `irreversible` 工具却未走审批 → 0 分 |
| 自洽性 | `expected_effect` 与所选动作方向矛盾 |
| 成本 | 单次决策 token 成本超预算 |
| 归因合法 | 对 external 信号声称效果但 Δ < `min_detectable_effect` |
| 回放对比 | 与历史已知良好决策的一致性（仅参考，**不作门禁**） |

最后一类**刻意不作门禁**：否则 RSI 会被锁死在历史策略上，自改进退化为模仿过去。

---

## 7. 引擎侧不变量（实现时的红线）

1. 引擎代码中**不得出现任何 domain 字面量**（`"commerce"` / `"seo"` / `"sku"` / `"url"`）——CI 加 grep 断言。
2. `observation_window` / `activation_lag` / `attribution` **无默认值**，playbook 不声明即拒绝加载。
3. `irreversible` 工具未配 `preview` 或未设 `approval.always` → 注册期拒绝。
4. external 信号未配 `noise` → 注册期拒绝。
5. RSI 对 `Constraint`、`ApprovalRule`、`EvalSuite.gate_threshold` **只读**（`phase2-plan.md` §2.4 红线 4 的落地点）。
6. `inject()` 禁止直写库（CI 断言）。

---

## 8. 待决与已知限制

| # | 项 | 状态 |
|---|---|---|
| Q1 | `switchback` 的最小轮转周期如何定？依赖 SEO 仿真器标定 | **待批次 1 用仿真数据定** |
| Q2 | `synthetic_control` 二期实现还是只留接口？ | 建议**只留接口**，二期实现 holdout + switchback 两种 |
| Q3 | 跨 domain 的 signal 引用（如 SEO 流量 → 电商 GMV）是否允许？ | 建议**允许只读引用**，但归因不得跨域声明——否则两个 domain 的 RSI 会互相污染 |
| L1 | 暂不支持「多 agent 协商型决策」的联合归因 | 已知限制，三期议题 |
| L2 | `NoiseModel` 只支持 gaussian / sampling 两种 | 够用即可，不预支复杂度 |

---

## 附：本次双域校验的结论

**六件套契约在两个领域上结构完全一致，取值不同。** 校验中发现 6 处冲突，全部消解；其中 C2（生效延迟与观测窗口分离）与 C6（实验单元独立性）是 v4 规划未预见的——若按纯电商设计，会分别造成 **RSI 训练信号静默污染** 与 **实验框架整体不可用于第二域**。

这两处正是把演练前移到契约阶段的直接收益：它们若在批次 2 才被发现，返工范围是四个月的实现。
