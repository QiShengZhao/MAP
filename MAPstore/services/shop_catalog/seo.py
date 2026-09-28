"""SEO 基础配置与结构化数据（JSON-LD）。

路由：
- /sitemap.xml       动态生成：商品页 + 核心页，lastmod 与商品 updated_at 同步
- /llms.txt          纯文本站点摘要（供 AI 模型直接读取，五段结构，随商品/指南自动更新）
- /product/{slug}    SSR 商品详情页（旧 /product/{id} 301 到当前 slug）：Organization + BreadcrumbList + Product（含
                    hasVariant/aggregateRating），title/description/canonical/og
- /products          SSR 商品列表页：Organization + BreadcrumbList + ItemList
- /store/            注入 Organization + BreadcrumbList（React SPA 首页）

结构化数据原则：所有字段与页面可见内容同源（同一数据源渲染），
无真实数据的字段（gtin/mpn/社交链接等）一律省略，禁止虚假标记。
llms.txt 同理：仅输出数据库中真实存在的分类/商品/指南/内容页，不编造。
"""
import html as html_mod
import json
import mimetypes
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select

from MAPstore.core.config import settings
from MAPstore.backend.domain.catalog_models import Product, ProductReview, ProductVariant, ShopCategory
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import CATALOG
from MAPstore.core.cache import cached
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
router = APIRouter(tags=["seo"])
get_db = get_db_for(CATALOG)

# 站点可索引的核心静态页（React 商城前台的动态路由由 SPA 内 SEO 注入）
CORE_PAGES = [
    ("/store/", "MAP Shop · 青花瓷跨境商城"),
    ("/products", "All Products"),
    ("/site/", "MAP · AI Product Family"),
    ("/pricing/", "Pricing"),
    ("/privacy/", "Privacy Policy"),
    ("/terms/", "Terms of Service"),
]

_TITLE_MAX, _DESC_MAX = 60, 160
STORE_NAME = "MAP Shop"
STORE_EMAIL = "support@metaflowing.com"   # 与商城前台页面展示的客服邮箱一致
# Core site pages remain owned by the backend; the commerce storefront is
# owned by MAPstore and must not read the removed backend/app/static/store tree.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_MAPSTORE_STATIC = _REPO_ROOT / "MAPstore" / "static"
_ROBOTS = _MAPSTORE_STATIC / "robots.txt"
_JSONLD_HOOK = "<!--SEO_JSON_LD-->"       # 静态首页注入占位符
_CACHE_TTL = 60.0                          # 商品/列表/分类只读数据缓存（秒）


@router.get("/robots.txt", include_in_schema=False)
@router.head("/robots.txt", include_in_schema=False)
async def commerce_robots():
    if not _ROBOTS.is_file():
        raise HTTPException(404, "robots policy not found")
    return FileResponse(_ROBOTS, media_type="text/plain")

# AI 爬虫 UA 与 Catalog 中间件使用 Commerce 自有单一事实源。
# 社交爬虫另册：要 SSR 壳，但不进 AI_CRAWLER_UAS / GA AI 指标
from MAPstore.services.shop_catalog.ai_crawler import detect_ai_crawler
from MAPstore.services.shop_catalog.social_crawler import detect_social_crawler

_STORE_OG_TITLE = "MAP Shop · 青花瓷跨境商城"
_STORE_OG_DESC = (
    "MAP cross-border store: first-party physical goods, "
    "US shipping, live tracking, and import charges disclosed at checkout."
)


def _is_bot(request: Request) -> bool:
    ua = request.headers.get("user-agent")
    return (detect_ai_crawler(ua) is not None
            or detect_social_crawler(ua) is not None)


def _store_og_image(base: str) -> str:
    return f"{base}/store/og-default.svg"


def _store_og_html(base: str) -> str:
    """首页 og 标签（SSR 与 SPA 注入同源）。"""
    e = html_mod.escape
    return (
        f'<meta property="og:type" content="website">\n'
        f'<meta property="og:title" content="{e(_STORE_OG_TITLE)}">\n'
        f'<meta property="og:description" content="{e(_STORE_OG_DESC)}">\n'
        f'<meta property="og:url" content="{e(base)}/store/">\n'
        f'<meta property="og:image" content="{e(_store_og_image(base))}">\n'
        f'<meta name="twitter:card" content="summary_large_image">\n'
    )


def _upsert_meta(html: str, attr: str, name: str, content: str) -> str:
    """替换或插入 <meta {attr}="name" content="...">，保证首包即有。"""
    tag = f'<meta {attr}="{name}" content="{html_mod.escape(content)}">'
    pat = re.compile(
        rf'<meta\s+[^>]*{attr}=["\']{re.escape(name)}["\'][^>]*/?>',
        re.I,
    )
    if pat.search(html):
        return pat.sub(tag, html, count=1)
    return html.replace("</head>", f"{tag}\n</head>", 1)


def _upsert_title(html: str, title: str) -> str:
    tag = f"<title>{html_mod.escape(title)}</title>"
    if re.search(r"<title>.*?</title>", html, re.I | re.S):
        return re.sub(r"<title>.*?</title>", tag, html, count=1,
                      flags=re.I | re.S)
    return html.replace("</head>", f"{tag}\n</head>", 1)


def _clip(text: str, limit: int) -> str:
    """按字符截断并加省略号，避免破坏多字节字符。"""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _local_name(p: Product, lang: str = "") -> str:
    """商品显示名：多语言 names 优先（按 lang 归一命中），回退 name。"""
    if lang:
        from MAPstore.services.shop_catalog.api import _localized
        return _localized(getattr(p, "names", None), lang, p.name or "Product")
    names = p.names or {}
    return names.get("en") or names.get("zh") or p.name or "Product"


def _local_desc(p: Product, lang: str = "") -> str:
    """商品描述：多语言 descriptions 优先（按 lang 归一命中），回退 description。"""
    if lang:
        from MAPstore.services.shop_catalog.api import _localized
        return _localized(getattr(p, "descriptions", None), lang,
                          p.description or "")
    descriptions = p.descriptions or {}
    return (descriptions.get("en") or descriptions.get("zh")
            or p.description or "")


def _product_url_slug(p: Product) -> str:
    """商品 URL 段：有 slug 用 slug，否则回落 id（存量未回填行）。"""
    s = (getattr(p, "slug", None) or "").strip()
    return s or str(p.id)


# hreflang 交替链接的规范语种码（22 语 + x-default 指向无 lang 默认页）
_HREFLANG_LOCALES = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es",
                     "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th",
                     "vi", "id", "hi", "ms", "he"]


def _hreflang_html(base_url: str, page_url: str, has_query: bool) -> str:
    """hreflang 交替链接：22 语 URL（?lang= 或 &lang=）+ x-default。"""
    sep = "&" if has_query else "?"
    links = [f'<link rel="alternate" hreflang="x-default" href="{page_url}" />']
    for code in _HREFLANG_LOCALES:
        links.append(f'<link rel="alternate" hreflang="{code}" '
                     f'href="{page_url}{sep}lang={code}" />')
    return "".join(links)


