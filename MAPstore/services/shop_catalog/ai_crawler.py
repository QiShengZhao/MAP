"""Commerce-owned crawler classification, request marking and optional GA4 event.

The storefront must not import Thor's middleware or platform configuration.
GA credentials are Commerce process environment variables; when absent, no
external event is sent. The UA list remains an explicit Catalog policy.
"""

import asyncio
import hashlib
import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from MAPstore.core.config import settings

log = logging.getLogger("ai_crawler")

AI_CRAWLER_UAS: tuple[str, ...] = (
    "GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot",
    "Google-Extended", "Googlebot", "anthropic-ai", "CCBot",
    "Bytespider", "bingbot", "Baiduspider", "YandexBot",
    "DuckDuckBot", "Applebot",
)

_GA_MP_URL = "https://www.google-analytics.com/mp/collect"


def detect_ai_crawler(ua: str | None) -> str | None:
    """Longest matching User-Agent token wins, case-insensitively."""
    if not ua:
        return None
    low = ua.lower()
    hit: str | None = None
    for token in AI_CRAWLER_UAS:
        if token.lower() in low and (hit is None or len(token) > len(hit)):
            hit = token
    return hit


def _ga_credentials() -> tuple[str, str]:
    return (settings.COMMERCE_GA_MEASUREMENT_ID,
            settings.COMMERCE_GA_API_SECRET)


def _ga_client_id(crawler: str, path: str) -> str:
    digest = hashlib.sha256(f"{crawler}:{path}".encode()).hexdigest()
    return (f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-"
            f"{digest[16:20]}-{digest[20:32]}")


async def send_ga_crawler_event(crawler: str, path: str, method: str,
                                status: int, duration_ms: float) -> None:
    """Best-effort GA4 MP event, only when both Commerce GA keys are set."""
    measurement_id, api_secret = _ga_credentials()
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
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(
                _GA_MP_URL,
                params={"measurement_id": measurement_id,
                        "api_secret": api_secret},
                json=payload,
            )
    except Exception:
        # HTTP exception text can contain the GA API secret in the request URL.
        log.debug("Commerce GA AI-crawler event send failed (ignored)")


class AICrawlerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        crawler = detect_ai_crawler(request.headers.get("user-agent"))
        request.state.is_ai_crawler = crawler is not None
        request.state.ai_crawler_name = crawler

        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            if crawler:
                log.info(
                    "ai_crawler hit: crawler=%s method=%s path=%s status=500 "
                    "dur=%.1fms (error)", crawler, request.method,
                    request.url.path, (time.perf_counter() - start) * 1000.0)
            raise

        duration_ms = (time.perf_counter() - start) * 1000.0
        if crawler:
            response.headers["X-AI-Crawler-Detected"] = "true"
            log.info(
                "ai_crawler hit: crawler=%s method=%s path=%s status=%s "
                "dur=%.1fms", crawler, request.method, request.url.path,
                response.status_code, duration_ms)
            if all(_ga_credentials()):
                asyncio.create_task(send_ga_crawler_event(
                    crawler, request.url.path, request.method,
                    response.status_code, duration_ms))
        return response
