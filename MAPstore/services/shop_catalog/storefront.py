"""C5 店铺装修服务：页面模块 / 主题 token / 落地页 A/B 分流。"""
import hashlib
from datetime import datetime

from sqlalchemy import or_, select

from MAPstore.backend.domain.c5_storefront_models import ErpWebsitePageVariant
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite


MODULE_TYPES = frozenset({"hero", "grid", "collection", "html"})

DEFAULT_THEME = {
    "primary": "#2563eb",
    "font": "system-ui, -apple-system, sans-serif",
    "radius": "8px",
}


def normalize_modules(content: str | list) -> list[dict]:
    """把旧 Markdown/HTML 页内容升为模块列表；已模块化的原样校验。"""
    if isinstance(content, list):
        out = []
        for module in content:
            if not isinstance(module, dict):
                continue
            kind = str(module.get("type") or "").strip().lower()
            if kind not in MODULE_TYPES:
                kind = "html"
            out.append({"type": kind, **module})
        return out
    if not content:
        return []
    return [{"type": "html", "html": content}]


def theme_tokens(site: ErpWebsiteSite | None) -> dict:
    """主题 token 缺省回落，供前端落到 CSS 变量。"""
    raw = getattr(site, "theme", None) if site else None
    return {**DEFAULT_THEME, **dict(raw or {})}


async def default_site(db, *, tenant_id: str) -> ErpWebsiteSite | None:
    return await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tenant_id,
        ErpWebsiteSite.status == "published")
        .order_by(ErpWebsiteSite.is_default.desc(),
                  ErpWebsiteSite.created_at))


async def resolve_site(db, *, tenant_id: str,
                       site_code: str = "") -> ErpWebsiteSite | None:
    stmt = select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tenant_id,
        ErpWebsiteSite.status == "published")
    if site_code:
        stmt = stmt.where(ErpWebsiteSite.code == site_code)
    site = await db.scalar(stmt.order_by(
        ErpWebsiteSite.is_default.desc(), ErpWebsiteSite.created_at))
    return site


async def _published_page(db, *, tenant_id: str, site_id: str,
                          slug: str) -> ErpWebsitePage | None:
    return await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tenant_id,
        ErpWebsitePage.site_id == site_id,
        ErpWebsitePage.slug == slug,
        ErpWebsitePage.status == "published"))


async def _published_variants(db, *, tenant_id: str, page_id: str):
    now = datetime.utcnow()
    rows = (await db.scalars(select(ErpWebsitePageVariant).where(
        ErpWebsitePageVariant.tenant_id == tenant_id,
        ErpWebsitePageVariant.page_id == page_id,
        ErpWebsitePageVariant.published.is_(True),
        or_(ErpWebsitePageVariant.starts_at.is_(None),
            ErpWebsitePageVariant.starts_at <= now),
        or_(ErpWebsitePageVariant.ends_at.is_(None),
            ErpWebsitePageVariant.ends_at >= now))
        .order_by(ErpWebsitePageVariant.created_at))).all()
    return rows


def _session_hash(session_id: str, page_id: str) -> int:
    seed = f"{session_id or 'anon'}:{page_id}".encode()
    return int.from_bytes(hashlib.sha256(seed).digest()[:8], "big")


def select_variant(variants: list[ErpWebsitePageVariant], *,
                   session_id: str, page_id: str) -> ErpWebsitePageVariant | None:
    """同 session 稳定分流：按 traffic_pct 累计桶，session hash 取模。"""
    if not variants:
        return None
    total = sum(max(0, v.traffic_pct) for v in variants)
    if total <= 0:
        return None
    point = _session_hash(session_id, page_id) % total
    acc = 0
    for variant in variants:
        acc += max(0, variant.traffic_pct)
        if point < acc:
            return variant
    return variants[-1]


async def landing_page(db, *, tenant_id: str, slug: str, session_id: str,
                       site_code: str = "") -> dict | None:
    site = await resolve_site(db, tenant_id=tenant_id, site_code=site_code)
    if site is None:
        return None
    page = await _published_page(db, tenant_id=tenant_id, site_id=site.id,
                                 slug=slug)
    if page is None:
        return None
    variants = await _published_variants(db, tenant_id=tenant_id,
                                         page_id=page.id)
    variant = select_variant(variants, session_id=session_id, page_id=page.id)
    modules = normalize_modules(variant.modules if variant else page.content)
    return {
        "page_id": page.id,
        "slug": page.slug,
        "title": page.title,
        "seo_title": page.seo_title or page.title,
        "seo_description": page.seo_description or "",
        "modules": modules,
        "variant_id": variant.variant_id if variant else "",
        "theme": theme_tokens(site),
    }


async def upsert_page_variant(db, *, tenant_id: str, page_id: str,
                              variant_id: str, modules: list,
                              traffic_pct: int, published: bool,
                              starts_at=None, ends_at=None,
                              label: str = "") -> ErpWebsitePageVariant:
    """服务层写入 A/B 版本。modules 非法类型会被归一化为 html。"""
    variant = await db.scalar(select(ErpWebsitePageVariant).where(
        ErpWebsitePageVariant.tenant_id == tenant_id,
        ErpWebsitePageVariant.page_id == page_id,
        ErpWebsitePageVariant.variant_id == variant_id))
    if variant is None:
        variant = ErpWebsitePageVariant(
            tenant_id=tenant_id, page_id=page_id, variant_id=variant_id,
            label=label, modules=[], traffic_pct=0, published=False)
        db.add(variant)
    variant.label = label or variant.label
    variant.modules = normalize_modules(modules)
    variant.traffic_pct = max(0, min(100, int(traffic_pct or 0)))
    variant.published = bool(published)
    variant.starts_at = starts_at
    variant.ends_at = ends_at
    await db.flush()
    return variant
