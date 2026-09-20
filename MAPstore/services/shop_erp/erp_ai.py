"""ERP Agent 集成层 —— 把「智能」注入九大运营模块。

设计原则（Agent 化但不绑架业务）：
- 所有智能点统一经 ``model_router`` 调用 LLM 网关（NewAPI，OpenAI 兼容协议），
  与平台其余 agent（``execution/runner.py`` 等）走同一条选路 + 熔断 + 计费链路。
  **禁止任何地方绕过 model_router 直连网关**——这是二期批次 A 的止血项：
  一期用一个全平台共享的网关令牌 + 硬编码 ``deepseek-chat``，导致 ERP AI
  成本无法按租户归集、三级预算熔断完全失效、成本选路与熔断 failover
  不生效。
- 认证用 ``BillingService.get_tenant_newapi_token``：按 **调用方租户**
  懒创建 + 持久化令牌，不再是全平台共享的一个令牌。
- 每次调用先经 ``BudgetGuard`` 做三级预算（run / 租户日 / 平台日）原子预占，
  调用后按实际花费结算差额，并写入 ``CostTimeseries`` 供 Console 按租户查用量。
- 每个调用带灰度开关 ERP_AI_ENABLED + 超时 + 异常降级：模型挂了 / 预算超限
  都返回 None，调用方一律回退规则/默认值 —— AI 是增强，不是单点故障。
  **这条语义不能变**，否则 ERP 主流程会被 AI 故障拖垮。
- 结构化输出靠 prompt 约束（"Reply ONLY with JSON"）+ 尽力解析；解析失败同样降级。

``tenant_id`` 在本模块所有函数里都是**必填位置参数**：调用方漏传会直接
``TypeError``，不依赖人工核对——这是 21 处历史调用点里最容易漏改的一类
（详见 docs/phase2/dev/agent.md §6）。

当前智能点（可按模块扩展）：
  generate_listing_text   → 刊登上货：标题 + 五点卖点
  suggest_purchase        → 智能采购：补货建议说明
  analyze_sales            → 数据统计：自然语言问数
  parse_collection        → 数据采集：商品页文本 → 结构化字段
  plan_source_import      → 供应源导入工具计划
  crm_enrich_contact      → CRM：客户富集（标签/分群/健康分/摘要）
  crm_draft_followup      → CRM：多语言跟进消息草稿
  crm_next_best_action    → CRM：下一步最佳动作推荐
"""
import json
import logging
import time
from uuid import uuid4

from thor_platform.config import settings

log = logging.getLogger("api.shop.erp.ai")


def _ai_base_url() -> str:
    """NewAPI 网关地址：容器内优先（new-api:3000），回退公网。

    仅用于 ``ai_enabled()`` 的快速探测——网关未配置时直接短路，
    不经 model_router 兜底适配器去连公网 OpenAI（那会在测试/离线环境
    产生真实网络调用，拖慢降级路径）。
    """
    return (settings.NEWAPI_BASE_URL or settings.NEWAPI_PUBLIC_URL
            or "").rstrip("/")


def ai_enabled() -> bool:
    return bool(settings.ERP_AI_ENABLED and _ai_base_url())


def _default_model() -> str:
    if settings.ERP_AI_MODEL:
        return settings.ERP_AI_MODEL
    return "deepseek-chat"


async def agent_complete(tenant_id: str, db, system: str, user: str, *,
                         json_mode: bool = False,
                         temperature: float = 0.3) -> str | None:
    """调用 LLM 网关完成一次补全；失败 / 超时 / 预算超限返回 None（调用方降级）。"""
    content, _ = await _agent_complete_meta(
        tenant_id, db, system, user, json_mode=json_mode,
        temperature=temperature)
    return content


