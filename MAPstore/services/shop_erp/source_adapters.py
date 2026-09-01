"""供应源适配器：把不同来源的商品字段统一成 Agent canonical payload。"""
from dataclasses import dataclass
from collections.abc import Mapping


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