def _base_url() -> str:
    return settings.PUBLIC_BASE_URL.rstrip("/")


async def _platform_tenant_id(db) -> str:
    """Resolve the platform storefront through the platform service boundary."""
    return await platform_client.platform_tenant_id(db)


async def _resolve_shop_id(db, shop: str | None) -> str:
    """Resolve a public shop handle without querying platform-owned tables."""
    key = (shop or "").strip()
    if not key or key.lower() in {"platform", "self"}:
        return await _platform_tenant_id(db)
    if len(key) == 36:
        row = await platform_client.seller_shop_by_tenant(key, db=db)
    else:
        row = await platform_client.seller_shop_by_slug(key, db=db)
    if row.get("status") != "active" or not row.get("tenant_id"):
        raise HTTPException(404, "shop not found or inactive")
    return str(row["tenant_id"])


def _variant_label(v) -> str:
    """变体规格标签：options 值拼接（与前台展示一致），如 'Black · M'。"""
    opts = v.options or {}
    return " · ".join(str(x) for x in opts.values() if str(x)) or v.sku


async def _load_variants(db, product_ids: list[str]) -> dict[str, list]:
    """Load Catalog-owned active variants through the Catalog session."""
    if not product_ids:
        return {}
    rows = (await db.scalars(select(ProductVariant).where(
        ProductVariant.product_id.in_(product_ids),
        ProductVariant.active.is_(True)).order_by(
            ProductVariant.sort_order, ProductVariant.sku))).all()
    grouped: dict[str, list] = {}
    for row in rows:
        grouped.setdefault(row.product_id, []).append(row)
    return grouped


def _ld_scripts(schemas: list[dict]) -> str:
    """多个 JSON-LD 对象渲染为独立 <script> 块（每个均带 @context）。"""
    return "\n".join(
        f'<script type="application/ld+json">{json.dumps(s, ensure_ascii=False)}</script>'
        for s in schemas if s
    )


# --------------------------------------------------------------------------
# 结构化数据构造（数据与页面同源）
# --------------------------------------------------------------------------
def _org_schema(base: str, name: str = STORE_NAME) -> dict:
    """Organization：name/url/logo/sameAs(可选)/contactPoint。"""
    org = {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": name,
        "url": f"{base}/store/",
        "logo": f"{base}/store/favicon.svg",
        "contactPoint": {
            "@type": "ContactPoint",
            "contactType": "customer service",
            "email": STORE_EMAIL,
            "availableLanguage": "en",
        },
    }
    if settings.SEO_SOCIAL_LINKS:      # 仅配置了真实社交链接才输出
        org["sameAs"] = settings.SEO_SOCIAL_LINKS
    return org


def _breadcrumb(items: list[tuple[str, str]]) -> dict:
    """BreadcrumbList：[(名称, url), ...] 层级路径。"""
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": n, "item": u}
            for i, (n, u) in enumerate(items)
        ],
    }


def _product_schema(p: Product, base: str, page_url: str, name: str, desc: str,
                    price: float, in_stock: bool, image: str,
                    rating: dict | None, variants: list) -> dict:
    """Product：name/description/brand/sku/offers/image + 真实可选字段。"""
    schema: dict = {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": name,
        "description": desc,
        "sku": str(p.id),               # 商品唯一标识（页面 URL/API 同用，真实）
        "brand": {"@type": "Brand", "name": STORE_NAME},
        "image": [image] if image else [],
        "url": page_url,
        "offers": {
            "@type": "Offer",
            "priceCurrency": p.currency or "USD",
            "price": f"{price:.2f}",
            "availability": ("https://schema.org/InStock" if in_stock
                             else "https://schema.org/OutOfStock"),
            "url": page_url,
        },
    }
    if rating and rating.get("count"):
        schema["aggregateRating"] = {
            "@type": "AggregateRating",
            "ratingValue": f"{rating['average']:.1f}",
            "reviewCount": str(rating["count"]),
        }
    if variants:                        # 变体商品：hasVariant 关联各规格
        schema["hasVariant"] = []
        for v in variants:
            v_price = (v.price_cents or p.price_cents) / 100
            v_in_stock = (v.stock or 0) > 0
            schema["hasVariant"].append({
                "@type": "Product",
                "name": f"{name} — {_variant_label(v)}",
                "sku": v.sku,
                "image": v.image_url or image,
                "offers": {
                    "@type": "Offer",
                    "priceCurrency": p.currency or "USD",
                    "price": f"{v_price:.2f}",
                    "availability": ("https://schema.org/InStock" if v_in_stock
                                     else "https://schema.org/OutOfStock"),
                    "url": page_url,    # 变体无独立页面，指向商品页
                },
            })
    return schema


# --------------------------------------------------------------------------
# 内容结构：TL;DR / Key Specs / FAQ / 内链（全部数据驱动，不编造）
# --------------------------------------------------------------------------
def _tldr(p: Product, name: str, cat_name: str, desc: str) -> str:
    """结论先行 TL;DR：真实字段拼装 + 描述前 150 字。"""
    weight = f"weighting {p.weight_g}g" if p.weight_g else "lightweight"
    stock = (f"{p.stock} units in stock" if (p.stock or 0) > 0
             else "currently out of stock")
    head = (f"{name} is a {cat_name or 'cross-border'} product priced at "
            f"${(p.price_cents or 0) / 100:.2f}, {weight}, with {stock}.")
    body = _clip(desc, 150)
    return f"{head} {body}".strip()


def _key_specs(p: Product, cat_name: str, variants: list,
               rating: dict | None) -> list[tuple[str, str]]:
    """Key Specs：仅输出有真实数据的规��。"""
    rows: list[tuple[str, str]] = [
        ("Price", f"${(p.price_cents or 0) / 100:.2f} {p.currency or 'USD'}"),
        ("Category", cat_name or "—"),
        ("Weight", f"{p.weight_g}g" if p.weight_g else "—"),
        ("Availability", f"{p.stock or 0} in stock"),
        ("SKU", str(p.id)),
    ]
    if variants:
        rows.append(("Variants", f"{len(variants)} options"))
    if rating and rating.get("count"):
        rows.append(("Rating", f"★ {rating['average']:.1f} "
                                f"({rating['count']} reviews)"))
    if p.battery:
        rows.append(("Battery", "Contains battery (shipping restrictions apply)"))
    if p.certifications:
        rows.append(("Certifications", ", ".join(str(c) for c in p.certifications)))
    return rows


