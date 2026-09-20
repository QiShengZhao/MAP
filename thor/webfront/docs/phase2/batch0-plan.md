# 二期批次 A · 极简地基（任务级实施计划 · 详细版）

日期：2026-08-11（v3 详细版，按 `plan.md` §5.2 电商基础设施优先重排）
周期：**3 周** · 工作量约 **21 人日** · 需约 **1.5 人并行**
上游：`docs/phase2/plan.md` §5.0 / §5.1 / §5.2

> **文件名说明**：本文件原为「批次 0」计划（5 周，含契约落码、仿真器、引擎改造）。v5 重排后电商基础设施优先，地基收缩为 3 周的**批次 A**；被移除的任务未丢失，全部顺延至**批次 F**（§7）。文件名保留以避免引用变更。

---

## 0. 批次 A 的准入判据

**只做「不做就永久损失或必然返工」的事，其余一律推迟。** 只有三类能进：

| 类 | 理由 | 任务 |
|---|---|---|
| **数据不可追溯** | 今天不开始记录，这段时间的数据永远拿不回来 | N1–N4 |
| **耦合只增不减** | 越晚做成本越高，且是后续批次硬前置 | T-PAY |
| **外部周期长** | 商务/资质 4–8 周，不启动即成关键路径 | T-BIZ |

外加一项 2 天见效的成本止血（T-COST）。

---

## 1. N1 · 漏斗埋点扩展 + 会话表

**为什么不可推迟**：归因数据无法回溯补采。今天不加 `utm_source`，今天的流量永远不知道从哪来。

### 1.1 `shop_funnel_events` 新增列

现有列：`id / tenant_id / event / session_id / product_id / order_id / path / meta / created_at`（`backend/app/domain/models.py:820`）

| 新增列 | 类型 | 默认 | 用途 |
|---|---|---|---|
| `env` | `String(8)` | `'prod'` | **sim/prod 隔离**，贯穿全链路的第一道闸 |
| `utm_source` | `String(64)` | `''` | 渠道归因 |
| `utm_medium` | `String(64)` | `''` | 同上 |
| `utm_campaign` | `String(128)` | `''` | 同上 |
| `referrer` | `String(512)` | `''` | 自然流量来源判定 |
| `device` | `String(16)` | `''` | `mobile`/`desktop`/`tablet`；移动端转化差异极大 |
| `country` | `String(2)` | `''` | ISO-3166-1 alpha-2；市场维度分析 |
| `placement` | `String(64)` | `''` | 曝光位（首页轮播/分类页/搜索结果/推荐位） |
| `variant_id` | `String(36)` | `''` | SKU 级漏斗，现仅有 `product_id` |

**索引**：`(tenant_id, env, created_at)` 复合索引——所有查询都会先按 env 过滤，不建这个索引，sim 数据量上来后 prod 查询会被拖慢。

### 1.2 新建 `shop_sessions`

会话级归因的落点。没有它，UTM 只能挂在单个事件上，无法回答「这个订单的访客最初从哪来」。

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `String(36)` PK | |
| `tenant_id` | `String(36)` idx | |
| `env` | `String(8)` | 同 N1.1 |
| `session_id` | `String(64)` uniq(tenant,session) | 与 funnel event 关联 |
| `first_utm_source/medium/campaign` | `String` | **首次触点**（区别于末次） |
| `last_utm_source/medium/campaign` | `String` | **末次触点**；首末次归因结论常相反，两者都要存 |
| `landing_path` | `String(255)` | 落地页 |
| `referrer` | `String(512)` | |
| `device` / `country` / `locale` | `String` | |
| `user_id` | `String(36)` | 登录后回填，打通匿名→登录 |
| `started_at` / `last_seen_at` | `DateTime` | 会话时长 |
| `converted_order_id` | `String(36)` | 转化标记 |

### 1.3 实施步骤

