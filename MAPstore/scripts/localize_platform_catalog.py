"""Fill every platform catalog category name for all storefront locales.

The script uses MAP's governed model router, validates a complete translation
matrix in memory, and only then persists category ``names`` through Catalog's
own internal API.  Default mode is a read-only coverage audit; set
``CATALOG_LOCALIZE_APPLY=1`` inside the API container to translate missing
locales and write them.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import urllib.error
import urllib.request


LOCALES = [
    "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it",
    "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
]
LANGUAGE_NAMES = {
    "zh-TW": "Traditional Chinese used in Taiwan", "ja": "Japanese", "ko": "Korean",
    "de": "German", "fr": "French", "es": "Spanish", "pt": "Portuguese",
    "it": "Italian", "nl": "Dutch", "ru": "Russian", "pl": "Polish",
    "sv": "Swedish", "tr": "Turkish", "ar": "Modern Standard Arabic",
    "th": "Thai", "vi": "Vietnamese", "id": "Indonesian", "hi": "Hindi",
    "ms": "Malay", "he": "Hebrew",
}


def request_json(method: str, url: str, headers: dict[str, str], body=None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        **headers, **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"{method} {url} failed: {exc.code} {detail}") from exc


def parse_json_object(raw: str) -> dict:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("model response does not contain a JSON object")
    return json.loads(text[start:end + 1])


async def translate_batch(tenant_id: str, categories: list[dict], locales: list[str]) -> dict:
    from thor.llm_runtime.judge_adapter import ModelRouterJudgeCaller

    source = [{"slug": row["slug"], "name": (row.get("names") or {}).get("en") or row["name"]}
              for row in categories]
    requested = {locale: LANGUAGE_NAMES[locale] for locale in locales}
    system = (
        "You are a senior ecommerce taxonomy localizer. Translate department and category names "
        "as concise, native labels used by major online retailers. Preserve acronyms such as TV, "
        "PC, RC and VR when natural. Never add explanations, punctuation or marketing copy. "
        "Return only valid JSON."
    )
    user = (
        "Translate every category below into every requested locale. Return an object keyed by slug; "
        "each value must be an object keyed by the exact locale codes. Include every slug and no extra keys.\n"
        f"Requested locales: {json.dumps(requested, ensure_ascii=False)}\n"
        f"Categories: {json.dumps(source, ensure_ascii=False)}"
    )
    caller = ModelRouterJudgeCaller(
        os.environ.get("CATALOG_TRANSLATION_MODEL", "deepseek-chat"),
        tenant_id=tenant_id, purpose="catalog_translation")
    turn = await caller(({"role": "system", "content": system},
                         {"role": "user", "content": user}))
    translated = parse_json_object(turn.content)
    expected = {row["slug"] for row in categories}
    if set(translated) != expected:
        missing = sorted(expected - set(translated))
        extra = sorted(set(translated) - expected)
        raise ValueError(f"translation slug mismatch: missing={missing[:5]} extra={extra[:5]}")
    for slug in expected:
        values = translated[slug]
        for locale in locales:
            if not isinstance(values.get(locale), str) or not values[locale].strip():
                raise ValueError(f"missing translation: {slug} {locale}")
            values[locale] = values[locale].strip()
    return translated


async def run() -> None:
    token = os.environ["INTERNAL_TOKEN"]
    api_url = "http://127.0.0.1:8000"
    catalog_url = os.environ.get("CATALOG_SERVICE_URL", "http://shop-catalog:8000").rstrip("/")
    internal = {"X-Internal-Token": token}
    tenant_id = request_json("GET", f"{api_url}/internal/platform/tenant", internal)["tenant_id"]
    headers = {**internal, "X-Platform-Tenant-ID": tenant_id}
    endpoint = f"{catalog_url}/internal/platform-admin/categories"
    payload = request_json("GET", endpoint, headers)
    categories = payload.get("categories", payload if isinstance(payload, list) else [])
    missing_before = {
        locale: sum(not ((row.get("names") or {}).get(locale) or "").strip() for row in categories)
        for locale in LOCALES
    }
    if os.environ.get("CATALOG_LOCALIZE_APPLY") != "1":
        print(json.dumps({"applied": False, "categories": len(categories),
                          "missing_by_locale": missing_before}, ensure_ascii=False, indent=2))
        return

    target_locales = [locale for locale in LOCALES if missing_before[locale] > 0]
    translations: dict[str, dict[str, str]] = {row["slug"]: {} for row in categories}
    # Every translation comes from the governed internal model router.  Do not
    # fall back to an anonymous/public translation API: its quality, quota and
    # data handling are outside the platform's controls.
    for offset in range(0, len(target_locales), 2):
        batch = target_locales[offset:offset + 2]
        result = await translate_batch(tenant_id, categories, batch)
        for slug, values in result.items():
            translations[slug].update(values)
        print(json.dumps({"translated_locales": batch, "categories": len(result)}, ensure_ascii=False))

    # All batches succeeded and validated before the first write.
    for row in categories:
        names = {**(row.get("names") or {}), **translations[row["slug"]]}
        request_json("PUT", f"{endpoint}/{row['id']}", headers, {"names": names})

    from thor_platform.simple_cache import invalidate_prefix
    await invalidate_prefix("cat:tree:")
    await invalidate_prefix(f"cat:list:{tenant_id}|")
    final_payload = request_json("GET", endpoint, headers)
    final_rows = final_payload.get("categories", final_payload if isinstance(final_payload, list) else [])
    missing_after = {
        locale: sum(not ((row.get("names") or {}).get(locale) or "").strip() for row in final_rows)
        for locale in LOCALES
    }
    if any(missing_after.values()):
        raise RuntimeError(f"localization incomplete after write: {missing_after}")
    print(json.dumps({"applied": True, "categories": len(final_rows),
                      "locales": len(LOCALES), "missing_by_locale": missing_after},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(run())
