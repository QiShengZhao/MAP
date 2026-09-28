"""Static contract for the seller context carried by the React storefront.

The HTTP tests cover the owner APIs; this pins the browser-side handoff that
would otherwise regress into defaulting every merchant product to platform.
"""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SHOP = ROOT / "MAPstore" / "webfront" / "apps" / "shopfront" / "src"


def test_seller_context_survives_product_to_checkout_chain():
    card = (SHOP / "components" / "ui.tsx").read_text(encoding="utf-8")
    page = (SHOP / "pages" / "shop.tsx").read_text(encoding="utf-8")
    client = (SHOP / "api" / "client.ts").read_text(encoding="utf-8")
    cart = (SHOP / "state" / "cart.tsx").read_text(encoding="utf-8")

    assert "?shop=${encodeURIComponent(shop)}" in card
    assert "useProduct(slug, shop || undefined)" in page
    assert "getShippingQuote(country, quoteItems, shop || undefined)" in page
    assert '"checkout-payment-methods", country, paymentCurrency, shop, quoteItems' in page
    assert "country, paymentCurrency, shop || undefined, quoteItems" in page
    assert "shop: shop || undefined" in page
    assert "shop?: string" in cart
    groups = (SHOP / "lib" / "cart-groups.ts").read_text(encoding="utf-8")
    assert "groupCart(items)" in cart
    assert 'checkoutGroup(groups, checkoutParams.get("group"))' in page
    assert "selectedGroup?.items ?? []" in page
    assert "JSON.stringify([seller(shop), currency])" in groups
    assert "consume(pending.items)" in page
    assert 'query: { country, items, shop }' in client