1. Alembic 迁移（`0078_funnel_attribution`）：加列 + 建表 + 索引
2. `db_bindings.py` 登记 `shop_sessions` → **ORDER 逻辑库**（跟随 `shop_funnel_events` 的现有归属，见 `db_bindings.py:117`）
3. 重跑 `RLS_SQL` 为新表启用租户隔离
4. `services/shop_order/api.py:73` 现有埋点写入处补新字段
5. 前台 `webfront/apps/shopfront` 采集 UTM/referrer/device 并随埋点上报；session_id 用 `crypto.randomUUID()` 存 `sessionStorage`
6. **服务端兜底**：`country` 从 CF/请求头解析，不信前端；`device` 从 UA 解析

### 1.4 验收

- `test_db_boundaries.py` 通过（新表已登记）
- RLS 生效：跨租户查询返回空
- 手工下单一次，`shop_sessions` 有对应行且 `first_*`/`last_*` 均已填充
- 索引存在：`\d shop_funnel_events` 可见 `(tenant_id, env, created_at)`

**预估 2d。**

---

## 2. N2 · 决策与结果表

**为什么不可推迟**：决策样本永久丢失。且这两张表的字段设计直接来自双域校验（`engine/domain-pack-contracts.md` §0），**漏字段将来要改表 + 回填历史**。

### 2.1 `agent_decisions`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `String(36)` PK | |
| `tenant_id` | `String(36)` idx | |
| **`env`** | `String(8)` | sim/prod **物理隔离**，RSI 训练信号绝不混合 |
| `run_id` | `String(36)` | 关联平台 `Run`（批次 F 才真正接上，先留列） |
| `domain` | `String(32)` | `commerce` / `seo` / … |
| **`playbook_id` / `playbook_version`** | `String(128)` / `Integer` | 出事能定位到剧本版本 |
| `agent_type` | `String(64)` | |
| `entity_type` / `entity_id` | `String` | 决策对象（sku / url / order） |
| `hypothesis` | `Text` | 假设：为什么认为这么做会有效 |
| `action_json` | `JSON` | 工具名 + 参数 |
| `expected_signal` | `String(64)` | 预期影响哪个信号 |
| `expected_direction` | `String(8)` | `up` / `down` |
| `expected_delta` | `Float` | 预期变化幅度 |
| `confidence` | `Float` | 0–1 |
| `risk_level` | `String(16)` | low/medium/high/critical |
| `cost_tokens` / `cost_money_cents` | `Integer` | 单位经济核算 |
| **`activation_lag_sec`** | `Integer` | 🔬 C2：动作多久后生效 |
| **`observation_window_sec`** | `Integer` | 🔬 C1：生效后多久结算 |
| **`attribution_method`** | `String(24)` | 🔬 C6：`holdout`/`switchback`/`synthetic_control` |
| `rollback_json` | `JSON` | 回滚方案 |
| `approval_status` | `String(16)` | `auto`/`pending`/`approved`/**`rejected`** |
| `rejected_reason` | `Text` | **N3 的输入** |
| `created_at` / `acted_at` | `DateTime` | |

**结算时间 = `acted_at + activation_lag_sec + observation_window_sec`**。这三列必须独立，合并会导致 SEO 域把「未生效期」算进效果窗口（详见 `engine/domain-pack-contracts.md` §3.2）。

### 2.2 `decision_outcomes`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` / `tenant_id` / `env` | | |
| `decision_id` | `String(36)` uniq | 一对一 |
| `settle_at` | `DateTime` idx | 到点结算，scheduler 扫这个字段 |
| `actual_delta` | `Float` | 实际变化 |
| `baseline_value` | `Float` | 反事实基线 |
| `baseline_source` | `String(24)` | 基线怎么来的（对应 attribution_method） |
| **`verdict`** | `String(16)` | `hit`/`miss`/**`inconclusive`**/**`confounded`** |
| `confounded_reason` | `String(64)` | 如 `google_core_update`、`payment_outage` |
| `feeds_rsi` | `Boolean` | **`inconclusive`/`confounded` 一律 false** |
| `settled_at` | `DateTime` | |

