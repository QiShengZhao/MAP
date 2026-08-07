"""按函数归属拆分 routes_shop.py → shop_common / catalog / order"""
import re

SRC = "backend/app/api/routes_shop.py"
lines = open(SRC, encoding="utf-8").read().split("\n")

# 顶层定义与路由装饰器行号（仅行首，排除嵌套函数）
markers = []  # (lineno, name, kind)
for i, ln in enumerate(lines):
    m = re.match(r"^(async def|def|class) (\w+)", ln)  # 不 strip，只匹配顶层
    if m:
        markers.append((i, m.group(2), m.group(1)))
    m2 = re.match(r'^@router\.(get|post|put|delete|patch)\(', ln.strip())
    if m2:
        markers.append((i, "route", "route"))

COMMON = {
    "platform_tenant_id", "ensure_platform_tenant", "_quote_fee", "_total_weight",
    "_orders_page_url", "_match_zone", "_resolve_zone_for_products", "_resolve_tax_rule",
    "_order_collected_tax", "_hash_token", "_load_products", "_variant_label",
    "_variant_price", "_variant_weight", "_variant_public", "_load_variants",
    "_resolve_variant", "_stripe_items_with_discount", "_coupon_discount",
    "_validate_coupon", "_money_str",
}
CATALOG = {
    "list_categories", "_category_subtree_ids", "_rating_summary", "_product_public",
    "list_products", "product_detail", "_review_public", "list_product_reviews",
    "list_reviewable_items", "create_review", "my_reviews", "get_shop_image",
    "ReviewIn",
}
ORDER = {
    "validate_coupon", "CouponValidateIn", "shipping_quote", "list_shipping_zones",
    "_is_test_order", "create_order", "_stock_target", "_restock_order", "_rededuct_stock",
    "_notify_paid", "pay_order", "cancel_order", "_order_item_public", "_order_public",
    "my_orders", "order_detail", "_order_detail_payload", "request_refund",
    "cancel_refund_request", "confirm_receipt", "_guest_order", "guest_order_lookup",
    "guest_cancel_order", "claim_guest_order", "_return_public", "_owned_order",
    "create_return", "my_returns", "_owned_return", "ship_return", "cancel_return",
    "_addr_public", "list_addresses", "_clear_default", "create_address", "update_address",
    "delete_address", "reconcile_stripe_refund", "notify_stripe_dispute",
    "_bump_coupon_usage", "confirm_shop_order", "AddressIn", "OrderLineIn",
    "CreateOrderIn", "GuestLookupIn", "RefundRequestIn", "ReturnItemIn",
    "ReturnRequestIn", "ReturnShipIn", "AddressBookIn", "_rollback_deductions",
}

# 顶层定义块：从定义行到下一个定义/装饰器行
blocks = []
for idx, (i, n, k) in enumerate(markers):
    if k == "route":
        continue
    end = markers[idx + 1][0] if idx + 1 < len(markers) else len(lines)
    blocks.append((i, end, n))

header_end = markers[0][0]
header = "\n".join(lines[:header_end])

catalog_lines = [header]
order_lines = [header]
common_lines = [header]


def block_full(start, end, name):
    """取定义块（含前置 @router 装饰器与注释）。"""
    s = start
    while s > 0:
        prev = lines[s - 1].strip()
        if prev.startswith("@router") or prev.startswith("#") or prev == "":
            s -= 1
            continue
        break
    return "\n".join(lines[s:end]).rstrip() + "\n"


for (start, end, name) in blocks:
    full = block_full(start, end, name)
    if name in CATALOG:
        catalog_lines.append(full)
    elif name in ORDER:
        order_lines.append(full)
    else:
        common_lines.append(full)

unassigned = [b[2] for b in blocks
              if b[2] not in CATALOG and b[2] not in ORDER and b[2] not in COMMON]
print("blocks:", len(blocks))
print("未分类:", unassigned)
print("CATALOG:", sorted(b[2] for b in blocks if b[2] in CATALOG))
print("ORDER:", sorted(b[2] for b in blocks if b[2] in ORDER))
print("COMMON:", sorted(b[2] for b in blocks if b[2] in COMMON))

with open("/tmp/shop_catalog_api.py", "w", encoding="utf-8") as f:
    f.write("\n\n".join(catalog_lines))
with open("/tmp/shop_order_api.py", "w", encoding="utf-8") as f:
    f.write("\n\n".join(order_lines))
with open("/tmp/shop_common.py", "w", encoding="utf-8") as f:
    f.write("\n\n".join(common_lines))
print("written: /tmp/shop_catalog_api.py /tmp/shop_order_api.py /tmp/shop_common.py")