async def _record_token_usage(tenant_id: str, model: str, result) -> None:
    """把本次调用的 token 用量落 ``usage_records``（与 UsageTracker 同一口径）。

    只记 CostTimeseries 是不够的：``/v1/usage/summary`` 与 ``billing_reporter``
    向 Stripe 上报 metered usage 都读 ``UsageRecord``。ERP AI 不落这张表，
    后果不只是 Console 看不到用量——**这部分 token 成本平台自己吃了，租户侧
    收不到钱**（验收 #1「Console 可按租户查 ERP AI token 用量与花费」）。

    **自开平台会话，不用调用方传进来的 ERP 会话**：``usage_records`` 绑
    PLATFORM，而 ERP 的 ``get_db_erp`` 是 CATALOG 会话；用后者写，分库那天
    这行就落进没有这张表的库（backend/tests/test_db_boundaries.py 现已把
    shop_erp 纳入核算，同类错绑不会再静默溜过）。

    独立事务另有一层好处：token 已经花掉了，计费凭据不该因为业务请求随后
    回滚而一并消失。

    ``run_id`` 留空：ERP 智能点不隶属任何平台 Run，硬塞一个假 id 会让按 run
    归集的报表出现查不到的孤儿引用。``detail.source`` 标记来源，便于把 ERP AI
    的用量与 Run 执行的用量分开看。

    不落库失败不抛：计量是旁路，绝不能反过来打断已经成功的业务调用。
    """
    from thor_platform.db import session_for
    from thor_platform.db_bindings import PLATFORM
    from thor.platform.infra.service_client import platform_client

    usage = getattr(result, "usage", None) or {}
    prompt = int(usage.get("prompt") or 0)
    completion = int(usage.get("completion") or 0)
    total = prompt + completion
    if total <= 0:
        return
    try:
        async with session_for(PLATFORM) as pdb:
            await platform_client.record_usage({
                "tenant_id": tenant_id, "workspace_id": "", "run_id": "",
                "kind": "tokens",
                "detail": {"prompt": prompt, "completion": completion,
                        "by_model": {model: total},
                        "cost_usd": round(
                            getattr(result, "cost_usd", 0.0) or 0.0, 6),
                        "source": "erp_ai"},
                "quantity": total}, db=pdb)
    except Exception:  # noqa: BLE001 —— 计量失败不阻断业务
        log.warning("erp_ai usage record failed tenant=%s", tenant_id,
                    exc_info=True)


async def _agent_complete_meta(tenant_id: str, db, system: str, user: str, *,
                               json_mode: bool = False,
                               temperature: float = 0.3):
    started = time.perf_counter()
    if not ai_enabled():
        return None, {"fallback": True, "reason": "ai_disabled",
                      "latency_ms": 0}

    import asyncio

    from thor.platform_services.billing import BillingService
    from thor.platform_services.cost_timeseries import CostTimeseries
    from thor.platform_services.policy import PolicyService
    from thor.llm_runtime.budget import BudgetExceeded, BudgetGuard
    from thor.llm_runtime.model_router import ModelRouter

    if json_mode:
        system = system + \
            "\nRespond with raw JSON only — no code fences, no explanation."
    messages = [{"role": "system", "content": system},
               {"role": "user", "content": user}]
    model = _default_model()

    router = ModelRouter.get()
    est_p, est_c = router.estimate_tokens(messages)
    est_cost = router.estimate_cost_usd("", model, est_p, est_c)
    call_scope = f"erp-ai:{tenant_id}:{uuid4().hex[:12]}"

    try:
        policy = await PolicyService.get(db, tenant_id)
        await BudgetGuard.reserve(tenant_id, call_scope, est_cost, policy)
    except BudgetExceeded as e:
        log.warning("erp_ai budget exceeded tenant=%s scope=%s used=%s "
                    "limit=%s", tenant_id, e.scope, e.used, e.limit)
        return None, {"fallback": True,
                      "reason": f"budget_exceeded:{e.scope}",
                      "latency_ms": int((time.perf_counter() - started)
                                        * 1000)}

    try:
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, tenant_id)
        result = await asyncio.wait_for(
            router.chat(model, messages, None, tenant_id=tenant_id,
                       tenant_token=tenant_token),
            timeout=settings.ERP_AI_TIMEOUT)
        await BudgetGuard.settle(tenant_id, call_scope, est_cost,
                                 result.cost_usd)
        await CostTimeseries.record(tenant_id, result.cost_usd)
        await _record_token_usage(tenant_id, model, result)
        return result.content, {
            "model": model, "fallback": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "prompt_tokens": int(result.usage.get("prompt") or 0),
            "completion_tokens": int(result.usage.get("completion") or 0),
            "total_tokens": int(result.usage.get("prompt") or 0)
                          + int(result.usage.get("completion") or 0),
        }
    except Exception as e:  # noqa: BLE001 —— 任何异常都降级，不阻断业务
        # 调用失败：预占的预算按 0 实际花费结算（释放预占额度）。
        await BudgetGuard.settle(tenant_id, call_scope, est_cost, 0.0)
        log.warning("agent_complete failed, fallback to rule: %s", e)
        return None, {"fallback": True, "reason": str(e)[:2000],
                      "latency_ms": int((time.perf_counter() - started)
                                        * 1000)}


