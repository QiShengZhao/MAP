"""C5 店铺装修服务：通过 ERP DTO/RPC 提供页面模块、主题和 A/B 分流。

网站站点、页面和页面版本属于 ERP 域。Catalog 只消费
``ErpStorefrontClient`` 返回的值快照，绝不导入 ERP ORM 或持有 ERP 会话。
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping


MODULE_TYPES = frozenset({"hero", "grid", "collection", "html"})
DEFAULT_THEME = {
    "primary": "#2563eb",
    "font": "system-ui, -apple-system, sans-serif",
    "radius": "8px",
}


def _get(value, key: str, default=None):
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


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


def theme_tokens(site) -> dict:
    """主题 token 缺省回落，供前端落到 CSS 变量。"""
    raw = _get(site, "theme", {}) if site else {}
    return {**DEFAULT_THEME, **dict(raw or {})}


async def default_site(client, *, tenant_id: str):
    return await client.resolve_site(tenant_id=tenant_id, site_code="")


async def resolve_site(client, *, tenant_id: str, site_code: str = ""):
    return await client.resolve_site(tenant_id=tenant_id, site_code=site_code)


async def _published_page(client, *, tenant_id: str, site_id: str, slug: str):
    return await client.published_page(tenant_id=tenant_id, site_id=site_id,
                                       slug=slug)


async def _published_variants(client, *, tenant_id: str, page_id: str):
    return await client.published_variants(tenant_id=tenant_id,
                                           page_id=page_id)


def _session_hash(session_id: str, page_id: str) -> int:
    seed = f"{session_id or 'anon'}:{page_id}".encode()
    return int.from_bytes(hashlib.sha256(seed).digest()[:8], "big")


def select_variant(variants: list, *, session_id: str, page_id: str):
    """同 session 稳定分流：按 traffic_pct 累计桶，session hash 取模。"""
    if not variants:
        return None
    total = sum(max(0, int(_get(v, "traffic_pct", 0) or 0))
                for v in variants)
    if total <= 0:
        return None
    point = _session_hash(session_id, page_id) % total
    acc = 0
    for variant in variants:
        acc += max(0, int(_get(variant, "traffic_pct", 0) or 0))
        if point < acc:
            return variant
    return variants[-1]


async def landing_page(client, *, tenant_id: str, slug: str,
                       session_id: str, site_code: str = "", country: str = "") -> dict | None:
    site = await resolve_site(client, tenant_id=tenant_id, site_code=site_code)
    if site is None:
        return None
    site_id = str(_get(site, "id", ""))
    page = await _published_page(client, tenant_id=tenant_id, site_id=site_id,
                                 slug=slug)
    if page is None:
        return None
    page_id = str(_get(page, "id", ""))
    release = _get(page, "published_release")
    variants = [] if release else await _published_variants(
        client, tenant_id=tenant_id, page_id=page_id)
    variant = None if release else select_variant(variants, session_id=session_id,
                                                  page_id=page_id)
    modules = (_get(release, "modules", []) if release else normalize_modules(
        _get(variant, "modules", []) if variant is not None
        else _get(page, "content", "")))
    requested_country = country.upper()
    modules = [module for module in modules if _module_visible(module, requested_country)]
    title = _get(page, "title", "")
    return {
        "page_id": page_id,
        "slug": _get(page, "slug", slug),
        "title": title,
        "seo_title": _get(page, "seo_title", "") or title,
        "seo_description": _get(page, "seo_description", "") or "",
        "modules": modules,
        "variant_id": (str(_get(release, "release_revision", "")) if release
                       else _get(variant, "variant_id", "") if variant else ""),
        "schema_version": _get(release, "schema_version", 0) if release else 0,
        "template": _get(release, "template", "") if release else "",
        "theme": theme_tokens(site),
    }


async def preview_page(client, *, token: str) -> dict:
    """Read a snapshot-only preview through the same ERP ownership boundary."""
    return await client.storefront_preview(token=token)


def _module_visible(module: object, country: str) -> bool:
    visibility = _get(module, "visibility", {}) or {}
    if not _get(visibility, "enabled", True):
        return False
    countries = _get(visibility, "countries", []) or []
    return not countries or country in countries


async def upsert_page_variant(client, *, tenant_id: str, page_id: str,
                              variant_id: str, modules: list,
                              traffic_pct: int, published: bool,
                              starts_at=None, ends_at=None,
                              label: str = "") -> dict:
    """通过 ERP 内部 RPC 写入 A/B 版本，modules 在 ERP 域归一化。"""
    return await client.upsert_page_variant(
        tenant_id=tenant_id, page_id=page_id, variant_id=variant_id,
        modules=modules, traffic_pct=traffic_pct, published=published,
        starts_at=starts_at, ends_at=ends_at, label=label)
