from types import SimpleNamespace

from MAPstore.services.shop_order.promo_engine import (
    _activity_eligible, evaluate_rule,
)


def rule(payload, kind="threshold"):
    return SimpleNamespace(kind=kind, payload=payload)


def test_activity_scope_requires_real_collection_membership_market_and_eligibility():
    row = rule({
        "min_cents": 1000, "off_cents": 200,
        "activity": {
            "collection_handle": "launch-collection",
            "product_ids": ["p1"],
            "market_countries": ["US"],
            "eligibility": {"requires_login": True, "member_tiers": ["gold"]},
        },
    })
    assert not _activity_eligible(row, country="US", authenticated=False,
                                  member_tier="gold", product_ids={"p1"})
    assert not _activity_eligible(row, country="CA", authenticated=True,
                                  member_tier="gold", product_ids={"p1"})
    assert not _activity_eligible(row, country="US", authenticated=True,
                                  member_tier="silver", product_ids={"p1"})
    assert _activity_eligible(row, country="US", authenticated=True,
                              member_tier="gold", product_ids={"p1"})


def test_activity_threshold_only_discounts_scoped_collection_lines():
    row = rule({
        "min_cents": 1000, "off_cents": 200,
        "activity": {"product_ids": ["p1"]},
    })
    lines = [SimpleNamespace(product_id="p1", qty=1, unit_price_cents=1200),
             SimpleNamespace(product_id="p2", qty=1, unit_price_cents=5000)]
    assert evaluate_rule(row, lines, eligible_product_ids={"p1"}) == 200
    other = [SimpleNamespace(product_id="p2", qty=1, unit_price_cents=5000)]
    assert evaluate_rule(row, other, eligible_product_ids={"p1"}) == 0
