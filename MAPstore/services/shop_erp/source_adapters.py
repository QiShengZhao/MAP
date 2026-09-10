"""供应源适配器：把不同来源的商品字段统一成 Agent canonical payload。

``normalize_product`` is the strict, read-only import contract used by
channel connectors.  Legacy ``normalize`` offer payloads remain available for
the sourcing/AI import flow.
"""
from dataclasses import dataclass
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit


@dataclass(frozen=True)
class SourceAdapter:
    channel: str
    label: str
    kind: str
    capabilities: tuple[str, ...]

    def normalize(self, raw: dict) -> dict:
        if not isinstance(raw, Mapping):
            raise ValueError("source offer must be an object")
        return raw

    def normalize_product(self, raw: dict) -> dict:
        return _normalize_product_row(raw, self.channel)


def _first(raw: dict, *keys, default=""):
    if not isinstance(raw, Mapping):
        return default
    for key in keys:
        value = raw.get(key)
        if value not in (None, ""):
            return value
    return default


class _1688Adapter(SourceAdapter):
    def normalize(self, raw: dict) -> dict:
        if not isinstance(raw, Mapping):
            raise ValueError("source offer must be an object")
        return {
            **raw,
            "external_product_id": _first(
                raw, "external_product_id", "offerId", "itemId"),
            "offer_id": _first(raw, "offer_id", "offerId", "itemId"),
            "seller_id": _first(raw, "seller_id", "sellerId", "memberId"),
            "title": _first(raw, "title", "subject", "name"),
            "description": _first(raw, "description", "detail"),
            "price_cents": _money_value(raw, "price_cents", "retailPrice",
                                         "price"),
            "supplier_cost_cents": _money_value(
                raw, "supplier_cost_cents", "wholesalePrice", "price"),
            "variants": raw.get("variants") or raw.get("skus") or [],
            "source_channel": "1688",
        }


class _AlibabaAdapter(SourceAdapter):
    def normalize(self, raw: dict) -> dict:
        if not isinstance(raw, Mapping):
            raise ValueError("source offer must be an object")
        return {
            **raw,
            "external_product_id": _first(
                raw, "external_product_id", "productId", "itemId"),
            "offer_id": _first(raw, "offer_id", "productId", "itemId"),
            "seller_id": _first(raw, "seller_id", "supplierId", "companyId"),
            "title": _first(raw, "title", "productName", "name"),
            "description": _first(raw, "description", "detail"),
            "price_cents": _money_value(raw, "price_cents", "retailPrice",
                                         "price"),
            "supplier_cost_cents": _money_value(
                raw, "supplier_cost_cents", "wholesalePrice", "price"),
            "variants": raw.get("variants") or raw.get("skus") or [],
            "source_channel": "alibaba",
        }


class _GenericAdapter(SourceAdapter):
    def normalize(self, raw: dict) -> dict:
        if not isinstance(raw, Mapping):
            raise ValueError("source offer must be an object")
        return {**raw, "source_channel": self.channel,
                "external_product_id": _first(
                    raw, "external_product_id", "product_id", "id"),
                "title": _first(raw, "title", "name")}


def _text(value, *, field: str, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, (str, int, float)):
        raise ValueError(f"provider product {field} must be a scalar")
    text = str(value).strip()
    if required and not text:
        raise ValueError(f"provider product is missing {field}")
    return text


def _url(value, *, field: str, required: bool = False) -> str:
    text = _text(value, field=field, required=required)
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"provider product {field} must be an absolute URL")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError(f"provider product {field} contains unsafe URL data")
    return text


def _money_number(value, *, field: str = "price") -> tuple[int, str]:
    if value in (None, ""):
        return 0, "0"
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError(f"provider product {field} must be numeric")
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"provider product {field} is not numeric") from None
    if not number.is_finite() or number < 0 or number > Decimal("100000000"):
        raise ValueError(f"provider product {field} is out of range")
    cents = int((number * 100).quantize(Decimal("1")))
    return cents, format(number, "f")


def _first_product_value(raw: Mapping, *keys):
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return ""