# 店铺级真实政策 FAQ（商品页与指南页共用）
_FAQ = [
    ("How long does shipping take?",
     "We currently ship to United States addresses with live tracking. "
     "Availability and delivery time are shown by the shipping quote at checkout."),
    ("Which payment methods do you accept?",
     "We accept secure online payments with major credit and debit cards "
     "through our payment provider at checkout."),
    ("Can I return or exchange a product?",
     "Yes. You can request a return through the order page; our RMA process "
     "handles refunds and exchanges once the item is received back."),
    ("Are import duties and taxes included?",
     "Our launch default is DDU/DAP: import duties, taxes, and brokerage are not "
     "collected at checkout and may be collected by the carrier on delivery."),
    ("How do I track my order?",
     "Use the order lookup on the store (order number + email) or the live "
     "tracking link sent to your email after dispatch."),
    ("Do you ship internationally?",
     "We currently ship to United States addresses. Shipping availability and "
     "the quote are confirmed at checkout before payment."),
    ("How do I contact support?",
     "Email us at support@metaflowing.com and our team will reply within "
     "one business day."),
]


def _faq_html() -> str:
    """FAQ 语义化 HTML：<details>/<summary> + schema.org Question/Answer。"""
    blocks = []
    for q, a in _FAQ:
        blocks.append(
            '<details class="faq-item" itemscope="" '
            'itemprop="mainEntity" itemtype="https://schema.org/Question">'
            f'<summary itemprop="name">{html_mod.escape(q)}</summary>'
            '<div itemprop="acceptedAnswer" itemscope="" '
            'itemtype="https://schema.org/Answer">'
            f'<div itemprop="text">{html_mod.escape(a)}</div>'
            "</div></details>"
        )
    return "".join(blocks)


def _faq_ld() -> dict:
    """FAQPage JSON-LD（与 _faq_html 同源）。"""
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q,
             "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in _FAQ
        ],
    }


# --------------------------------------------------------------------------
# /sitemap.xml
# --------------------------------------------------------------------------
@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap_xml(db=Depends(get_db)):
    ptid = await _platform_tenant_id(db)

    async def _load():
        products = (await db.scalars(select(Product).where(
            Product.tenant_id == ptid, Product.active.is_(True)))).all()
        cats = (await db.scalars(select(ShopCategory).where(
            ShopCategory.tenant_id == ptid,
            ShopCategory.active.is_(True)))).all()
        return products, cats

    products, cats = await cached(f"seo:sitemap:{ptid}", _CACHE_TTL, _load)
    base = _base_url()

    def _iso(dt) -> str:
        if isinstance(dt, datetime):
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%d")
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    urls = []
    for p in products:
        urls.append(
            f"  <url>\n"
            f"    <loc>{base}/product/{quote(_product_url_slug(p))}</loc>\n"
            f"    <lastmod>{_iso(p.updated_at)}</lastmod>\n"
            f"    <changefreq>weekly</changefreq>\n"
            f"    <priority>0.8</priority>\n"
            f"  </url>"
        )
    # 分类页 + 购买指南页（SSR 可索引）
    for c in cats:
        urls.append(
            f"  <url>\n"
            f"    <loc>{base}/category/{quote(c.slug)}</loc>\n"
            f"    <lastmod>{_iso(c.updated_at)}</lastmod>\n"
            f"    <changefreq>weekly</changefreq>\n"
            f"    <priority>0.7</priority>\n"
            f"  </url>"
        )
        urls.append(
            f"  <url>\n"
            f"    <loc>{base}/guides/{quote(c.slug)}</loc>\n"
            f"    <lastmod>{_iso(c.updated_at)}</lastmod>\n"
            f"    <changefreq>weekly</changefreq>\n"
            f"    <priority>0.7</priority>\n"
            f"  </url>"
        )
    for path, _name in CORE_PAGES:
        urls.append(
            f"  <url>\n"
            f"    <loc>{base}{path}</loc>\n"
            f"    <lastmod>{datetime.now(timezone.utc).strftime('%Y-%m-%d')}</lastmod>\n"
            f"    <changefreq>weekly</changefreq>\n"
            f"    <priority>0.6</priority>\n"
            f"  </url>"
        )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls) + "\n</urlset>\n"
    )
    return Response(content=body, media_type="application/xml")


# --------------------------------------------------------------------------
# /llms.txt  纯文本站点摘要（供 AI 模型直接读取；遵循 llms.txt 思路但用纯文本，
#            不使用 HTML/Markdown。内容从 DB 实时生成，上架新品/发指南即自动更新）
# --------------------------------------------------------------------------
@router.get("/llms.txt", include_in_schema=False)
async def llms_txt(db=Depends(get_db)):
    ptid = await _platform_tenant_id(db)

    async def _load():
        cats = (await db.scalars(select(ShopCategory).where(
            ShopCategory.tenant_id == ptid, ShopCategory.active.is_(True)
        ).order_by(ShopCategory.sort_order))).all()
        products = (await db.scalars(select(Product).where(
            Product.tenant_id == ptid, Product.active.is_(True)))).all()
        rrows = (await db.execute(select(
            ProductReview.product_id, func.avg(ProductReview.rating),
            func.count()).where(
            ProductReview.tenant_id == ptid,
            ProductReview.status == "published")
            .group_by(ProductReview.product_id))).all()
        rated = {pid: (round(float(avg), 1), int(cnt))
                 for pid, avg, cnt in rrows}
        return cats, products, rated

    cats, products, rated = await cached(f"seo:llms:{ptid}", _CACHE_TTL, _load)
    base = _base_url()

    out = []
    # 第一部分：站名 + 一句话简介
    out.append(f"{STORE_NAME} — US storefront for first-party audio, computing "
               f"accessories and home-office gear with tracked delivery.")
    out.append("")
    # 第二部分：品牌介绍（纯文本，100-150 字）
    out.append(
        f"{STORE_NAME} offers first-party audio, computing and home-office "
        f"goods for US delivery, with tracking and import charges disclosed "
        f"at checkout.")
    out.append("")
    # 第三部分：核心产品分类（名称 + 链接 + 一句话说明）
    out.append("Product Categories")
    for c in cats:
        cdesc = (c.description or "").strip() or f"{c.name} products curated by MAP Shop."
        out.append(f"- {c.name}: {base}/category/{quote(c.slug)} — {_clip(cdesc, 120)}")
    out.append("")
    # 第四部分：最有价值的商品（按评分/评价数/库存取前 10，链接直达详情页）
    out.append("Featured Products")
    ranked = sorted(
        products,
        key=lambda p: (rated.get(p.id, (0, 0))[0],
                       rated.get(p.id, (0, 0))[1], p.stock),
        reverse=True)
    for p in ranked[:10]:
        avg, cnt = rated.get(p.id, (0, 0))
        tag = f" (Rated {avg} from {cnt} verified reviews)" if cnt else ""
        out.append(
            f"- {_local_name(p)}: {base}/product/{quote(_product_url_slug(p))} — "
            f"{_clip(_local_desc(p) or _local_name(p), 110)}{tag}")
    out.append("")
    # 第五部分：核心内容页面（仅列出真实存在的页面，不编造 About/Help 等不存在的路由）
    out.append("Content & Guides")
    for c in cats:
        out.append(f"- 2026 Best {c.name} Buying Guide: {base}/guides/{quote(c.slug)}")
    out.append(f"- Store Home: {base}/store/")
    out.append(f"- All Products: {base}/products")
    for path, name in CORE_PAGES:
        if path in ("/store/", "/products", "/site/"):
            continue
        out.append(f"- {name}: {base}{path}")
    out.append(f"- Store Policy FAQ: see the FAQ section on any product detail page "
               f"(shipping, payment, returns, duties, tracking, international, support)")
    out.append(f"- Sitemap: {base}/sitemap.xml")
    out.append(f"- robots.txt: {base}/robots.txt")
    out.append("")
    out.append("This file is regenerated automatically from the live catalog "
               "whenever products or buying guides change.")

    body = "\n".join(out) + "\n"
    return Response(content=body, media_type="text/plain; charset=utf-8")