async def agent_json(tenant_id: str, db, system: str, user: str, *,
                     temperature: float = 0.3, with_meta: bool = False):
    """JSON 结构化输出；解析失败返回 None。"""
    raw, meta = await _agent_complete_meta(
        tenant_id, db, system, user, json_mode=True, temperature=temperature)
    if not raw:
        return (None, meta) if with_meta else None
    try:
        text = raw.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if text.startswith("json"):
                text = text[4:]
        parsed = json.loads(text)
        return (parsed, meta) if with_meta else parsed
    except Exception as e:  # noqa: BLE001
        log.warning("agent_json parse failed: %s", e)
        meta = {**meta, "fallback": True, "reason": str(e)[:2000]}
        return (None, meta) if with_meta else None


# ---------- 具体智能点 ----------
async def generate_listing_text(tenant_id: str, db, name: str, category: str,
                                attrs: dict, lang: str = "en") -> dict | None:
    """生成 listing 标题 + 五点卖点（刊登上货模块）。"""
    system = ("You are an e-commerce listing copywriter. "
              "Reply ONLY with JSON: {\"title\": str, \"bullets\": [str]}. "
              f"Write in {lang}, native quality, under 10 words per bullet.")
    user = (f"Product: {name}\nCategory: {category}\n"
            f"Attributes: {json.dumps(attrs, ensure_ascii=False)}")
    return await agent_json(tenant_id, db, system, user, temperature=0.7)


async def suggest_purchase(tenant_id: str, db, sku_lines: str,
                           context: str) -> str | None:
    """生成智能采购建议说明（智能采购模块）。"""
    system = ("You are a supply-chain analyst for a cross-border seller. "
              "Give a concise purchase suggestion (2-4 sentences) covering "
              "reorder qty, urgency, and risk. Plain text, no markdown.")
    return await agent_complete(
        tenant_id, db, system,
        f"SKU data:\n{sku_lines}\n\nContext:\n{context}")


async def analyze_sales(tenant_id: str, db, question: str,
                        data_summary: str, *,
                        metric_query: dict | None = None) -> dict | None:
    """自然语言问数（数据统计模块）。返回 {\"answer\": str, \"insights\": [str]}。"""
    system = ("You are a data analyst. Answer the merchant question based on "
              "the provided data. Reply ONLY with JSON: "
              "{\"answer\": str, \"insights\": [str]}.")
    query_context = (f"\nRegistry metric query: {json.dumps(metric_query, ensure_ascii=False)}"
                     if metric_query else "")
    return await agent_json(
        tenant_id, db, system,
        f"Question: {question}{query_context}\nData: {data_summary}")