`verdict` 的四态是关键：`inconclusive`（实际 Δ < 信号的 `min_detectable_effect`，即噪声内）与 `confounded`（命中外生冲击窗口）**都不能进 RSI 训练信号**。宁可丢样本，不可喂噪声。

### 2.3 实施步骤

1. Alembic 迁移 `0082_agent_decisions_and_funnel_ext`（原计划 `0079`；主分支的
   内容平台线已占用 0079–0081，本迁移改挂 `0081` 之后）
2. `db_bindings.py` 登记 → **建议 PLATFORM 逻辑库**（跨域通用，不属于 catalog/order）
3. RLS 启用
4. 现有 ERP agent 在 `agent_dispatch.py` / `agent_runtime.py` 产出决策处**只写不读**：每次创建 `ErpAgentRun` 时同步写一条 `agent_decisions`，`playbook_id` 暂填 `legacy:<agent_type>`，`attribution_method` 暂填 `holdout`
5. **暂不实现结算器**（批次 F 做）；先积累决策样本

### 2.4 验收

- 迁移后触发一次低库存补货，`agent_decisions` 有对应行
- `activation_lag_sec` / `observation_window_sec` / `attribution_method` 三列独立存在
- `feeds_rsi` 默认 false，不误开

**预估 2d。**

---

## 3. N3 · 驳回样本自动捕获

**为什么不可推迟**：商家点「驳回」的每一次，都是**带人类判断的高质量负样本**。一期完全没利用，不捕获就永久丢失（见 `engine/eval-harness.md` §5）。

### 3.1 做法

在审批链路的驳回分支挂钩子：`ErpAgentApproval` 状态转为 `rejected` 时，自动生成一条 `EvalCase`。

**存储**：新建 `eval_cases` 表（或先落 S3 + 索引表，二选一；建议先建表，量不大）

| 列 | 说明 |
|---|---|
| `id` / `tenant_id` / `env` | |
| `domain` | |
| `tags` | `JSON`，此处为 `["rejected"]` |
| `input_snapshot` | `JSON`：**决策时点的完整可重放上下文** |
| `decision_id` | 关联 `agent_decisions` |
| `rejected_reason` | 人写的驳回理由——**最有价值的部分** |
| `created_at` | |

### 3.2 `input_snapshot` 必须包含什么

**自包含是硬要求**——回放时不得触发任何外部读取，否则不同时间跑同一 case 结果不同，回归门禁失去意义。

```json
{
  "signals": { "commerce.gross_margin": 0.18, "commerce.stock_days": 4 },
  "memory_hits": [ {"id":"...", "content":"..."} ],
  "objective": { "kpis": [...], "constraints": [...] },
  "available_tools": ["commerce.pricing.set", "..."],
  "playbook": { "id": "...", "version": 3 },
  "clock": "2026-08-11T02:00:00Z"
}
```

**体积控制**：`memory_hits` 只存检索到的条目而非全库；`available_tools` 只存名字+版本，schema 从注册表按版本取。单条控制在 64KB 内，超限落 S3 存引用。

### 3.3 验收

- 人为驳回一次审批，`eval_cases` 出现 `tags=["rejected"]` 的行
- `input_snapshot` 反序列化后**不触发任何 DB 查询**（写一个断言测试）
- `rejected_reason` 非空

**预估 2d。**

---

## 4. N4 · 轨迹存储格式（L-E 数据管道）

**为什么不可推迟**：两年后想做轨迹蒸馏（`plan.md` §2.4 L-E）时，如果轨迹没按可训练格式存过，**根本没有数据**。而训练本身晚两年做没有任何损失。这是「让未来能做」的典型投资。

### 4.1 格式

每个 Run 归档一个 JSONL，S3 路径：
`s3://<bucket>/trajectories/{env}/{tenant_id}/{yyyy}/{mm}/{dd}/{run_id}.jsonl`

每行一个 step：