# --------------------------------------------------------------------------
# /product/{slug}  商品详情 SSR 页（SEO；旧 id URL 301）
# --------------------------------------------------------------------------
@router.get("/product/{product_id}", response_class=HTMLResponse,
            include_in_schema=False)
async def product_seo_page(product_id: str, shop: str | None = None,
                           lang: str | None = Query(None),
                           db=Depends(get_db)):
    """商品详情 SSR 页（SEO）。shop 指定店铺（缺省平台默认店铺），
    商品须属于该店铺——商家店铺商品同样可获得独立收录页。"""
    from MAPstore.services.shop_catalog.api import _localized

    shop_id = await _resolve_shop_id(db, shop)

    async def _load():
        return (await db.scalars(select(Product).where(
            Product.tenant_id == shop_id, Product.id == product_id,
            Product.active.is_(True)))).first() or (
            await db.scalars(select(Product).where(
                Product.tenant_id == shop_id, Product.slug == product_id,
                Product.active.is_(True)))).first()

    p = await cached(f"seo:product:{shop_id}:{product_id}", _CACHE_TTL, _load)
    if not p:
        raise HTTPException(status_code=404, detail="Product not found")

    dest = _product_url_slug(p)
    if product_id == p.id and dest != p.id:
        loc = f"/product/{quote(dest)}"
        if shop:
            loc += f"?shop={quote(shop)}"
        return RedirectResponse(url=loc, status_code=301)

    base = _base_url()
    page_url = f"{base}/product/{quote(dest)}" + (f"?shop={quote(shop)}" if shop else "")
    name = _local_name(p, lang)
    desc = _local_desc(p, lang) or f"{name} — first-party cross-border product with US shipping and import charges disclosed at checkout."
    title = _clip(name, _TITLE_MAX - len(" | MAP Shop") - 1) + " | MAP Shop"
    if len(title) > _TITLE_MAX:
        title = _clip(name, _TITLE_MAX)
    description = _clip(desc, _DESC_MAX)
    price = p.price_cents / 100
    in_stock = (p.stock or 0) > 0
    image = p.image_url or ""

    # 真实评价聚合（仅 published 评价）+ 变体（均缓存 60s）
    async def _rating():
        row = (await db.execute(
            select(func.avg(ProductReview.rating), func.count()).where(
                ProductReview.product_id == p.id,
                ProductReview.status == "published"))).first()
        return ({"average": round(float(row[0] or 0), 2), "count": int(row[1] or 0)}
                if row and row[1] else None)

    async def _variants():
        return (await _load_variants(db, [p.id])).get(p.id, [])

    rating = await cached(f"seo:rating:{p.id}", _CACHE_TTL, _rating)
    variants = await cached(f"seo:variants:{p.id}", _CACHE_TTL, _variants)

    # 分类名 + 同分类相关商品（内链用，均缓存，按商品所属店铺）
    async def _cat_related():
        cat = (await db.scalars(select(ShopCategory).where(
            ShopCategory.tenant_id == shop_id, ShopCategory.id == p.category_id,
            ShopCategory.active.is_(True)))).first()
        related = []
        if p.category_id:
            related = (await db.scalars(select(Product).where(
                Product.tenant_id == shop_id, Product.active.is_(True),
                Product.category_id == p.category_id,
                Product.id != p.id)
                .order_by(Product.created_at.desc()).limit(3))).all()
        return cat, related

    cat, related = await cached(f"seo:related:{p.id}", _CACHE_TTL, _cat_related)
    cat_name = (_localized(getattr(cat, "names", None), lang, cat.name)
                if cat else "")

    ld = _ld_scripts([
        _org_schema(base),
        _breadcrumb([
            ("Home", f"{base}/store/"),
            ("All Products", f"{base}/products"),
            (name, page_url),
        ]),
        _product_schema(p, base, page_url, name, desc, price, in_stock,
                        image, rating, variants),
        _faq_ld(),
    ])

    e = html_mod.escape
    # LCP 优化：主图为首屏关键元素 → eager + fetchpriority=high，不懒加载
    img = (f'<img src="{e(image)}" alt="{e(name)}" fetchpriority="high" '
           f'style="max-width:420px;width:100%;border-radius:12px;margin:16px 0">'
           if image else "")
    stock_badge = ("<span style=\"color:#16a34a\">In stock</span>" if in_stock
                   else "<span style=\"color:#dc2626\">Out of stock</span>")
    variant_html = ""
    if variants:
        chips = "".join(
            f'<span class="chip">{e(_variant_label(v))} · '
            f'{((v.price_cents or p.price_cents) / 100):.2f} {e(p.currency or "USD")}</span>'
            for v in variants)
        variant_html = (f'<h2>Variants</h2><div>{chips}</div>')

    # TL;DR（结论先行，真实数据）+ Key Specs 表格
    tldr = _tldr(p, name, cat_name, desc)
    specs = "".join(
        f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in _key_specs(
            p, cat_name, variants, rating))

    # 内部链接（描述性锚文本，深度 Home→分类→商品 = 3 次点击内）
    links = []
    if cat:
        links.append(f'<a href="/category/{quote(cat.slug)}" '
                     f'class="ilink">More {e(cat.name)} products</a>')
    if cat:
        links.append(f'<a href="/guides/{quote(cat.slug)}" class="ilink">'
                     f'2026 Best {e(cat.name)} Buying Guide</a>')
    for r in related:
        links.append(f'<a href="/product/{quote(_product_url_slug(r))}" class="ilink">'
                     f'Compare with {e(_local_name(r))}</a>')
    links_html = "".join(links)
    related_ld = [
        {"@type": "ListItem", "position": i + 1,
         "name": _local_name(r),
         "url": f"{base}/product/{quote(_product_url_slug(r))}"}
        for i, r in enumerate(related)]
    # 相关商品 JSON-LD（ItemList，内链同源）
    if related_ld:
        ld += "\n" + _ld_scripts([{
            "@context": "https://schema.org", "@type": "ItemList",
            "itemListElement": related_ld}])

    hreflang_html = _hreflang_html(base, page_url, bool(shop))

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{e(title)}</title>
<meta name="description" content="{e(description)}">
<link rel="canonical" href="{e(page_url)}">
{hreflang_html}
<meta name="robots" content="index,follow">
<meta property="og:type" content="product">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:url" content="{e(page_url)}">
<meta property="og:image" content="{e(image)}">
<meta name="twitter:card" content="summary_large_image">
{ld}
<style>
body{{font-family:system-ui,-apple-system,sans-serif;margin:0;background:#fafafa;color:#1a1a1a;line-height:1.6}}
header{{background:#19142D;color:#fff;padding:14px 24px}}
header a{{color:#fff;text-decoration:none;font-weight:600}}
nav.crumb{{max-width:720px;margin:18px auto 0;padding:0 20px;font-size:.85em;color:#888}}
nav.crumb a{{color:#E63A27;text-decoration:none}}
main{{max-width:720px;margin:24px auto;padding:0 20px}}
h1{{font-size:1.7em;margin:0 0 8px}}
h2{{font-size:1.15em;margin:22px 0 8px}}
.price{{font-size:1.3em;font-weight:700;color:#E63A27}}
.badge{{display:inline-block;margin-left:10px;font-size:.85em}}
.chip{{display:inline-block;background:#fff;border:1px solid #ddd;border-radius:8px;padding:4px 10px;margin:0 6px 6px 0;font-size:.9em}}
.tldr{{background:#fff7ed;border:1px solid #fed7aa;border-left:4px solid #E63A27;border-radius:8px;padding:12px 14px;margin:14px 0;font-size:.95em}}
table.specs{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #eee;border-radius:10px;font-size:.92em}}
table.specs th{{text-align:left;padding:8px 12px;background:#f6f6f6;width:34%;font-weight:600}}
table.specs td{{padding:8px 12px;border-top:1px solid #f0f0f0}}
.ilink{{display:inline-block;background:#fff;border:1px solid #ddd;border-radius:8px;padding:6px 12px;margin:0 8px 8px 0;color:#E63A27;text-decoration:none;font-size:.9em}}
details.faq-item{{background:#fff;border:1px solid #eee;border-radius:8px;padding:10px 14px;margin-bottom:8px}}
details.faq-item summary{{cursor:pointer;font-weight:600}}
details.faq-item[open] summary{{margin-bottom:6px;color:#E63A27}}
footer{{max-width:720px;margin:40px auto 24px;padding:0 20px;color:#888;font-size:.9em}}
</style>
</head>
<body>
<header><a href="/store/">← MAP Shop</a></header>
<nav class="crumb"><a href="/store/">Home</a> › <a href="/products">All Products</a> › {e(name)}</nav>
<main>
  <article>
    <h1>{e(name)}</h1>
    <p><span class="price">{price:.2f} {e(p.currency or 'USD')}</span> <span class="badge">{stock_badge}</span></p>
    {img}
    <div class="tldr"><strong>TL;DR:</strong> {e(tldr)}</div>
    <h2>Key Specs</h2>
    <table class="specs">{specs}</table>
    <h2>About this product</h2>
    <p>{e(description)}</p>
    {variant_html}
    <h2>Related</h2>
    <div>{links_html}</div>
    <h2>FAQ</h2>
    {_faq_html()}
  </article>
</main>
<footer>MAP Shop · Cross-border store</footer>
</body>
</html>"""
    return HTMLResponse(html)


# --------------------------------------------------------------------------
# /shop/{slug}  商家店铺主页 SSR（SEO，Organization + ItemList）
# --------------------------------------------------------------------------
@router.get("/shop/{slug}", response_class=HTMLResponse,
            include_in_schema=False)
async def shop_seo_page(slug: str, lang: str | None = Query(None),
                        db=Depends(get_db)):
    """商家店铺主页：店招 + 在售商品网格；Organization/ItemList JSON-LD。
    仅 active 店铺可被访问；平台默认店铺 slug 为 platform。"""
    from MAPstore.services.shop_catalog.api import _localized
    shop = await platform_client.seller_shop_by_slug(slug, db=db)
    if not shop.get("exists") or shop.get("status") != "active":
        raise HTTPException(status_code=404, detail="Shop not found")

    async def _load():
        return (await db.scalars(select(Product).where(
            Product.tenant_id == shop["tenant_id"], Product.active.is_(True))
            .order_by(Product.created_at.desc()).limit(100))).all()

    rows = await cached(f"seo:shop:{shop['id']}", _CACHE_TTL, _load)
    base = _base_url()
    shop_url = f"{base}/shop/{quote(shop['store_slug'])}"
    store_name = _localized(shop.get("store_names"), lang,
                            shop["store_name"])

    list_items = []
    for i, p in enumerate(rows):
        name = _local_name(p)
        url = f"{base}/product/{quote(_product_url_slug(p))}?shop={quote(shop['store_slug'])}"
        price = (p.price_cents or 0) / 100
        list_items.append({
            "@type": "ListItem", "position": i + 1, "name": name, "url": url,
            "item": {"@type": "Product", "name": name, "url": url,
                     "offers": {"@type": "Offer", "price": f"{price:.2f}",
                                "priceCurrency": p.currency or "USD"}},
        })
    cards = "".join(_card_html(p) for p in rows)
    logo = shop.get("store_logo") or f"{base}/store/favicon.svg"

    ld = _ld_scripts([
        {"@context": "https://schema.org", "@type": "Organization",
         "name": store_name, "url": shop_url, "logo": logo,
         "description": _clip(shop.get("description") or store_name, 160)},
        _breadcrumb([("Home", f"{base}/store/"),
                     (store_name, shop_url)]),
        {"@context": "https://schema.org", "@type": "ItemList",
         "itemListElement": list_items},
    ])
    title = _clip(store_name, _TITLE_MAX - len(" | MAP Shop") - 1) \
        + " | MAP Shop"
    desc = _clip(f"{store_name} — {len(rows)} products in store. "
                 f"{shop.get('description') or ''}", _DESC_MAX)
    hero = f"""
<div style="background:#19142D;color:#fff;padding:44px 24px;text-align:center">
  <img src="{html_mod.escape(logo)}" alt="{html_mod.escape(store_name)}"
       style="height:56px;border-radius:10px" loading="lazy">
  <h1 style="font-size:clamp(24px,3.6vw,38px);margin:14px 0 8px">{html_mod.escape(store_name)}</h1>
  <p style="color:rgba(255,255,255,.78);max-width:560px;margin:0 auto 18px">{html_mod.escape(shop.get('description') or '')}</p>
  <p style="margin:0"><a href="{base}/store/" style="color:#fff;background:#E63A27;border-radius:8px;padding:10px 22px;text-decoration:none;font-weight:600">Back to storefront →</a></p>
</div>"""
    hreflang_html = _hreflang_html(base, shop_url, False)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html_mod.escape(title)}</title>
<meta name="description" content="{html_mod.escape(desc)}">
<link rel="canonical" href="{html_mod.escape(shop_url)}">
{hreflang_html}
<meta name="robots" content="index,follow">
{ld}
<style>{_LIST_CSS}</style>
</head>
<body>
<header><a href="/store/">← MAP Shop</a> · <a href="/products">All Products</a></header>
{hero}
<main>
  <h2>Products in this store</h2>
  <div class="grid">{cards}</div>
</main>
<footer>MAP Shop · Cross-border store</footer>
</body>
</html>"""
    return HTMLResponse(html)


# --------------------------------------------------------------------------
# 列表卡片渲染（/products /category/{slug} /store SSR 首页共用）
# --------------------------------------------------------------------------
def _card_html(p: Product, eager: bool = False) -> str:
    """商品卡片 HTML：图片 lazy（首屏网格可 eager），数据与 JSON-LD 同源。"""
    name = _local_name(p)
    price = (p.price_cents or 0) / 100
    desc = _clip(_local_desc(p), 120)
    img = ""
    if p.image_url:
        lazy = "" if eager else 'loading="lazy" decoding="async"'
        img = (f'<img src="{html_mod.escape(p.image_url)}" '
               f'alt="{html_mod.escape(name)}" {lazy} '
               f'style="width:120px;height:120px;object-fit:cover;'
               f'border-radius:8px;flex:none">')
    return (
        f'<a href="/product/{quote(_product_url_slug(p))}" class="card">'
        f'{img}<div><strong>{html_mod.escape(name)}</strong>'
        f'<p class="dim">{html_mod.escape(desc)}</p>'
        f'<span class="price">{price:.2f} {html_mod.escape(p.currency or "USD")}</span>'
        f'</div></a>'
    )


_LIST_CSS = """body{font-family:system-ui,-apple-system,sans-serif;margin:0;background:#fafafa;color:#1a1a1a;line-height:1.6}
header{background:#19142D;color:#fff;padding:14px 24px}
header a{color:#fff;text-decoration:none;font-weight:600}
nav.crumb{max-width:860px;margin:18px auto 0;padding:0 20px;font-size:.85em;color:#888}
nav.crumb a{color:#E63A27;text-decoration:none}
main{max-width:860px;margin:24px auto;padding:0 20px}
h1{font-size:1.7em}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px;margin-top:18px}
.card{display:flex;gap:12px;background:#fff;border:1px solid #eee;border-radius:10px;padding:12px;text-decoration:none;color:inherit;align-items:flex-start}
.card .dim{color:#777;font-size:.85em;margin:4px 0}
.price{color:#E63A27;font-weight:700}
.hero{background:#19142D;color:#fff;padding:56px 24px;text-align:center}
.hero h1{font-size:clamp(28px,4vw,44px);margin:0 0 12px}
.hero p{color:rgba(255,255,255,.8);max-width:560px;margin:0 auto 22px}
.hero a{color:#fff;background:#E63A27;border-radius:8px;padding:10px 22px;text-decoration:none;font-weight:600}
.empty{color:#888;padding:40px 0}
footer{max-width:860px;margin:40px auto 24px;padding:0 20px;color:#888;font-size:.9em}"""


# --------------------------------------------------------------------------
# /products  商品列表 SSR 页（SEO，ItemList）
# --------------------------------------------------------------------------
@router.get("/products", response_class=HTMLResponse, include_in_schema=False)
async def products_seo_page(db=Depends(get_db)):
    ptid = await _platform_tenant_id(db)

    async def _load():
        return (await db.scalars(select(Product).where(
            Product.tenant_id == ptid, Product.active.is_(True))
            .order_by(Product.created_at.desc()).limit(100))).all()

    rows = await cached(f"seo:products:{ptid}", _CACHE_TTL, _load)
    base = _base_url()

    list_items = []
    for i, p in enumerate(rows):
        name = _local_name(p)
        url = f"{base}/product/{quote(_product_url_slug(p))}"
        price = (p.price_cents or 0) / 100
        list_items.append({
            "@type": "ListItem",
            "position": i + 1,
            "name": name,
            "url": url,
            "item": {
                "@type": "Product",
                "name": name,
                "url": url,
                "offers": {
                    "@type": "Offer",
                    "price": f"{price:.2f}",
                    "priceCurrency": p.currency or "USD",
                },
            },
        })
    cards = "".join(_card_html(p) for p in rows)

    ld = _ld_scripts([
        _org_schema(base),
        _breadcrumb([("Home", f"{base}/store/"),
                     ("All Products", f"{base}/products")]),
        {"@context": "https://schema.org", "@type": "ItemList",
         "itemListElement": list_items},
    ])
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>All Products | MAP Shop</title>
<meta name="description" content="Browse all products at MAP Shop: first-party cross-border goods with US shipping and import charges disclosed at checkout.">
<link rel="canonical" href="{base}/products">
<meta name="robots" content="index,follow">
{ld}
<style>{_LIST_CSS}</style>
</head>
<body>
<header><a href="/store/">← MAP Shop</a></header>
<nav class="crumb"><a href="/store/">Home</a> › All Products</nav>
<main>
  <h1>All Products</h1>
  <div class="grid">{cards}</div>
</main>
<footer>MAP Shop · Cross-border store</footer>
</body>
</html>"""
    return HTMLResponse(html)


# --------------------------------------------------------------------------
# /category/{slug}  分类商品 SSR 页（SEO，ItemList + Breadcrumb）
# --------------------------------------------------------------------------
@router.get("/category/{slug}", response_class=HTMLResponse,
            include_in_schema=False)
async def category_seo_page(slug: str, lang: str | None = Query(None),
                            db=Depends(get_db)):
    from MAPstore.services.shop_catalog.api import (_category_subtree_ids, _localized)

    ptid = await _platform_tenant_id(db)

    async def _load():
        cat = (await db.scalars(select(ShopCategory).where(
            ShopCategory.tenant_id == ptid, ShopCategory.slug == slug,
            ShopCategory.active.is_(True)))).first()
        if not cat:
            return None
        ids = await _category_subtree_ids(db, ptid, slug)
        rows = (await db.scalars(select(Product).where(
            Product.tenant_id == ptid, Product.active.is_(True),
            Product.category_id.in_(ids))
            .order_by(Product.created_at.desc()).limit(100))).all()
        return {"cat": cat, "rows": rows}

    data = await cached(f"seo:category:{ptid}:{slug}", _CACHE_TTL, _load)
    if not data:
        raise HTTPException(status_code=404, detail="Category not found")
    cat, rows = data["cat"], data["rows"]
    base = _base_url()
    cat_name = _localized(getattr(cat, "names", None), lang,
                          cat.name or slug)
    cat_url = f"{base}/category/{quote(slug)}"

    list_items = []
    for i, p in enumerate(rows):
        name = _local_name(p)
        url = f"{base}/product/{quote(_product_url_slug(p))}"
        price = (p.price_cents or 0) / 100
        list_items.append({
            "@type": "ListItem", "position": i + 1, "name": name, "url": url,
            "item": {"@type": "Product", "name": name, "url": url,
                     "offers": {"@type": "Offer", "price": f"{price:.2f}",
                                "priceCurrency": p.currency or "USD"}},
        })
    cards = "".join(_card_html(p) for p in rows)

    ld = _ld_scripts([
        _org_schema(base),
        _breadcrumb([("Home", f"{base}/store/"),
                     (cat_name, cat_url)]),
        {"@context": "https://schema.org", "@type": "ItemList",
         "itemListElement": list_items},
    ])
    title = _clip(cat_name, _TITLE_MAX - len(" | MAP Shop") - 1) + " | MAP Shop"
    desc = _clip(f"{cat_name} products at MAP Shop: first-party cross-border "
                 f"goods with US shipping and import charges disclosed at checkout.", _DESC_MAX)
    hreflang_html = _hreflang_html(base, cat_url, False)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html_mod.escape(title)}</title>
<meta name="description" content="{html_mod.escape(desc)}">
<link rel="canonical" href="{html_mod.escape(cat_url)}">
{hreflang_html}
<meta name="robots" content="index,follow">
{ld}
<style>{_LIST_CSS}</style>
</head>
<body>
<header><a href="/store/">← MAP Shop</a></header>
<nav class="crumb"><a href="/store/">Home</a> › {html_mod.escape(cat_name)}</nav>
<main>
  <h1>{html_mod.escape(cat_name)}</h1>
  <div class="grid">{cards}</div>
</main>
<footer>MAP Shop · Cross-border store</footer>
</body>
</html>"""
    return HTMLResponse(html)


# --------------------------------------------------------------------------
# /guides/{category_slug}  购买指南（数据驱动：对比表 + 评分 + 推荐理由）
# --------------------------------------------------------------------------
@router.get("/guides/{category_slug}", response_class=HTMLResponse,
            include_in_schema=False)
async def buying_guide_page(category_slug: str, lang: str | None = Query(None),
                            db=Depends(get_db)):
    from MAPstore.services.shop_catalog.api import (_category_subtree_ids, _localized)

    ptid = await _platform_tenant_id(db)

    async def _load():
        cat = (await db.scalars(select(ShopCategory).where(
            ShopCategory.tenant_id == ptid, ShopCategory.slug == category_slug,
            ShopCategory.active.is_(True)))).first()
        if not cat:
            return None
        ids = await _category_subtree_ids(db, ptid, category_slug)
        rows = (await db.scalars(select(Product).where(
            Product.tenant_id == ptid, Product.active.is_(True),
            Product.category_id.in_(ids))
            .order_by(Product.created_at.desc()).limit(50))).all()
        return cat, rows

    data = await cached(f"seo:guide:{ptid}:{category_slug}", _CACHE_TTL, _load)
    if not data:
        raise HTTPException(status_code=404, detail="Guide not found")
    cat, rows = data
    base = _base_url()
    cat_name = _localized(getattr(cat, "names", None), lang,
                          cat.name or category_slug)
    guide_url = f"{base}/guides/{quote(category_slug)}"

    # 数据驱动：每商品评分/评分人数（真实 published 评价）
    rated = {}
    if rows:
        agg = (await db.execute(
            select(ProductReview.product_id, func.avg(ProductReview.rating),
                   func.count()).where(
                ProductReview.product_id.in_([p.id for p in rows]),
                ProductReview.status == "published")
            .group_by(ProductReview.product_id))).all()
        rated = {pid: (round(float(a or 0), 1), int(c))
                 for pid, a, c in agg}

    # Top 3 推荐：有评分的按评分降序，未评分的按价格升序兜底
    scored = [p for p in rows if rated.get(p.id)]
    unscored = [p for p in rows if not rated.get(p.id)]
    scored.sort(key=lambda p: (rated[p.id][0], rated[p.id][1]), reverse=True)
    unscored.sort(key=lambda p: (p.price_cents or 0))
    ranked = scored + unscored

    def _row(p: Product) -> str:
        name = _local_name(p)
        avg, cnt = rated.get(p.id, (0, 0))
        score = f"★ {avg} ({cnt})" if cnt else "—"
        return (f"<tr><td><a href=\"/product/{quote(_product_url_slug(p))}\" "
                f"class=\"plink\">{html_mod.escape(name)}</a></td>"
                f"<td>${(p.price_cents or 0) / 100:.2f}</td>"
                f"<td>{score}</td>"
                f"<td>{html_mod.escape(f'{p.weight_g}g') if p.weight_g else '—'}</td>"
                f"<td>{p.stock or 0}</td></tr>")

    # 推荐理由 = 描述摘要（数据驱动，不编造）
    def _pick(p: Product) -> str:
        name = _local_name(p)
        avg, cnt = rated.get(p.id, (0, 0))
        reason = (_clip(_local_desc(p), 110) or
                  f"A {cat_name.lower()} with ${(p.price_cents or 0) / 100:.2f} "
                  f"price and {p.stock or 0} units in stock.")
        if cnt:
            reason += f" Rated {avg} from {cnt} verified reviews."
        return (f'<div class="pick"><h3>{html_mod.escape(name)} — '
                f'${(p.price_cents or 0) / 100:.2f}</h3>'
                f'<p>{html_mod.escape(reason)} '
                f'<a href="/product/{quote(_product_url_slug(p))}">View product →</a></p></div>')

    picks = "".join(_pick(p) for p in ranked[:3])
    table = ("<table class=\"specs\"><thead><tr><th>Product</th><th>Price</th>"
             "<th>Rating</th><th>Weight</th><th>Stock</th></tr></thead><tbody>"
             + "".join(_row(p) for p in ranked) + "</tbody></table>")

    list_items = [
        {"@type": "ListItem", "position": i + 1,
         "name": _local_name(p), "url": f"{base}/product/{quote(_product_url_slug(p))}"}
        for i, p in enumerate(ranked)]
    ld = _ld_scripts([
        _org_schema(base),
        _breadcrumb([("Home", f"{base}/store/"),
                     ("All Products", f"{base}/products"),
                     (f"2026 Best {cat_name} Buying Guide", guide_url)]),
        {"@context": "https://schema.org", "@type": "ItemList",
         "itemListElement": list_items},
        _faq_ld(),
    ])
    title = _clip(f"2026 Best {cat_name} Buying Guide",
                  _TITLE_MAX - len(" | MAP Shop") - 1) + " | MAP Shop"
    desc = _clip(f"Data-driven 2026 buying guide for {cat_name}: compare prices, "
                 f"ratings and specs of {len(ranked)} products with verified reviews.",
                 _DESC_MAX)
    hreflang_html = _hreflang_html(base, guide_url, False)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html_mod.escape(title)}</title>
<meta name="description" content="{html_mod.escape(desc)}">
<link rel="canonical" href="{html_mod.escape(guide_url)}">
{hreflang_html}
<meta name="robots" content="index,follow">
{ld}
<style>{_LIST_CSS}
table.specs{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #eee;border-radius:10px;font-size:.92em;margin:14px 0}}
table.specs th{{text-align:left;padding:8px 12px;background:#f6f6f6;font-weight:600}}
table.specs td{{padding:8px 12px;border-top:1px solid #f0f0f0}}
.plink{{color:#E63A27;text-decoration:none;font-weight:600}}
.pick{{background:#fff;border:1px solid #eee;border-left:4px solid #E63A27;border-radius:8px;padding:10px 14px;margin:10px 0}}
.pick h3{{margin:0 0 4px}}
.pick p{{margin:0;color:#555;font-size:.92em}}
.pick a{{color:#E63A27}}
details.faq-item{{background:#fff;border:1px solid #eee;border-radius:8px;padding:10px 14px;margin-bottom:8px}}
details.faq-item summary{{cursor:pointer;font-weight:600}}
</style>
</head>
<body>
<header><a href="/store/">← MAP Shop</a></header>
<nav class="crumb"><a href="/store/">Home</a> › <a href="/products">All Products</a> › {html_mod.escape(cat_name)}</nav>
<main>
  <h1>2026 Best {html_mod.escape(cat_name)} Buying Guide</h1>
  <p>{html_mod.escape(f'We ranked {len(ranked)} {cat_name.lower()} products by verified '
                      f'reviews and price to help you choose.')}</p>
  <h2>Top Picks</h2>
  {picks}
  <h2>Comparison Table</h2>
  {table}
  <h2>FAQ</h2>
  {_faq_html()}
  <p><a href="/category/{quote(category_slug)}">Browse all {html_mod.escape(cat_name)} →</a></p>
</main>
<footer>MAP Shop · Cross-border store</footer>
</body>
</html>"""
    return HTMLResponse(html)


# --------------------------------------------------------------------------
# /store/  首页：爬虫 → SSR 完整 HTML；浏览器 → 注入版 SPA
# --------------------------------------------------------------------------
async def _store_home_ssr(db) -> HTMLResponse:
    """AI 爬虫版首页：hero + 商品网格（完整 HTML，无 JS 依赖）。"""
    ptid = await _platform_tenant_id(db)

    async def _load():
        return (await db.scalars(select(Product).where(
            Product.tenant_id == ptid, Product.active.is_(True))
            .order_by(Product.created_at.desc()).limit(12))).all()

    rows = await cached(f"seo:home:{ptid}", _CACHE_TTL, _load)
    base = _base_url()

    list_items = []
    for i, p in enumerate(rows):
        name = _local_name(p)
        url = f"{base}/product/{quote(_product_url_slug(p))}"
        price = (p.price_cents or 0) / 100
        list_items.append({
            "@type": "ListItem", "position": i + 1, "name": name, "url": url,
            "item": {"@type": "Product", "name": name, "url": url,
                     "offers": {"@type": "Offer", "price": f"{price:.2f}",
                                "priceCurrency": p.currency or "USD"}},
        })
    cards = "".join(_card_html(p, eager=True) for p in rows)
    ld = _ld_scripts([
        _org_schema(base),
        _breadcrumb([("Home", f"{base}/store/")]),
        {"@context": "https://schema.org", "@type": "ItemList",
         "itemListElement": list_items},
    ])
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html_mod.escape(_STORE_OG_TITLE)}</title>
<meta name="description" content="{html_mod.escape(_STORE_OG_DESC)}">
<link rel="canonical" href="{base}/store/">
<meta name="robots" content="index,follow">
{_store_og_html(base)}
{ld}
<style>{_LIST_CSS}</style>
</head>
<body>
<header><a href="/store/">MAP Shop</a> · <a href="/products">All Products</a></header>
<div class="hero">
  <h1>Cross-Border Store</h1>
  <p>First-party goods · US shipping · Live tracking · Import charges disclosed</p>
  <p><a href="/products">Browse Products →</a></p>
</div>
<main>
  <h1>Featured Products</h1>
  <div class="grid">{cards}</div>
</main>
<footer>MAP Shop · Cross-border store</footer>
</body>
</html>"""
    return HTMLResponse(html)


def _inject_home(path: str, org_name: str) -> HTMLResponse:
    """读取静态首页，服务端注入 JSON-LD + document/og meta（不依赖 React hydrate）。"""
    file = _MAPSTORE_STATIC / path / "index.html"
    if not file.exists():
        raise HTTPException(status_code=404, detail="page not found")
    html = file.read_text(encoding="utf-8")
    base = _base_url()
    html = _upsert_title(html, _STORE_OG_TITLE)
    html = _upsert_meta(html, "name", "description", _STORE_OG_DESC)
    html = _upsert_meta(html, "property", "og:title", _STORE_OG_TITLE)
    html = _upsert_meta(html, "property", "og:description", _STORE_OG_DESC)
    html = _upsert_meta(html, "property", "og:image", _store_og_image(base))
    ld = _ld_scripts([
        _org_schema(base, org_name),
        _breadcrumb([("Home", f"{base}/store/")]),
    ])
    if _JSONLD_HOOK in html:
        html = html.replace(_JSONLD_HOOK, ld)
    else:
        html = html.replace("</head>", f"{ld}\n</head>", 1)
    return HTMLResponse(html)


def _store_static_target(rest: str = "") -> Path:
    """Resolve a storefront request using the same traversal-safe SPA rule."""
    root = (_MAPSTORE_STATIC / "store").resolve()
    target = (root / rest).resolve()
    if rest and target.is_relative_to(root) and target.is_file():
        return target
    return root / "index.html"


def _store_head_response(rest: str = "") -> Response:
    """Return static metadata only; HEAD must not render SEO or touch the DB."""
    target = _store_static_target(rest)
    if not target.is_file():
        return Response(status_code=404)
    media_type, _ = mimetypes.guess_type(target.name)
    headers = {"Content-Length": str(target.stat().st_size)}
    if media_type:
        headers["Content-Type"] = media_type
    return Response(status_code=200, headers=headers)


@router.get("/store/", response_class=HTMLResponse, include_in_schema=False)
async def store_seo_inject(request: Request, db=Depends(get_db)):
    # AI 爬虫 / 搜索引擎：返回完整 SSR HTML（可索引商品内容）
    if _is_bot(request):
        return await _store_home_ssr(db)
    return _inject_home("store", STORE_NAME)


@router.head("/store/", include_in_schema=False)
async def store_head():
    return _store_head_response()


@router.get("/store", include_in_schema=False)
async def store_redirect():
    return RedirectResponse("/store/", status_code=307)


@router.head("/store", include_in_schema=False)
async def store_head_redirect():
    return RedirectResponse("/store/", status_code=307)


@router.get("/store/{rest:path}", include_in_schema=False)
async def store_spa(rest: str):
    """Catalog owns storefront assets and BrowserRouter deep-link fallback."""
    return FileResponse(_store_static_target(rest))


@router.head("/store/{rest:path}", include_in_schema=False)
async def store_spa_head(rest: str):
    return _store_head_response(rest)
