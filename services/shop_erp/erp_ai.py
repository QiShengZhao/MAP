"""ERP Agent 集成层 —— 把「智能」注入九大运营模块。

设计原则（Agent 化但不绑架业务）：
- 所有智能点经 LLM 网关（OPENAI_BASE_URL / new-api，OpenAI 兼容协议）调用，
  与平台「Agent 作为基础设施」定位一致：ERP 只订阅能力，不拥有模型。
- 每个调用带灰度开关 ERP_AI_ENABLED + 超时 + 异常降级：模型挂了返回 None，
  调用方一律回退规则/默认值 —— AI 是增强，不是单点故障。
- 结构化输出用 JSON mode；解析失败同样降级。

当前智能点（可按模块扩展）：
  generate_listing_text   → 刊登上货：标题 + 五点卖点
  suggest_purchase        → 智能采购：补货建议说明
  analyze_sales           → 数据统计：自然语言问数
  parse_collection        → 数据采集：商品页文本 → 结构化字段
"""
import json
import logging
import time

import httpx

from app.config import settings

log = logging.getLogger("api.shop.erp.ai")


def ai_enabled() -> bool:
    return bool(settings.ERP_AI_ENABLED and settings.OPENAI_BASE_URL
                and settings.OPENAI_API_KEY)


def _default_model() -> str:
    if settings.ERP_AI_MODEL:
        return settings.ERP_AI_MODEL
    raw = settings.MODEL_ALIASES_JSON
    if isinstance(raw, dict):
        return raw.get("default", "") or ""
    try:
        return json.loads(raw).get("default", "") or ""
    except Exception:  # noqa: BLE001
        return ""


async def agent_complete(system: str, user: str, *, json_mode: bool = False,
                         temperature: float = 0.3) -> str | None:
    """调用 LLM 网关完成一次补全；失败 / 超时返回 None（调用方降级）。"""
    content, _ = await _agent_complete_meta(
        system, user, json_mode=json_mode, temperature=temperature)
    return content


async def _agent_complete_meta(system: str, user: str, *,
                               json_mode: bool = False,
                               temperature: float = 0.3):
    started = time.perf_counter()
    if not ai_enabled():
        return None, {"fallback": True, "reason": "ai_disabled",
                      "latency_ms": 0}
    url = settings.OPENAI_BASE_URL.rstrip("/") + "/chat/completions"
    payload = {
        "model": _default_model() or "default",
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        async with httpx.AsyncClient(timeout=settings.ERP_AI_TIMEOUT) as cli:
            r = await cli.post(url, headers={
                "Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                json=payload)
            r.raise_for_status()
            data = r.json()
        usage = data.get("usage") or {}
        return data["choices"][0]["message"]["content"], {
            "model": payload["model"], "fallback": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        }
    except Exception as e:  # noqa: BLE001 —— 任何异常都降级，不阻断业务
        log.warning("agent_complete failed, fallback to rule: %s", e)
        return None, {"fallback": True, "reason": str(e)[:2000],
                      "latency_ms": int((time.perf_counter() - started) * 1000)}


async def agent_json(system: str, user: str, *, temperature: float = 0.3,
                     with_meta: bool = False):
    """JSON 结构化输出；解析失败返回 None。"""
    raw, meta = await _agent_complete_meta(system, user, json_mode=True,
                                            temperature=temperature)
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
async def generate_listing_text(name: str, category: str, attrs: dict,
                                lang: str = "en") -> dict | None:
    """生成 listing 标题 + 五点卖点（刊登上货模块）。"""
    system = ("You are an e-commerce listing copywriter. "
              "Reply ONLY with JSON: {\"title\": str, \"bullets\": [str]}. "
              f"Write in {lang}, native quality, under 10 words per bullet.")
    user = (f"Product: {name}\nCategory: {category}\n"
            f"Attributes: {json.dumps(attrs, ensure_ascii=False)}")
    return await agent_json(system, user, temperature=0.7)


async def suggest_purchase(sku_lines: str, context: str) -> str | None:
    """生成智能采购建议说明（智能采购模块）。"""
    system = ("You are a supply-chain analyst for a cross-border seller. "
              "Give a concise purchase suggestion (2-4 sentences) covering "
              "reorder qty, urgency, and risk. Plain text, no markdown.")
    return await agent_complete(
        system, f"SKU data:\n{sku_lines}\n\nContext:\n{context}")


async def analyze_sales(question: str, data_summary: str) -> dict | None:
    """自然语言问数（数据统计模块）。返回 {\"answer\": str, \"insights\": [str]}。"""
    system = ("You are a data analyst. Answer the merchant question based on "
              "the provided data. Reply ONLY with JSON: "
              "{\"answer\": str, \"insights\": [str]}.")
    return await agent_json(system, f"Question: {question}\nData: {data_summary}")


async def parse_collection(text: str) -> dict | None:
    """从商品页文本提取结构化字段（数据采集模块）。"""
    system = ("Extract product fields from the scraped text. Reply ONLY with "
              "JSON: {\"name\": str, \"price_cents\": int, \"currency\": str, "
              "\"description\": str, \"images\": [str], \"specs\": {}}.")
    return await agent_json(system, text, temperature=0.1)


async def plan_source_import(normalized: dict, checks: dict,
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
    parsed, meta = await agent_json(system, user, temperature=0.1,
                                    with_meta=True)
    if parsed is not None:
        parsed["_meta"] = meta
    return parsed