```json
{
  "run_id": "...", "step": 3, "ts": "2026-08-11T02:00:03Z",
  "role": "assistant",
  "context_digest": {"signals": {...}, "memory_ids": [...], "objective_id": "..."},
  "messages": [...],
  "tool_call": {"name": "commerce.pricing.set", "version": 1, "args": {...}},
  "tool_result": {"ok": true, "output": {...}},
  "model": "...", "prompt_tokens": 1200, "completion_tokens": 180,
  "decision_id": "...", "outcome_verdict": null
}
```

**三个设计点**：

1. **`outcome_verdict` 先留空，结算后回填**——蒸馏要的是「带结果标签的轨迹」，无标签的轨迹训练价值极低
2. **`context_digest` 存 ID 不存全文**，避免归档膨胀；回放时按 ID 重建
3. **`tool_call.version` 必须存**——工具语义会演进，不记版本的历史轨迹将来无法解释

### 4.2 实施步骤

1. `RunEvent` 落库处增加一路 S3 归档（异步，失败不阻塞主流程）
2. 归档器挂 scheduler，按 run 完成事件触发
3. **格式验证**：写一个脚本，从任意一天的归档重建出 N 条「(context, action, outcome)」训练样本——**跑通才算验收**

### 4.3 验收

- 跑一个 agent run，S3 对应路径出现 JSONL
- 重建脚本能产出结构完整的训练样本（哪怕只有几条）
- 归档失败不影响 run 成功

**预估 2d。**

---

## 5. T-PAY · 支付抽象（v3 重要修正）

### 5.1 核实结论：耦合是两层，不是一层

之前说「13 个文件耦合 Stripe」不够准确。实测（`grep "^import stripe|stripe.api_key|stripe_shop"`）后是**两个性质完全不同的层**：

| 层 | 形态 | 文件 | 处理方式 |
|---|---|---|---|
| **① 商城收单** | 已有薄封装 `StripeShopClient` | `routes_platform.py`(4处)、`scheduler.py:212`、`shop_erp/api.py`(2处)、`shop_order/api.py`(3处) | **把 `stripe_shop` 提升为 `PaymentProvider` 接口**——工作量远小于预期 |
| **② 订阅计费** | `import stripe` + 模块级 `stripe.api_key` | `routes_billing.py:8`、`billing.py:3+9`、`billing_reporter.py:3+10`、`seats.py:2` | 真硬耦合，但**范围可收窄**——见下 |
| ③ 出金 | 已有 `PayoutGateway` 抽象 | `payout_gateway.py`（3 处局部 import） | **不动** |

### 5.2 范围收窄：订阅计费域保持 Stripe 专用

**②是平台向商家收 SaaS 订阅费**，不是买家付款。Adyen/Airwallex 是为**买家侧本地支付**引入的，与订阅计费无关。

**结论：批次 A 只抽①商城收单侧接口，②订阅计费域保持 Stripe 专用，仅做「消除模块级 `stripe.api_key` 全局赋值」的卫生整改。**

这把原估 11 人日降到约 7 人日，且风险显著降低（不动计费域 = 不碰收入链路）。

### 5.3 `PaymentProvider` 接口

照 `payout_gateway.py:37` 的 `PayoutGateway` 模式，新建 `backend/app/platform_services/payment/`：

```python
# base.py
@dataclass(frozen=True)
class CheckoutResult:
    ok: bool
    provider: str
    checkout_url: str = ""
    provider_ref: str = ""          # session id / intent id
    error: str = ""

class PaymentProvider:
    provider: str = "stub"
    env_required: tuple[str, ...] = ()

    def available(self) -> bool: ...

    async def create_checkout(self, *, order_no: str, currency: str,
                              items: list[dict], success_url: str,
                              cancel_url: str, country: str = "",
                              method: str = "") -> CheckoutResult: ...

    async def retrieve(self, provider_ref: str) -> dict: ...      # 取消前预检用
    async def refund(self, provider_ref: str, amount_cents: int) -> dict: ...
    def verify_webhook(self, payload: bytes, sig: str) -> dict: ...
    def supported_methods(self, country: str) -> list[str]: ...   # 批次 B/E 的本地支付入口
```

**`supported_methods(country)` 是为批次 B/E 预留的关键方法**——欧美的 iDEAL/Klarna、亚太的 PayPay/GrabPay 都从这里暴露给前台。

