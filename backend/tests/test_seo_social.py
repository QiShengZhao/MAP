"""C7：社交爬虫走 SSR；浏览器仍拿 SPA 壳，但首包已含 og 标签。"""
from pathlib import Path

from app.infra.ai_crawler import AI_CRAWLER_UAS, detect_ai_crawler

# 复用 test_seo 的独立 SEO mini-app + 内存库
from test_seo import _seo_engine, client  # noqa: F401

SOCIAL_UAS = [
    "Twitterbot/1.0",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Facebot/1.0",
    "WhatsApp/2.23.1.76 A",
    "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/100.0.4896.127 "
    "Mobile Safari/537.36 MicroMessenger/8.0.2.1860(0x28000234)",
]

_SHOPFRONT_PUBLIC = (
    Path(__file__).resolve().parents[2]
    / "webfront" / "apps" / "shopfront" / "public"
)


def test_social_tokens_not_in_ai_crawler_uas():
    """社交 UA 不得写入 AI_CRAWLER_UAS（那份列表喂给 GA AI 爬虫指标）。"""
    forbidden = (
        "Twitterbot", "facebookexternalhit", "Facebot",
        "WhatsApp", "MicroMessenger",
    )
    listed = {t.lower() for t in AI_CRAWLER_UAS}
    for token in forbidden:
        assert token.lower() not in listed, token
        assert detect_ai_crawler(token) is None, token


def test_social_ua_store_home_is_ssr_with_og_title(client):
    """社交爬虫访问 /store/ 拿到与 Google 相同的 SSR 壳，且含 og:title。"""
    for ua in SOCIAL_UAS:
        r = client.get("/store/", headers={"User-Agent": ua})
        assert r.status_code == 200, ua
        assert "og:title" in r.text, ua
        assert "Featured Products" in r.text, ua
        assert '<div class="grid">' in r.text, ua
        assert 'id="root"' not in r.text, ua


def test_googlebot_ssr_home_has_og_title(client):
    """搜索爬虫 SSR 首页同样带 og:title（不依赖 React）。"""
    r = client.get("/store/", headers={
        "User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1; "
                      "+http://www.google.com/bot.html)",
    })
    assert r.status_code == 200
    assert "Featured Products" in r.text
    assert "og:title" in r.text
    assert "og:description" in r.text
    assert "og:image" in r.text


def test_browser_ua_spa_already_has_og_meta(client):
    """浏览器仍是 SPA 壳（有 React root），但首包 HTML 已含 og 标签。"""
    r = client.get("/store/", headers={"User-Agent": "Mozilla/5.0 Chrome/120"})
    assert r.status_code == 200
    assert 'id="root"' in r.text
    assert "Featured Products" not in r.text
    assert "og:title" in r.text
    assert "og:description" in r.text
    assert "og:image" in r.text


def test_social_ua_product_page_has_og_title(client):
    """社交爬虫抓商品页也能直接读到 og:title。"""
    r = client.get("/product/p-seo-1", headers={"User-Agent": "Twitterbot/1.0"})
    assert r.status_code == 200
    assert "og:title" in r.text
    assert "Wireless Noise Cancelling Headphones" in r.text


def test_shopfront_public_does_not_steal_robots_or_sitemap():
    """前端 public/ 不得再放 robots.txt / sitemap.xml（权威在后端 routes_seo）。"""
    assert not (_SHOPFRONT_PUBLIC / "robots.txt").exists()
    assert not (_SHOPFRONT_PUBLIC / "sitemap.xml").exists()
