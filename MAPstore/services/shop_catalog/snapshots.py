"""Stable Commerce catalog DTO snapshots shared by local and RPC paths."""


def product_snapshot(product) -> dict:
    return {
        "id": product.id, "tenant_id": product.tenant_id, "name": product.name,
        "description": product.description, "image_url": product.image_url,
        "price_cents": product.price_cents, "currency": product.currency,
        "stock": product.stock, "weight_g": product.weight_g,
        "hs_code": getattr(product, "hs_code", None),
        "country_of_origin": getattr(product, "country_of_origin", None),
        "reserved_stock": getattr(product, "reserved_stock", 0) or 0,
        "safety_stock": getattr(product, "safety_stock", 0) or 0,
        "option_names": getattr(product, "option_names", None) or [],
        "category_id": getattr(product, "category_id", "") or "",
        "zone_id": product.zone_id, "active": product.active,
        "payment_provider": getattr(product, "payment_provider", "waffo"),
        "product_kind": getattr(product, "product_kind", "simple"),
        "bundle_version": int(getattr(product, "bundle_version", 1) or 1),
        "sale_policy": getattr(product, "sale_policy", None) or {},
        "sale_review": getattr(product, "sale_review", None) or {},
        "preorder_reserved": getattr(product, "preorder_reserved", 0) or 0,
        "waffo_product_id": product.waffo_product_id,
        "names": getattr(product, "names", None) or {},
        "descriptions": getattr(product, "descriptions", None) or {},
        "compliance_required": bool(getattr(product, "compliance_required", False)),
        "battery": bool(getattr(product, "battery", False)),
        "certifications": getattr(product, "certifications", None) or [],
    }


def variant_snapshot(variant) -> dict:
    return {
        "id": variant.id, "tenant_id": variant.tenant_id,
        "product_id": variant.product_id, "sku": variant.sku,
        "barcode": getattr(variant, "barcode", "") or "",
        "options": variant.options or {}, "price_cents": variant.price_cents,
        "stock": variant.stock, "weight_g": variant.weight_g,
        "reserved_stock": getattr(variant, "reserved_stock", 0) or 0,
        "safety_stock": getattr(variant, "safety_stock", 0) or 0,
        "image_url": variant.image_url, "active": variant.active,
        "sort_order": variant.sort_order,
    }