**注册表 + 安全桩**：未配置凭据的 provider 返回 `available()=False`，调用即返回 `ok=False` 且不抛异常——与 `PayoutGateway` 现有行为一致。

### 5.4 实施步骤

| 步 | 内容 | 预估 |
|---|---|---|
| T-PAY1 | 建 `payment/base.py` + 注册表 + stub | 2d |
| T-PAY2 | `payment/stripe.py`：把现有 `StripeShopClient` 逻辑迁入，实现全部方法 | 2d |
| T-PAY3 | 迁移①层 6 个文件的 10 处引用为 `get_provider(...)` | 2d |
| T-PAY4 | ②层卫生整改：`billing.py`/`billing_reporter.py` 的模块级 `stripe.api_key = ...` 改为函数内设置（消除 import 副作用） | 1d |

### 5.5 验收

- 全部现有支付测试通过，**行为零变化**（这是最重要的一条）
- `grep -rn "stripe_shop" backend/app services` → 只剩 `payment/stripe.py`
- `grep -rn "^stripe.api_key" backend/app` → 0 命中（模块级赋值消除）
- stub provider 下下单：返回明确错误，不抛异常、不 500

**预估 7d**（原 11d，因范围收窄）。

---

## 6. T-COST · ERP AI 纳入 model_router

**现状**：`services/shop_erp/erp_ai.py:36-37` 用**全平台共享的一个租户令牌** `MAP-SHOP-AI` + 硬编码 `deepseek-chat`，直连 NewAPI，**旁路 `model_router`**。后果：ERP AI 成本无法按租户归集、三级预算熔断完全失效、成本选路与熔断 failover 全部不生效。

### 6.1 调用面（实测 21 处）

| 类别 | 位置 | 数量 |
|---|---|---|
| 具名智能点 | `shop_erp/api.py`（listing×2、purchase、collection、sales、crm×3）、`agent_runtime.py:141`、`connectors/__init__.py:209` | 10 |
| **泛用 `agent_json` 直调** | `shop_erp/api.py:5165/5564/5593/5611/5667` | 5 |
| `ai_enabled()` 探测 | `api.py:2105/5186/5689/6150/6169/6187` | 6 |

**注意第二类**：5 处直接调 `agent_json`，改造时容易漏。它们和具名智能点一样需要透传 tenant。

### 6.2 实施步骤

1. `_agent_complete_meta()` 增加必填参数 `tenant_id`
2. 内部改为调 `app.runtime.model_router`，传 tenant 上下文；**删除** `_AI_TOKEN` 缓存与 `_AI_TENANT = "MAP-SHOP-AI"`
3. 所有公开函数（`agent_complete` / `agent_json` / 8 个具名智能点）签名加 `tenant_id`
4. 21 处调用点补传 `auth.tenant_id`
5. 保留现有降级语义：**模型不可用返回 `None`，调用方回退规则**——这条不能变，否则 ERP 主流程会被 AI 故障拖垮
6. `ERP_AI_MODEL` 配置改为 model_router 的模型偏好，而非硬编码

### 6.3 验收

- `grep -rn "MAP-SHOP-AI" backend services` → **0 命中**
- Console 可按租户查 ERP AI token 用量与花费
- 人为把某租户日预算压到 0，该租户 ERP AI 调用被熔断且**降级为规则、不报 500**
- 现有 ERP AI 相关测试全绿

**预估 2d。**

---

## 7. T-BIZ · 非技术（第一天启动）

| ID | 任务 | 验收 | 周期 |
|---|---|---|---|
| **T-BIZ1** 🔴 | 欧美支付通道商务申请（Adyen / PayPal 收单） | 进入资质审核 | 4–8 周（外部） |
| **T-BIZ2** 🔴 | 亚太支付通道商务申请（Airwallex / PingPong） | 同上 | 4–8 周（外部） |
| **T-BIZ3** | 税务合规咨询（EU IOSS/OSS + 日澳 JCT/GST） | 明确申报主体与流程 | 4–8 周（外部） |
| **T-BIZ4** ✅ | **生产拓扑定案** | K8s 上线 或 明确长期 VPS 单体，二选一并书面记录 | 已完成 |

