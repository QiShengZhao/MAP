"""Commerce 商城社交分享爬虫 UA（微信 / Twitter / Facebook / WhatsApp）。

与 `AI_CRAWLER_UAS` 分开维护：社交爬虫需要与搜索引擎相同的 SSR 壳
（无 JS 也能读到 og:title），但不得计入 GA AI-crawler 指标。
"""

SOCIAL_CRAWLER_UAS: tuple[str, ...] = (
    "Twitterbot",
    "facebookexternalhit",
    "Facebot",
    "WhatsApp",
    "MicroMessenger",
)


def detect_social_crawler(ua: str | None) -> str | None:
    """返回命中的社交爬虫名（最长片段优先），非社交爬虫返回 None。"""
    if not ua:
        return None
    low = ua.lower()
    hit: str | None = None
    for token in SOCIAL_CRAWLER_UAS:
        if token.lower() in low and (hit is None or len(token) > len(hit)):
            hit = token
    return hit
