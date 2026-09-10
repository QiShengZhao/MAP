"""Launch-default safety checks for the operator-facing shop seed script."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[1] / "scripts" / "seed_shop.py"


def _load_seed_module():
    spec = importlib.util.spec_from_file_location("seed_shop_launch", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_launch_us_zone_is_ddu_without_de_minimis_waiver():
    seed = _load_seed_module()
    assert seed.US_ZONE["countries"] == ["US"]
    assert seed.US_TAX_RULE["incoterm"] == "DDU"
    assert seed.US_TAX_RULE["de_minimis_cents"] == 0
    assert seed.US_TAX_RULE["de_minimis_waives_tax"] is False
    assert seed.US_TAX_RULE["price_includes_tax"] is False


def test_launch_has_cross_region_markets_with_conservative_pricing():
    seed = _load_seed_module()
    us = set(seed.US_ZONE["countries"])
    global_countries = set(seed.GLOBAL_ZONE["countries"])
    assert global_countries == {
        "CA", "GB", "CN", "TW", "HK", "DE", "FR", "ES", "PT", "IT",
        "NL", "RU", "PL", "SE", "TR", "JP", "KR", "SG", "MY", "TH",
        "VN", "ID", "IN", "AU", "BR", "ZA", "AE", "IL",
    }
    assert us.isdisjoint(global_countries)
    assert all(len(code) == 2 and code.isalpha() and code == code.upper()
               for code in global_countries)
    assert seed.GLOBAL_ZONE["base_fee_cents"] == 1999
    assert seed.GLOBAL_ZONE["per_kg_fee_cents"] == 800
    assert seed.GLOBAL_ZONE["free_weight_g"] == 500
    assert seed.GLOBAL_ZONE["free_shipping_threshold_cents"] == 19900
    assert seed.GLOBAL_ZONE["free_shipping_max_weight_g"] == 2000
    assert seed.GLOBAL_ZONE["handling_business_days"] == 2
    assert (seed.GLOBAL_ZONE["transit_min_business_days"],
            seed.GLOBAL_ZONE["transit_max_business_days"]) == (8, 22)


def test_production_reconcile_creates_both_zones_and_is_idempotent(monkeypatch):
    seed = _load_seed_module()
    monkeypatch.setenv("INTERNAL_TOKEN", "test-internal-token")
    monkeypatch.setenv("PLATFORM_TENANT_ID", "tenant-launch")
    state = {"zones": [], "tax_rules": [],
             "products": [{"id": "product-1", "zone_id": "legacy-zone"}]}
    calls = []

    def fake_request(method, url, headers, body=None):
        calls.append((method, url, body))
        if method == "GET" and url.endswith("/shipping-zones"):
            return {"zones": state["zones"]}
        if method == "GET" and url.endswith("/tax-rules"):
            return {"tax_rules": state["tax_rules"]}
        if method == "POST" and url.endswith("/products/list"):
            return {"total": len(state["products"]),
                    "products": [dict(row) for row in state["products"]]}
        if method == "POST" and url.endswith("/products/update"):
            row = next(x for x in state["products"]
                       if x["id"] == body["product_id"])
            row.update(body["patch"])
            return {"product": dict(row)}
        if method in {"POST", "PUT"} and url.endswith("/shipping-zones"):
            row = {**body, "id": f"zone-{len(state['zones']) + 1}"}
            state["zones"].append(row)
            return row
        if method == "POST" and url.endswith("/tax-rules"):
            row = {**body, "id": f"tax-{len(state['tax_rules']) + 1}"}
            state["tax_rules"].append(row)
            return row
        if method == "PUT" and "/shipping-zones/" in url:
            row = next(x for x in state["zones"] if url.endswith(x["id"]))
            row.update(body)
            return row
        if method == "PUT" and "/tax-rules/" in url:
            row = next(x for x in state["tax_rules"] if url.endswith(x["id"]))
            row.update(body)
            return row
        raise AssertionError((method, url, body))

    monkeypatch.setattr(seed, "_request_json", fake_request)
    first = seed._production_config(apply=True)
    assert {x["name"] for x in state["zones"]} == {
        seed.US_ZONE["name"], seed.GLOBAL_ZONE["name"]}
    assert set(state["zones"][1]["countries"]) == set(seed.GLOBAL_COUNTRIES)
    assert {x["country"] for x in state["tax_rules"]} == {"", "US"}
    assert all(x["incoterm"] == "DDU" for x in state["tax_rules"])
    assert {x["action"] for x in first["changes"]} == {"create", "update"}
    assert state["products"][0]["zone_id"] is None

    calls.clear()
    second = seed._production_config(apply=True)
    assert {x["action"] for x in second["changes"]} == {"unchanged"}
    assert not any(method in {"POST", "PUT"} and not url.endswith("/products/list")
                   for method, url, _ in calls)


def test_production_refuses_legacy_orm_seed(monkeypatch):
    seed = _load_seed_module()
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    with pytest.raises(SystemExit, match="refusing legacy ORM demo seed"):
        seed.main()


def test_apply_requires_second_environment_gate(monkeypatch):
    seed = _load_seed_module()
    monkeypatch.setenv("ENV", "production")
    monkeypatch.delenv("SHOP_CONFIG_APPLY", raising=False)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--production-config", "--apply"])
    with pytest.raises(SystemExit, match="SHOP_CONFIG_APPLY=1"):
        seed.main()
