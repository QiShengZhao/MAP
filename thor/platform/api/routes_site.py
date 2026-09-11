"""Platform-owned corporate site rendering (not a commerce route)."""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from thor_platform.config import settings
from thor.platform.i18n.site_texts import DEFAULT_LANG, LANGUAGES, TEXTS, resolve_lang


router = APIRouter(tags=["site"])
_STATIC = Path(__file__).resolve().parent.parent / "static"
_JSONLD_HOOK = "<!--SEO_JSON_LD-->"
_SEO_HEAD_HOOK = "<!--SEO_HEAD-->"


def _jsonld(value: dict) -> str:
    return ("<script type=\"application/ld+json\">"
            + json.dumps(value, ensure_ascii=False) + "</script>")


@router.get("/site/", response_class=HTMLResponse, include_in_schema=False)
async def site_entry(request: Request):
    """Render the platform's multilingual corporate landing page."""
    lang = resolve_lang(request.headers.get("accept-language", ""),
                        request.query_params.get("lang", ""))
    html = (_STATIC / "site" / "index.html").read_text(encoding="utf-8")
    for key, values in TEXTS.items():
        html = html.replace("{{" + key + "}}",
                            values.get(lang, values.get(DEFAULT_LANG, key)))
    html = html.replace("{{lang}}", lang)
    html = html.replace("{{dir}}", "rtl" if lang == "ar" else "ltr")
    html = html.replace("{{lang_cur}}", LANGUAGES[lang])
    menu = "".join(
        f'<a href="/site/?lang={code}"'
        + (' class="cur"' if code == lang else "") + f">{name}</a>"
        for code, name in LANGUAGES.items())
    html = html.replace("{{lang_menu}}", menu)
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    canonical = f"{base}/site/"
    seo_head = "\n".join((
        f'<link rel="canonical" href="{escape(canonical, quote=True)}">',
        f'<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="MAP">',
        f'<meta property="og:title" content="{escape(TEXTS["title"][lang], quote=True)}">',
        f'<meta property="og:description" content="{escape(TEXTS["meta_desc"][lang], quote=True)}">',
        f'<meta property="og:url" content="{escape(canonical, quote=True)}">',
        f'<meta name="twitter:card" content="summary">',
        f'<meta name="twitter:title" content="{escape(TEXTS["title"][lang], quote=True)}">',
        f'<meta name="twitter:description" content="{escape(TEXTS["meta_desc"][lang], quote=True)}">',
    ))
    html = html.replace(_SEO_HEAD_HOOK, seo_head)
    hreflang = "\n".join(
        [
            f'<link rel="alternate" hreflang="{code}" href="{base}/site/?lang={code}">'
            for code in LANGUAGES
        ]
        + [f'<link rel="alternate" hreflang="x-default" href="{base}/site/">'])
    html = html.replace("<!--HREFLANG-->", hreflang)
    ld = _jsonld({
        "@context": "https://schema.org", "@type": "Organization",
        "name": "MAP", "url": canonical,
    }) + _jsonld({
        "@context": "https://schema.org", "@type": "SoftwareApplication",
        "name": "MAP Agent", "applicationCategory": "BusinessApplication",
        "operatingSystem": "macOS, Windows, Linux", "url": canonical,
    }) + _jsonld({
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [{"@type": "ListItem", "position": 1,
                             "name": "Home", "item": canonical}],
    })
    if _JSONLD_HOOK in html:
        html = html.replace(_JSONLD_HOOK, ld)
    else:
        html = html.replace("</head>", f"{ld}\n</head>", 1)
    return HTMLResponse(html)