T-BIZ1–3 周期远长于开发周期，是**唯一可能的外部关键路径阻塞**。开发侧用 stub provider 并行推进，不等资质。

T-BIZ4 不定案，后面所有性能/容量结论都不可信。

> ✅ **已定案（2026-08-12）：长期 VPS 单体，批次 B–E 不迁 K8s。** 决策记录见
> [`decisions/topology.md`](decisions/topology.md)，含重估触发条件与对 B–E 的约束
> （其中最硬的一条：**CATALOG 与 ORDER 必须同物理库**，直到库存 reserve RPC 拆完）。

---

## 8. 明确不做（顺延至批次 F）

| 原批次 0 任务 | 为什么可推 |
|---|---|
| 六件套契约落码 `contracts.py` | 契约**文档已冻结**，落码要等引擎开工才有消费方 |
| 引擎不变量 CI 断言 · Playbook DSL 加载器 · Eval Harness A 层 | 同上 |
| Environment SDK + 店铺仿真器 | 无 agent 可跑，先做是资产闲置 |
| 15 个 ERP 工具迁 `ToolSpec` | 依赖契约落码 |
| `ErpAgentRun` 关联平台 `Run`、剧本触发器 | 引擎改造的一部分 |
| `ops_metrics` 指标层 | 依赖 N1 数据积累，批次 C 做更划算 |

🔴 **契约文档不推翻、不修改**。批次 B–E 若发现契约表达不了某类东西，**记录，不改**，留到批次 F 一并修——边做边改契约会让四份文档失去基准价值。

---

## 9. 携带到后续批次的四个 agent 钩子

批次 A 不实现，但批次 B–D 做基础设施时**必须顺手留**。现在几乎免费，以后要改表：

| 钩子 | 落在哪 | 不留的代价 |
|---|---|---|
| 促销规则**可程序化创建**（不只人在 UI 配） | C · 促销引擎 | 定价 agent 无法发券，要重做写入路径 |
| **Agent 服务账号身份**（D14） | D · 细粒度权限 | 权限模型返工；审计分不清人与 agent |
| 订单/库存/价格变更**发领域事件** | B · 订单完整性、D · 库存完整性 | agent 的 Signals 无来源，要补埋点 |
| **搜索词落表** | C · 站内搜索 | 选品 agent 失去最重要的需求信号 |

**做法**：写进批次 B/C/D 各自的 Definition of Done，不能只留在本文档——否则实施时必被忽略。

---

## 10. 排期

### 依赖

```
T-PAY1 ──► T-PAY2 ──► T-PAY3 ──► T-PAY4     （唯一依赖链）
N1 · N2 · N3 · N4 · T-COST · T-BIZ*         （全部无依赖，可即刻并行）
```

批次 A **没有阻塞点**——与原批次 0 最大的不同（原计划中 `contracts.py` 阻塞五条线）。

### 周计划

| 周 | 内容 |
|---|---|
| **W1** | **T-BIZ1–4 全部启动（第一天）** · T-COST 止血 · N1 埋点扩展 · T-PAY1 接口 |
| **W2** | **N2/N3/N4 落库 —— 不可追溯清单本周清零** · T-PAY2 Stripe 实现 |
| **W3** | T-PAY3/T-PAY4 迁移 · 收口验收 · 批次 B 任务级细化 |

### 工作量

| 组 | 人日 |
|---|---|
| N1–N4 不可追溯四项 | 8 |
| T-PAY 支付抽象 | 7（范围收窄后） |
| T-COST 成本止血 | 2 |
| 缓冲 | 4 |
| **合计** | **21** |

3 周 × 5 天 = 15 天 → **约 1.5 人并行**。相比原批次 0 的 62 人日 / 2.5 人，门槛显著降低。

---

