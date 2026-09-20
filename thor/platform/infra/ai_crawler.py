"""AI 爬虫识别与监控埋点。

职责：
- 识别已知 AI/LLM 爬虫 User-Agent（单一事实源，Catalog SEO 亦复用本模块）
- 中间件在请求上标记来源（request.state.is_ai_crawler / ai_crawler_name）
- 命中时在响应头加 X-AI-Crawler-Detected: true
- 记录访问日志：路径 / 方法 / 状态码 / 耗时 / 爬虫名（便于分析高频抓取页面）
- 可选 GA4 Measurement Protocol 服务端上报（爬虫不执行 JS，故用 MP 而非 gtag；
  仅当 GA_MEASUREMENT_ID 与 GA_API_SECRET 均配置时生效，且 fire-and-forget）

注意：客户端 gtag 对爬虫无效（不执行 JS）。如需在 GA 中按 AICrawler 维度看
真人流量，可将 GA_AI_CRAWLER_GTAG_SNIPPET 注入前端 SPA。
"""
import asyncio
import hashlib
import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from thor_platform.config import settings

log = logging.getLogger("ai_crawler")

# 已知 AI/LLM 爬虫 UA 片段（大小写不敏感匹配；最长匹配优先以区分 Googlebot/Google-Extended）
AI_CRAWLER_UAS: tuple[str, ...] = (
    "GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot",
    "Google-Extended", "Googlebot", "anthropic-ai", "CCBot",
    "Bytespider", "bingbot", "Baiduspider", "YandexBot",
    "DuckDuckBot", "Applebot",
)

# GA4 Measurement Protocol 上报端点
_GA_MP_URL = "https://www.google-analytics.com/mp/collect"


def detect_ai_crawler(ua: str | None) -> str | None:
    """返回命中的爬虫名（最长片段优先），非爬虫返回 None。"""
    if not ua:
        return None
    low = ua.lower()
    hit: str | None = None
    for token in AI_CRAWLER_UAS:
        if token.lower() in low and (hit is None or len(token) > len(hit)):
            hit = token
    return hit


# --------------------------------------------------------------------------
# 可选 GA4 事件追踪
# --------------------------------------------------------------------------
def ga_ai_crawler_gtag_snippet(crawler: str) -> str:
    """客户端 gtag 片段（供前端 SPA 注入；爬虫不执行 JS，故仅对真人流量有效）。

    事件：category=AICrawler / action=PageView / label=<爬虫名>
    """
    return (
        "gtag('event', 'PageView', {"
        f"'event_category': 'AICrawler', 'event_label': '{crawler}'"
        "});"
    )


def _ga_client_id(crawler: str, path: str) -> str:
    """服务端合成 client_id（爬虫无 cookie）：路径相关哈希，形似 UUID。"""
    h = hashlib.sha256(f"{crawler}:{path}".encode()).hexdigest()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


async def send_ga_crawler_event(crawler: str, path: str, method: str,
                                status: int, duration_ms: float) -> None:
    """GA4 Measurement Protocol 服务端上报（仅当配置了 GA；失败静默忽略）。

    事件名 page_view，参数保留 UA 风格语义：event_category=AICrawler /
    event_action=PageView / event_label=<爬虫名>，并附 http 方法与状态码、耗时。
    """
    measurement_id = settings.GA_MEASUREMENT_ID
    api_secret = settings.GA_API_SECRET
    if not measurement_id or not api_secret:
        return
    try:
        import httpx
        payload = {
            "client_id": _ga_client_id(crawler, path),
            "events": [{
                "name": "page_view",
                "params": {
                    "page_location": path,
                    "page_title": path,
                    "event_category": "AICrawler",
                    "event_action": "PageView",
                    "event_label": crawler,
                    "ai_crawler": crawler,
                    "http_method": method,
                    "status_code": status,
                    "duration_ms": round(duration_ms, 1),
                },
            }],
        }
        url = (f"{_GA_MP_URL}?measurement_id={measurement_id}"
               f"&api_secret={api_secret}")
        async with httpx.AsyncClient(timeout=2.0) as cli:
            await cli.post(url, json=payload)
    except Exception:
        log.debug("GA AI-crawler event send failed (ignored)", exc_info=True)


# --------------------------------------------------------------------------
# 中间件
# --------------------------------------------------------------------------
class AICrawlerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        crawler = detect_ai_crawler(request.headers.get("user-agent"))
        request.state.is_ai_crawler = crawler is not None
        request.state.ai_crawler_name = crawler

        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # 异常响应（如 500）也记录，便于发现被频繁抓取的故障页
            duration_ms = (time.perf_counter() - start) * 1000.0
            if crawler:
                log.info(
                    "ai_crawler hit: crawler=%s method=%s path=%s status=500 "
                    "dur=%.1fms (error)",
                    crawler, request.method, request.url.path, duration_ms)
            raise

        duration_ms = (time.perf_counter() - start) * 1000.0
        if crawler:
            response.headers["X-AI-Crawler-Detected"] = "true"
            log.info(
                "ai_crawler hit: crawler=%s method=%s path=%s status=%s "
                "dur=%.1fms",
                crawler, request.method, request.url.path,
                response.status_code, duration_ms)
            if settings.GA_MEASUREMENT_ID and settings.GA_API_SECRET:
                asyncio.create_task(send_ga_crawler_event(
                    crawler, request.url.path, request.method,
                    response.status_code, duration_ms))
        return response