async def parse_collection(tenant_id: str, db, text: str) -> dict | None:
    """从商品页文本提取结构化字段（数据采集模块）。"""
    system = ("Extract product fields from the scraped text. Reply ONLY with "
              "JSON: {\"name\": str, \"price_cents\": int, \"currency\": str, "
              "\"description\": str, \"images\": [str], \"specs\": {}}.")
    return await agent_json(tenant_id, db, system, text, temperature=0.1)


async def plan_source_import(tenant_id: str, db, normalized: dict,
                             checks: dict,
                             memory: list[dict] | None = None) -> dict | None:
    """为供应源导入提出工具计划；调用方必须再经过 safe_plan 过滤。"""
    system = ("You are an ERP sourcing agent. Reply ONLY with JSON containing "
              "steps (array of known tool names), risk and recommendation. "
              "Never invent tools. Known tools: "
              "source.snapshot.capture, product.normalize, compliance.check, "
              "pricing.calculate, product.create_draft, listing.publish.")
    user = (f"Normalized product: {json.dumps(normalized, ensure_ascii=False)}\n"
            f"Rule checks: {json.dumps(checks, ensure_ascii=False)}\n"
            f"Relevant historical observations: "
            f"{json.dumps(memory or [], ensure_ascii=False)}")
    parsed, meta = await agent_json(tenant_id, db, system, user,
                                    temperature=0.1, with_meta=True)
    if parsed is not None:
        parsed["_meta"] = meta
    return parsed


# ---------- CRM 智能点（跨境 B2B 客户管理 + Agent） ----------
async def crm_enrich_contact(tenant_id: str, db, contact: dict,
                             orders_summary: str = "") -> dict | None:
    """客户富集：建议标签 + 分群 + 健康分(0-100) + 摘要 + 下一步。

    降级：网关/令牌不可用、预算超限或解析失败 → None（调用方保留现有值）。
    """
    system = (
        "You are a B2B cross-border CRM analyst. Given a customer profile, "
        "return ONLY JSON: {\"tags\": [str], \"segment\": str, "
        "\"health_score\": int (0-100, lower = higher churn risk), "
        "\"summary\": str (one sentence, neutral), \"next_action\": str}. "
        "Segment from {lead, regular, vip, at_risk}. Write summary in English."
    )
    user = (f"Customer: {json.dumps(contact, ensure_ascii=False)}\n"
            f"Order history: {orders_summary or 'none'}")
    return await agent_json(tenant_id, db, system, user, temperature=0.3)


async def crm_draft_followup(tenant_id: str, db, contact: dict,
                             context: str = "", lang: str = "en") -> str | None:
    """生成多语言跟进消息（邮件/聊天），贴合客户语言与跨境语境。"""
    system = (
        "You are a cross-border B2B account manager. Write a concise, "
        "professional follow-up message to a customer. Reply with plain text "
        f"only (no subject line, no markdown), in {lang}. "
        "Be warm but business-like; reference cross-border specifics "
        "(lead time, shipping, MOQ) only if relevant."
    )
    user = (f"Customer: {json.dumps(contact, ensure_ascii=False)}\n"
            f"Context / what to follow up on: {context or 'general check-in'}")
    return await agent_complete(tenant_id, db, system, user, temperature=0.6)


async def crm_next_best_action(tenant_id: str, db, contact: dict,
                               interactions: list[dict] | None = None
                               ) -> dict | None:
    """下一步最佳动作：基于客户状态与近期互动推荐动作 + 优先级 + 理由。"""
    system = (
        "You are a CRM copilot. Given a customer and recent interactions, "
        "recommend the next best action. Return ONLY JSON: "
        "{\"action\": str, \"priority\": str (high/normal/low), "
        "\"reason\": str, \"channel\": str (email/call/chat/quote/meeting)}."
    )
    user = (f"Customer: {json.dumps(contact, ensure_ascii=False)}\n"
            f"Recent interactions: "
            f"{json.dumps(interactions or [], ensure_ascii=False)}")
    return await agent_json(tenant_id, db, system, user, temperature=0.3)