## 11. 出口验收（全绿才进批次 B）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | ERP AI 成本按租户可见、可被预算熔断拦截 | Console 查用量；压低配额验证拦截且降级不报错 |
| 2 | 共享令牌已消失 | `grep -rn "MAP-SHOP-AI" backend services` → 0 |
| 3 | N1 四项字段与 `shop_sessions` 上线且有真实数据 | 手工下单一次，首末次归因均填充 |
| 4 | N2 三个关键字段独立成列 | 核对 `attribution_method` / `activation_lag_sec` / `observation_window_sec` |
| 5 | N3 驳回样本自动入库且 snapshot 自包含 | 驳回一次；断言反序列化不触发 DB 查询 |
| 6 | N4 轨迹可重建训练样本 | 重建脚本跑通 |
| 7 | 支付接口下 Stripe 行为零变化 | 全部现有支付测试通过 |
| 8 | Stripe 耦合已收敛 | `grep "stripe_shop"` 只剩一处；`grep "^stripe.api_key"` → 0 |
| 9 ✅ | 生产拓扑已定案 | 书面决策记录 → [`decisions/topology.md`](decisions/topology.md)（长期 VPS 单体） |
| 10 | 支付/税务申请已进入审核 | 商务确认函 |

---

## 12. 批次 B–F 交付物级视图

| 批次 | 周期 | 核心交付物 |
|---|---|---|
| **B · 交易与资金正确性** ✅任务级细化已出 | 8 周 | 见 [`batchB-plan.md`](batchB-plan.md)。⚠️ 实测推翻了本表两处描述：**部分退款一期已做**（缺的是分摊口径）；**拆合单/改址改品/补发顺延批次 D**（零基础且与多店铺改造强相关）。另查出 5 个现网资损点，列为 B0 前置 |
| **C · 转化** ✅任务级细化已出 | 10 周 | 见 [`batchC-plan.md`](batchC-plan.md)。⚠️ 实测推翻了本表四处描述：**搜索不是从零**（已有 `?q=` LIKE + `/search` 页）；**装修不是从零**（CMS 站点/页已有）；**评价约束已落地**（缺图文/邀请/Q&A）；**SSR 管道已有**（缺社交爬虫与 slug URL）。C0 搜索词落表是本批次唯一不可追溯项 |
| **D · 履约与平台化** | 10 周 | 分仓路由 · 库存完整性（预售/缺货登记/批次效期）· 开放 API + Webhook · 细粒度权限与审计（含 **agent 服务账号**）· 数据迁入迁出 · 多店铺多站点 |
| **E · 客户渠道与亚太** | 8 周 | 通知中心多通道（**LINE/KakaoTalk/WhatsApp**）· 客户与会员 · B2B 批发 · 亚太支付/税务/物流 |
| **F · 引擎与 Agent** | 顺延 | 契约落码 · 四引擎 · Eval Harness · 仿真器 · Agent 舰队 · RSI 雏形 · 内容/SEO 证伪演练 |

**每个批次开工前重做一次任务级细化**，输入是上一批次的实测结论。

---

## 13. 风险

| 风险 | 缓解 |
|---|---|
| 不可追溯四项被「反正暂时没用」挤掉 | 本批次**唯一不可协商**的部分；出口验收 3–6 条专门守它 |
| N2 字段设计错误，将来改表回填 | 三个关键字段直接抄 `engine/domain-pack-contracts.md` §0 的消解结论，不自行发挥 |
| T-PAY 动到订阅计费域引发收入链路故障 | **范围已收窄**：只抽商城收单侧，计费域仅做 import 副作用卫生整改 |
| T-COST 漏改 5 处泛用 `agent_json` 调用 | 以「`_agent_complete_meta` 的 `tenant_id` 设为必填参数」强制暴露——漏改即 TypeError，不靠人工核对 |
| 商务申请超 8 周 | 批次 B/E 本地支付降级为「先单区上线」，另一区顺延 |
| 四个 agent 钩子在 B–D 被忽略 | 写进各批次 DoD |
| 批次 B–E 发现契约表达不足 | **记录，不改**；留批次 F 一并修 |
