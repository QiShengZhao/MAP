"""Deterministic ERP fulfillment-rule matching.

Rules are deliberately small and typed.  They are operational policy, not
arbitrary executable expressions: every supported condition is allow-listed,
normalised at write time, and evaluated with AND semantics.  The first match
in ascending priority order wins.
"""
from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import select

from MAPstore.backend.domain.erp_models import ErpFulfillmentRule


CONDITION_KEYS = frozenset({
    "countries", "currencies", "product_ids", "variant_skus",
    "min_total_cents", "max_total_cents", "min_item_qty", "max_item_qty",
})
_LIST_LIMIT = 500


def _unique_strings(value, *, upper: bool = False) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("fulfillment rule list conditions must be arrays")
    if len(value) > _LIST_LIMIT:
        raise ValueError(f"fulfillment rule lists support at most {_LIST_LIMIT} values")
    result: list[str] = []
    seen: set[str] = set()
    for raw in value:
        item = str(raw or "").strip()
        if upper:
            item = item.upper()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def normalize_conditions(value: Mapping | None) -> dict:
    """Return a canonical, JSON-safe condition object or raise ``ValueError``."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError("fulfillment rule conditions must be an object")
    unknown = set(value) - CONDITION_KEYS
    if unknown:
        raise ValueError(
            "unsupported fulfillment rule conditions: " + ", ".join(sorted(unknown)))
    out: dict = {}
    for key in ("countries", "currencies"):
        if key in value:
            values = _unique_strings(value[key], upper=True)
            if values:
                out[key] = values
    for key in ("product_ids", "variant_skus"):
        if key in value:
            values = _unique_strings(value[key])
            if values:
                out[key] = values
    for key in ("min_total_cents", "max_total_cents",
                "min_item_qty", "max_item_qty"):
        if key not in value or value[key] is None:
            continue
        raw = value[key]
        if isinstance(raw, bool):
            raise ValueError(f"{key} must be a non-negative integer")
        try:
            number = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be a non-negative integer") from exc
        if number < 0:
            raise ValueError(f"{key} must be a non-negative integer")
        out[key] = number
    for low, high in (("min_total_cents", "max_total_cents"),
                      ("min_item_qty", "max_item_qty")):
        if low in out and high in out and out[low] > out[high]:
            raise ValueError(f"{low} cannot be greater than {high}")
    return out


def _address_country(order: Mapping) -> str:
    address = order.get("address") or {}
    if not isinstance(address, Mapping):
        return ""
    return str(address.get("country") or address.get("country_code")
               or address.get("countryCode") or "").strip().upper()


def matches_fulfillment_rule(order: Mapping, conditions: Mapping | None) -> bool:
    """Evaluate one canonical rule against an Order RPC snapshot."""
    cond = normalize_conditions(conditions)
    country = _address_country(order)
    currency = str(order.get("currency") or "").strip().upper()
    total = int(order.get("total_cents") or 0)
    items = [row for row in (order.get("items") or [])
             if isinstance(row, Mapping)]
    item_qty = sum(max(0, int(row.get("qty") or 0)) for row in items)
    product_ids = {str(row.get("product_id") or "") for row in items}
    variant_skus = {str(row.get("variant_sku") or "") for row in items}

    if cond.get("countries") and country not in cond["countries"]:
        return False
    if cond.get("currencies") and currency not in cond["currencies"]:
        return False
    if "min_total_cents" in cond and total < cond["min_total_cents"]:
        return False
    if "max_total_cents" in cond and total > cond["max_total_cents"]:
        return False
    if "min_item_qty" in cond and item_qty < cond["min_item_qty"]:
        return False
    if "max_item_qty" in cond and item_qty > cond["max_item_qty"]:
        return False
    if cond.get("product_ids") and not product_ids.intersection(
            cond["product_ids"]):
        return False
    if cond.get("variant_skus") and not variant_skus.intersection(
            cond["variant_skus"]):
        return False
    return True


async def active_fulfillment_rules(db, tenant_id: str) -> list[ErpFulfillmentRule]:
    return list((await db.scalars(select(ErpFulfillmentRule).where(
        ErpFulfillmentRule.tenant_id == tenant_id,
        ErpFulfillmentRule.enabled.is_(True),
    ).order_by(ErpFulfillmentRule.priority.asc(),
               ErpFulfillmentRule.created_at.asc(),
               ErpFulfillmentRule.id.asc()))).all())


def first_matching_rule(order: Mapping,
                        rules: list[ErpFulfillmentRule]) -> ErpFulfillmentRule | None:
    for rule in rules:
        if matches_fulfillment_rule(order, rule.conditions_json or {}):
            return rule
    return None