def _normalize_product_row(raw: dict, channel: str) -> dict:
    """Validate and map an untrusted provider item to the common row shape."""
    if not isinstance(raw, Mapping):
        raise ValueError("provider product must be an object")
    external_id = _text(_first_product_value(
        raw, "external_id", "external_product_id", "product_id", "productId",
        "goods_id", "item_id", "itemId", "id", "asin"),
        field="external_id", required=True)
    name = _text(_first_product_value(
        raw, "name", "title", "productName", "goods_name", "subject"),
        field="name", required=True)
    description = _text(_first_product_value(
        raw, "description", "descriptionHtml", "goods_desc", "detail"),
        field="description")
    images_value = _first_product_value(
        raw, "images", "image_urls", "imageList", "image", "main_image_url")
    if images_value in (None, ""):
        images_value = []
    if isinstance(images_value, str):
        images_value = [images_value]
    if not isinstance(images_value, list):
        raise ValueError("provider product images must be a list")
    images = [_url(image, field="images") for image in images_value]
    if any(not image for image in images):
        raise ValueError("provider product images must contain URLs")
    variants_value = _first_product_value(raw, "variants", "skus", "sku_list")
    if variants_value in (None, ""):
        variants_value = []
    if not isinstance(variants_value, list):
        raise ValueError("provider product variants must be a list")
    variants: list[dict] = []
    for index, variant in enumerate(variants_value):
        if not isinstance(variant, Mapping):
            raise ValueError(f"provider product variant {index} must be an object")
        out = dict(variant)
        variant_id = _text(_first_product_value(
            variant, "external_id", "variant_id", "variantId", "sku",
            "seller_sku", "sku_id", "id"),
            field=f"variants[{index}].external_id")
        if variant_id:
            out["external_id"] = variant_id
        variant_price = _first_product_value(variant, "price_cents", "price", "sale_price")
        if isinstance(variant_price, Mapping):
            variant_price = _first_product_value(
                variant_price, "amount", "sale_price", "value")
            if isinstance(variant_price, Mapping):
                variant_price = _first_product_value(
                    variant_price, "amount", "value")
        if variant_price not in (None, ""):
            if variant.get("price_cents") not in (None, ""):
                try:
                    cents = int(variant["price_cents"])
                except (TypeError, ValueError):
                    raise ValueError(f"provider product variant {index} price_cents is invalid") from None
                number = format(Decimal(cents) / 100, "f")
            else:
                cents, number = _money_number(variant_price, field=f"variants[{index}].price")
            out["price_cents"], out["price"] = cents, number
        variants.append(out)
    raw_price = _first_product_value(raw, "price_cents", "price", "sale_price", "retailPrice")
    if isinstance(raw_price, Mapping):
        raw_price = _first_product_value(raw_price, "amount", "value", "sale_price")
    if raw.get("price_cents") not in (None, ""):
        try:
            price_cents = int(raw["price_cents"])
        except (TypeError, ValueError):
            raise ValueError("provider product price_cents is not an integer") from None
        if price_cents < 0 or price_cents > 10_000_000_000:
            raise ValueError("provider product price_cents is out of range")
        price = format(Decimal(price_cents) / 100, "f")
    else:
        price_cents, price = _money_number(raw_price)
    category = _first_product_value(raw, "category", "category_name", "productType", "category_id")
    if isinstance(category, Mapping):
        category = _text(_first_product_value(category, "name", "fullName", "id"), field="category")
    else:
        category = _text(category, field="category")
    source_url = _url(_first_product_value(
        raw, "source_url", "sourceUrl", "onlineStoreUrl", "url"), field="source_url")
    certifications_value = _first_product_value(raw, "certifications", "certificates", "certification")
    if certifications_value in (None, ""):
        certifications_value = []
    if isinstance(certifications_value, str):
        certifications_value = [certifications_value]
    if not isinstance(certifications_value, list) or any(
            not isinstance(cert, (str, int, float, Mapping))
            for cert in certifications_value):
        raise ValueError("provider product certifications must be a list")
    certifications = []
    for cert in certifications_value:
        if isinstance(cert, Mapping):
            if any(not isinstance(value, (str, int, float, bool, type(None)))
                   for value in cert.values()):
                raise ValueError("provider product certification object is invalid")
            certifications.append(dict(cert))
        elif str(cert).strip():
            certifications.append(str(cert).strip())
    currency_value = _first_product_value(
        raw, "currency", "currencyCode", "currency_code")
    if not currency_value and isinstance(_first_product_value(
            raw, "price", "sale_price", "retailPrice"), Mapping):
        currency_value = _first_product_value(
            _first_product_value(raw, "price", "sale_price", "retailPrice"),
            "currency", "currencyCode")
    currency = _text(currency_value, field="currency") or "USD"
    if len(currency) > 8 or not currency.isascii() or not currency.isalpha():
        raise ValueError("provider product currency is invalid")
    return {
        "external_id": external_id, "name": name, "description": description,
        "images": images, "variants": variants, "price": price,
        "price_cents": price_cents, "currency": currency.upper(),
        "category": category, "source_url": source_url,
        "certifications": certifications, "source": channel,
    }


def _money_cents(value) -> int:
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0
    return int(round(number * 100)) if number < 100000 else int(number)


def _money_value(raw: dict, cents_key: str, *keys: str) -> int:
    if not isinstance(raw, Mapping):
        return 0
    if raw.get(cents_key) not in (None, ""):
        try:
            return int(raw[cents_key])
        except (TypeError, ValueError):
            return 0
    return _money_cents(_first(raw, *keys))


_ADAPTERS = {
    "1688": _1688Adapter(
        "1688", "1688", "browser", ("snapshot", "sku", "offer", "quote")),
    "alibaba": _AlibabaAdapter(
        "alibaba", "Alibaba.com", "browser_or_api",
        ("snapshot", "sku", "offer", "quote")),
    "factory": _GenericAdapter(
        "factory", "工厂", "csv_or_api", ("snapshot", "sku", "quote")),
    "wholesaler": _GenericAdapter(
        "wholesaler", "批发商", "csv_or_browser",
        ("snapshot", "sku", "quote")),
    # Read-only marketplace imports use the same strict product-row contract.
    "shopify": _GenericAdapter(
        "shopify", "Shopify", "api", ("products", "sku", "images")),
    "amazon": _GenericAdapter(
        "amazon", "Amazon", "api", ("products", "sku", "images")),
    "temu": _GenericAdapter(
        "temu", "Temu", "api", ("products", "sku", "images")),
    "tiktok": _GenericAdapter(
        "tiktok", "TikTok Shop", "api", ("products", "sku", "images")),
}


def get_source_adapter(channel: str) -> SourceAdapter:
    if not isinstance(channel, str) or not channel.strip():
        raise ValueError(f"unsupported source channel: {channel}")
    try:
        return _ADAPTERS[channel.strip().lower()]
    except KeyError as exc:
        raise ValueError(f"unsupported source channel: {channel}") from exc


def list_source_adapters() -> list[dict]:
    return [{"channel": a.channel, "label": a.label, "kind": a.kind,
             "capabilities": list(a.capabilities)} for a in _ADAPTERS.values()]
