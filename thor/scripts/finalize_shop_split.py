"""将拆分出的三个文件精修为正式微服务模块。

- MAPstore/services/shop_common.py：共享辅助函数（去 router/log 定义）
- MAPstore/services/shop_catalog/api.py：catalog 路由（import common）
- MAPstore/services/shop_order/api.py：order 路由（import common）
"""
import re

SHARED_HEADER = '''"""商城共享辅助函数（catalog / order 微服务共用）。"""
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import Product, ProductVariant, ShippingZone, ShopCoupon, TaxRule, Tenant, PLATFORM_TENANT_SLUG
from thor_platform.db import get_db
'''

CATALOG_HEADER = '''"""shop-catalog 微服务 —— 商品目录（分类 / 商品 / 规格 / 评价 / 图片）。

独立 FastAPI 应用，对外提供 /v1/shop/* 下的商品浏览能力。
"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from thor.api.deps import AuthContext, get_auth, get_auth_optional
from thor_platform.config import settings
from thor.domain.models import Product, ProductReview, ProductVariant, ShopCategory, ShopImage, Tenant, PLATFORM_TENANT_SLUG
from thor_platform.db import get_db
from MAPstore.services.shop_common import (
    _load_products, _load_variants, _orders_page_url, _variant_label,
    _variant_price, _variant_public, _variant_weight, platform_tenant_id,
    ensure_platform_tenant, _resolve_variant,
)

log = logging.getLogger("api.shop.catalog")
router = APIRouter(prefix="/v1/shop", tags=["shop-catalog"])


def _category_subtree_ids(db, tenant_id: str, ident: str) -> list[str]:
    pass


def _rating_summary(db, product_ids: list[str]) -> dict:
    pass


def _product_public(p, variants, rating=None):
    pass
'''


def extract_functions(src_path, names):
    """从拆分文件提取指定顶层函数定义（含装饰器）。"""
    lines = open(src_path, encoding="utf-8").read().split("\n")
    markers = []
    for i, ln in enumerate(lines):
        m = re.match(r"^(async def|def|class) (\w+)", ln)
        if m:
            markers.append((i, m.group(2)))
        m2 = re.match(r'^@router\.(get|post|put|delete|patch)\(', ln.strip())
        if m2:
            markers.append((i, "route"))
    out = []
    for idx, (i, n) in enumerate(markers):
        if n in names and n not in ("route",):
            end = markers[idx + 1][0] if idx + 1 < len(markers) else len(lines)
            s = i
            while s > 0:
                prev = lines[s - 1].strip()
                if prev.startswith("@router") or prev.startswith("#") or prev == "":
                    s -= 1
                    continue
                break
            out.append("\n".join(lines[s:end]).rstrip())
    return out


COMMON_NAMES = {
    "platform_tenant_id", "ensure_platform_tenant", "_quote_fee", "_total_weight",
    "_orders_page_url", "_match_zone", "_resolve_zone_for_products", "_resolve_tax_rule",
    "_order_collected_tax", "_hash_token", "_load_products", "_variant_label",
    "_variant_price", "_variant_weight", "_variant_public", "_load_variants",
    "_resolve_variant", "_stripe_items_with_discount", "_coupon_discount",
    "_validate_coupon", "_money_str",
}
CATALOG_NAMES = {
    "list_categories", "_category_subtree_ids", "_rating_summary", "_product_public",
    "list_products", "product_detail", "_review_public", "list_product_reviews",
    "list_reviewable_items", "create_review", "my_reviews", "get_shop_image",
    "ReviewIn",
}
ORDER_NAMES = {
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


def main():
    common = extract_functions("C:/tmp/shop_common.py", COMMON_NAMES)
    catalog = extract_functions("C:/tmp/shop_catalog_api.py", CATALOG_NAMES)
    order = extract_functions("C:/tmp/shop_order_api.py", ORDER_NAMES)

    with open("MAPstore/services/shop_common.py", "w", encoding="utf-8") as f:
        f.write(SHARED_HEADER + "\n\n")
        f.write("\n\n\n".join(common) + "\n")

    with open("MAPstore/services/shop_catalog/api.py", "w", encoding="utf-8") as f:
        f.write(CATALOG_HEADER + "\n\n")
        f.write("\n\n\n".join(catalog) + "\n")

    # order 头部
    order_header = '''"""shop-order 微服务 —— 订单 / 支付 / 退款 / 退货 / 地址 / 优惠券。

独立 FastAPI 应用，对外提供 /v1/shop/* 下的交易链路能力。
"""
import hashlib
import logging
import secrets
import time
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from thor.api.deps import AuthContext, get_auth
from thor_platform.config import settings
from thor.domain.models import BuyerAddress, Order, OrderItem, Product, RefundRequest, ShippingZone, Shipment, ProductVariant, ReturnRequest, ShopCoupon, TaxRule, Tenant, TrackingEvent, User, PLATFORM_TENANT_SLUG
from thor_platform.db import get_db
from MAPstore.services.shop_common import (
    _coupon_discount, _hash_token, _load_products, _load_variants,
    _match_zone, _money_str, _orders_page_url, _quote_fee,
    _resolve_tax_rule, _resolve_variant, _resolve_zone_for_products,
    _stripe_items_with_discount, _total_weight, _validate_coupon,
    _variant_label, _variant_price, _variant_weight, platform_tenant_id,
    ensure_platform_tenant,
)

log = logging.getLogger("api.shop.order")
router = APIRouter(prefix="/v1/shop", tags=["shop-order"])
'''
    with open("MAPstore/services/shop_order/api.py", "w", encoding="utf-8") as f:
        f.write(order_header + "\n\n")
        f.write("\n\n\n".join(order) + "\n")

    print("common:", len(common), "catalog:", len(catalog), "order:", len(order))


if __name__ == "__main__":
    main()
