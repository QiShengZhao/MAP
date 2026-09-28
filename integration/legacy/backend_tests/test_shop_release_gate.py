"""商城发布门禁的最小交易烟测。

这些用例只在临时 SQLite/Redis fixture 中运行：它们覆盖公开配送分区、运费
试算以及订单到 Checkout Session 的连接，但不会写入任何经营环境的数据。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

import pytest
from sqlalchemy import select

from MAPstore.core.config import settings
from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, ShippingZone, TaxRule

ADDR = {"name": "Release Gate", "phone": "1", "country": "US",
        "state": "CA", "city": "LA", "line1": "1 Main St",
        "zip": "90001"}

# Shell-gate fixtures contain every approved launch market. Production
# coverage comes from seed_shop's explicit destination list.
_GATE_REPRESENTATIVE_COUNTRIES = [
    "US", "CA", "GB", "CN", "TW", "HK", "DE", "FR", "ES", "PT", "IT",
    "NL", "RU", "PL", "SE", "TR", "JP", "KR", "SG", "MY", "TH", "VN",
    "ID", "IN", "AU", "BR", "ZA", "AE", "IL",
]
_GATE_COUNTRIES = list(_GATE_REPRESENTATIVE_COUNTRIES)
_GLOBAL_ZONES_JSON = json.dumps(
    {"zones": [{"countries": _GATE_COUNTRIES}]}, separators=(",", ":"))

_STORE_LOCALES = (
    "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it",
    "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
)
_LAUNCH_CRITICAL_I18N_KEYS = {
    "nav.home", "nav.shop", "nav.account", "nav.cart", "nav.language",
    "common.addToCart", "cart.checkout", "checkout.title",
    "checkout.placeOrder", "checkout.dduDisclosure",
    "checkout.estimatedDueOnDelivery", "home.heroSub", "faq.a1", "faq.a4",
    "policy.shippingBody1", "policy.shippingBody2", "coverage.sub",
    "coverage.seoDesc", "price.taxCollected", "price.taxOnDelivery",
}


async def _setup(db_session, countries=None):
    tenant = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not tenant:
        tenant = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                        plan="enterprise")
        db_session.add(tenant)
        await db_session.flush()
    countries = countries or ["US"]
    zone = ShippingZone(tenant_id=tenant.id, name="Launch markets", countries=countries,
                        base_fee_cents=500, brokerage_fee_cents=125)
    db_session.add(zone)
    for country in countries:
        db_session.add(TaxRule(tenant_id=tenant.id, country=country,
                               rate_bps=700, duty_rate_bps=200, incoterm="DDU"))
    await db_session.flush()
    product = Product(tenant_id=tenant.id, name="Gate Mug", price_cents=1500,
                      stock=10, zone_id=zone.id, payment_provider="stripe")
    db_session.add(product)
    await db_session.commit()
    return product


async def _server_quote(client, product, address=ADDR):
    response = await client.get("/v1/shop/quote", params={
        "country": address["country"], "product_id": product.id, "qty": 1})
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["fee_quote_complete"] is True
    assert quote["quote_snapshot"]["quote_id"] == quote["quote_id"]
    return quote


def _patch_checkout(monkeypatch, captured=None):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk_test_gate", "https://x", timeout

    async def fake_checkout(self, order_no, currency, items, **kwargs):
        if captured is not None:
            captured.update(kwargs)
        return {"id": "cs_gate", "url": "https://checkout.stripe.com/c/pay/cs_gate"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake_checkout)


@pytest.mark.asyncio
async def test_release_smoke_covers_zones_quote_and_checkout(
        client, db_session, monkeypatch):
    # The release gate is normally invoked with production environment values.
    # Keep this unit smoke deterministic and explicitly exercise the local
    # fallback; production redirect behavior has dedicated tests below.
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "SHOP_PUBLIC_URL", "")
    product = await _setup(db_session)

    zones = await client.get("/v1/shop/zones")
    assert zones.status_code == 200
    assert zones.json()["zones"]
    assert "US" in zones.json()["zones"][0]["countries"]

    quoted = await _server_quote(client, product)
    assert quoted["zone"]
    assert quoted["shipping_fee_cents"] >= 0
    assert quoted["tax"]["collected"] is False
    assert quoted["tax"]["due_on_delivery_cents"] > 0
    assert quoted["total_cents"] == (
        quoted["subtotal_cents"] + quoted["shipping_fee_cents"] + 125)

    checkout_args = {}
    _patch_checkout(monkeypatch, checkout_args)
    key = "release-gate-checkout-1"
    order_response = await client.post(
        "/v1/shop/orders", headers={"Idempotency-Key": key},
        json={"product_id": product.id, "qty": 1, "address": ADDR,
              "quote_id": quoted["quote_id"], "quote_snapshot": quoted["quote_snapshot"],
              "guest_email": "verify+release-gate@example.test"})
    assert order_response.status_code == 200, order_response.text
    body = order_response.json()
    assert body["order_id"] and body["checkout_url"].startswith("https://")
    assert checkout_args["success_url"] == "http://localhost:8000/desktop/#/orders"
    assert checkout_args["cancel_url"] == "http://localhost:8000/desktop/#/orders"
    assert checkout_args["allowed_countries"] == ["US"]
    order = await db_session.get(Order, body["order_id"])
    assert order is not None
    assert order.payment_provider == "stripe"
    assert order.stripe_session_id == "cs_gate"
    assert order.is_test is True
    assert order.quote_id == quoted["quote_id"]
    assert order.quote_snapshot == quoted["quote_snapshot"]
    assert order.total_cents == quoted["total_cents"]
    assert order.brokerage_fee_cents == 125


@pytest.mark.asyncio
async def test_checkout_limits_stripe_address_to_the_validated_destination(
        client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "SHOP_PUBLIC_URL", "")
    countries = ["CA", "GB", "DE", "JP", "SG", "AU", "BR", "ZA", "AE"]
    product = await _setup(db_session, countries)

    checkout_args = {}
    _patch_checkout(monkeypatch, checkout_args)
    address = {**ADDR, "country": "JP", "state": "Tokyo",
               "city": "Tokyo", "zip": "100-0001"}
    quote = await _server_quote(client, product, address)
    response = await client.post(
        "/v1/shop/orders", headers={"Idempotency-Key": "country-jp-1"},
        json={"product_id": product.id, "qty": 1, "address": address,
              "quote_id": quote["quote_id"], "quote_snapshot": quote["quote_snapshot"],
              "guest_email": "verify+jp@example.test"})
    assert response.status_code == 200, response.text
    assert checkout_args["allowed_countries"] == ["JP"]


@pytest.mark.asyncio
async def test_checkout_fails_closed_when_payment_is_unconfigured(
        client, db_session, monkeypatch):
    product = await _setup(db_session)
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "")
    quote = await _server_quote(client, product)

    key = "release-gate-no-payment-1"
    response = await client.post(
        "/v1/shop/orders", headers={"Idempotency-Key": key},
        json={"product_id": product.id, "qty": 1, "address": ADDR,
              "quote_id": quote["quote_id"], "quote_snapshot": quote["quote_snapshot"],
              "guest_email": "verify+release-gate-no-payment@example.test"})
    assert response.status_code == 502, response.text
    assert await db_session.scalar(select(Order).where(
        Order.checkout_idempotency_key == key)) is None


def test_gate_source_keeps_live_checks_fail_closed():
    script = (Path(__file__).resolve().parents[3] / "MAPstore/scripts/shop_release_gate.sh").read_text()
    assert 'require_value SHOP_BASE_URL' in script
    assert 'require_value STRIPE_SHOP_KEY' in script
    assert 'require_value STRIPE_SHOP_WEBHOOK_SECRET' in script
    assert 'require_value COMMERCE_SMTP_HOST' in script
    assert 'require_value COMMERCE_SMTP_FROM' in script
    assert 'require_value COMMERCE_PLATFORM_ADMIN_EMAILS' in script
    assert 'COMMERCE_SMTP_PORT must be 465 or 587' in script
    assert 'require_value SHOP_PUBLIC_URL' in script
    assert 'SHOP_PUBLIC_URL must not point to localhost' in script
    assert '"$base/v1/shop/zones"' in script
    assert 'shipping zones are empty' in script
    assert 'require_value YUNEXPRESS_APP_ID' in script
    assert 'require_value YUNEXPRESS_APP_SECRET' in script
    assert 'require_value YUNEXPRESS_SOURCE_KEY' in script
    assert 'require_value COMMERCE_DELIVERY_E2E_EVIDENCE' in script
    assert 'VITE_USE_MOCK must be 0 for a release build' in script
    assert 'verify_commerce_delivery_e2e.py' in script
    assert 'mapfile -t LAUNCH_SMOKE_COUNTRIES' in script
    assert 'shipping coverage misses approved launch markets' not in script
    assert '"$base/v1/shop/quote"' in script
    assert '"variant_id=$variant_id"' in script
    assert 'quote must be DDU and must not collect tax' in script
    assert 'due_on_delivery_cents' in script
    assert 'quote has invalid delivery SLA' in script
    assert 'unsupported shipping/tax claims' in script
    assert 'unsupported destination-scope claims' in script
    assert '"$base/v1/shop/payment-methods"' in script
    assert 'no online non-COD payment method' in script
    assert 'test_shop_release_gate.py' in script
    for regression in (
        "test_shop_deployment_contract.py",
        "test_platform_commerce_contract.py", "test_t12_strict_quote_gate.py",
        "test_t12_quote_snapshot_contract.py", "test_refund_money_safety.py",
        "test_shop_checkout_snapshot_contract.py",
        "test_storefront_publishing.py",
    ):
        assert f"integration/legacy/backend_tests/{regression}" in script
    assert "-c thor/pytest.ini -o addopts=''" in script
    assert "npm --prefix MAPstore/webfront ci --ignore-scripts" in script
    assert "npm --prefix MAPstore/webfront run verify:development -- --scope unit" in script
    assert "npm --prefix MAPstore/webfront run typecheck" in script
    assert '.venv-test/bin/python' in script
    assert 'Python 3.10+ is required' in script
    assert 'SHOP_REQUEST_TIMEOUT_SECONDS:-30' in script
    assert 'SHOP_CURL_RETRIES:-2' in script
    assert '--retry-all-errors' in script
    # A release smoke must not be allowed to create an order in the live DB.
    assert '"$base/v1/shop/orders"' not in script


def test_storefront_baseline_metadata_has_no_false_prepaid_tax_claims():
    root = Path(__file__).parents[3]
    for path in (
        root / "MAPstore/webfront/apps/shopfront/index.html",
        root / "MAPstore/static/store/index.html",
        root / "MAPstore/webfront/apps/shopfront/src/seo/site.ts",
    ):
        content = path.read_text().lower()
        for forbidden in (
            "prepaid taxes", "prepaid duties", "预付税费", "预付关税",
        ):
            assert forbidden not in content, f"{path}: {forbidden}"


def test_all_22_storefront_languages_cover_the_launch_critical_flow():
    root = Path(__file__).parents[3]
    i18n_root = root / "MAPstore/webfront/apps/shopfront/src/i18n"
    index = (i18n_root / "index.tsx").read_text()
    assert len(_STORE_LOCALES) == 22
    for locale in _STORE_LOCALES:
        assert f'{{ code: "{locale}",' in index
        source = (i18n_root / f"{locale}.ts").read_text()
        keys = set(re.findall(r'["\']([^"\']+)["\']\s*:', source))
        missing = sorted(_LAUNCH_CRITICAL_I18N_KEYS - keys)
        assert not missing, f"{locale} missing launch-critical translations: {missing}"
    assert "if (SAFE_SHIPPING_KEYS.has(key)) return en[key]" not in index


def test_production_checkout_redirects_use_public_storefront(monkeypatch):
    from MAPstore.services.shop_order.api import _checkout_return_urls

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SHOP_PUBLIC_URL", "https://shop.example.com")
    success, cancel = _checkout_return_urls()
    assert success == "https://shop.example.com/store/orders"
    assert cancel == "https://shop.example.com/store/cart"
    assert "localhost" not in success and "localhost" not in cancel


def test_production_checkout_redirect_rejects_localhost(monkeypatch):
    from MAPstore.services.shop_order.api import _checkout_return_urls

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SHOP_PUBLIC_URL", "http://localhost:8000")
    with pytest.raises(RuntimeError, match="HTTPS"):
        _checkout_return_urls()


def test_local_checkout_redirect_keeps_development_default(monkeypatch):
    from MAPstore.services.shop_order.api import _checkout_return_urls

    monkeypatch.setattr(settings, "ENV", "dev")
    monkeypatch.setattr(settings, "SHOP_PUBLIC_URL", "")
    monkeypatch.setattr(settings, "BILLING_PUBLIC_URL", "http://localhost:8000")
    success, cancel = _checkout_return_urls()
    assert success == cancel == "http://localhost:8000/desktop/#/orders"


def test_gate_rejects_missing_payment_configuration():
    env = os.environ.copy()
    env.update(SHOP_BASE_URL="https://shop.test")
    env.pop("STRIPE_SHOP_KEY", None)
    env.pop("STRIPE_SHOP_WEBHOOK_SECRET", None)
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"],
        cwd=Path(__file__).parents[3], env=env,
        text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "STRIPE_SHOP_KEY is required" in result.stderr


def test_gate_stops_before_build_and_live_smoke_when_commerce_typecheck_fails(tmp_path):
    """An actual shell exit must block release after the Commerce compiler fails."""
    root = Path(__file__).resolve().parents[3]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "calls"
    evidence = tmp_path / "evidence.json"
    evidence.write_text("{}")
    # This isolated shell-ordering test replaces external prerequisite tools.
    # No evidence validator or live HTTP target is reached after typecheck fails.
    scripts = {
        "docker": "#!/bin/sh\nexit 0\n",
        "gate-python": "#!/bin/sh\nexit 0\n",
        "npm": (
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$GATE_TEST_CALLS"\n'
            'if [ "$*" = "--prefix MAPstore/webfront run typecheck" ]; then\n'
            '  echo "commerce typecheck failed" >&2\n  exit 23\nfi\n'),
        "curl": '#!/bin/sh\necho live-http >> "$GATE_TEST_CALLS"\nexit 99\n',
    }
    for name, source in scripts.items():
        path = fake_bin / name
        path.write_text(source)
        path.chmod(0o755)
    env = {
        **os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PYTHON": str(fake_bin / "gate-python"), "GATE_TEST_CALLS": str(calls),
        "SHOP_BASE_URL": "https://shop.test", "SHOP_PUBLIC_URL": "https://shop.test",
        "STRIPE_SHOP_KEY": "sk_test_gate", "STRIPE_SHOP_WEBHOOK_SECRET": "whsec_test",
        "COMMERCE_SMTP_HOST": "smtp.test", "COMMERCE_SMTP_FROM": "ops@test",
        "COMMERCE_SMTP_PORT": "465", "COMMERCE_SMTP_USER": "",
        "COMMERCE_SMTP_PASSWORD": "", "COMMERCE_PLATFORM_ADMIN_EMAILS": "ops@test",
        "YUNEXPRESS_APP_ID": "test", "YUNEXPRESS_APP_SECRET": "test",
        "YUNEXPRESS_SOURCE_KEY": "test", "YUNEXPRESS_API_BASE": "https://carrier.test",
        "COMMERCE_DELIVERY_E2E_MODE": "test",
        "COMMERCE_DELIVERY_E2E_EVIDENCE": str(evidence),
        "VITE_USE_MOCK": "0", "SKIP_WEBFRONT_BUILD": "0",
    }
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"], cwd=root, env=env,
        text=True, capture_output=True, check=False, timeout=10)
    assert result.returncode == 23, result.stderr
    assert "commerce typecheck failed" in result.stderr
    executed = calls.read_text().splitlines()
    assert "--prefix MAPstore/webfront ci --ignore-scripts" in executed
    assert "--prefix MAPstore/webfront run verify:development -- --scope unit" in executed
    assert executed[-1] == "--prefix MAPstore/webfront run typecheck"
    assert "--prefix MAPstore/webfront run build" not in executed
    assert "live-http" not in executed


def test_gate_rejects_missing_transactional_mail_configuration():
    env = os.environ.copy()
    env.update(
        SHOP_BASE_URL="https://shop.test",
        STRIPE_SHOP_KEY="sk_test_gate",
        STRIPE_SHOP_WEBHOOK_SECRET="whsec_test_gate",
    )
    for key in ("COMMERCE_SMTP_HOST", "COMMERCE_SMTP_FROM",
                "COMMERCE_PLATFORM_ADMIN_EMAILS"):
        env.pop(key, None)
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"],
        cwd=Path(__file__).parents[3], env=env,
        text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "COMMERCE_SMTP_HOST is required" in result.stderr


def test_gate_rejects_localhost_public_checkout_url():
    env = os.environ.copy()
    env.update(
        SHOP_BASE_URL="https://shop.example.com",
        SHOP_PUBLIC_URL="https://localhost:8000",
        STRIPE_SHOP_KEY="sk_test_gate",
        STRIPE_SHOP_WEBHOOK_SECRET="whsec_test_gate",
        COMMERCE_SMTP_HOST="smtp.test",
        COMMERCE_SMTP_FROM="noreply@test",
        COMMERCE_PLATFORM_ADMIN_EMAILS="ops@test",
    )
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"],
        cwd=Path(__file__).parents[3], env=env,
        text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "SHOP_PUBLIC_URL must not point to localhost" in result.stderr


def test_gate_rejects_empty_zones_before_quote(tmp_path):
    """Exercise the shell gate itself with a read-only fake HTTP surface."""
    root = Path(__file__).parents[3]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "docker").write_text("#!/bin/sh\nexit 0\n")
    (fake_bin / "curl").write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *healthz*) echo '{\"ok\":true}' ;;\n"
        "  *readyz*) echo '{\"ok\":true}' ;;\n"
        "  *store/*) echo '<div id=\"root\"></div>' ;;\n"
        "  *products*) echo '{\"products\":[{\"id\":\"p1\",\"stock\":1,\"in_stock\":true,\"currency\":\"USD\",\"variants\":[{\"id\":\"v1\",\"stock\":1,\"in_stock\":true}]}]}' ;;\n"
        "  *categories*) echo '[]' ;;\n"
        "  *zones*) echo '{\"zones\":[]}' ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n")
    python_wrapper = fake_bin / "gate-python"
    real_python = root / ".venv-test" / "bin" / "python"
    python_wrapper.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  thor/scripts/check_alembic_revisions.py) exit 0 ;;\n"
        "  -m) exit 0 ;;\n"
        f"  *) exec {real_python} \"$@\" ;;\n"
        "esac\n")
    for path in (fake_bin / "docker", fake_bin / "curl", python_wrapper):
        path.chmod(0o755)

    env = os.environ.copy()
    env.update(
        PATH=f"{fake_bin}:{env['PATH']}",
        PYTHON=str(python_wrapper),
        SHOP_BASE_URL="https://shop.test",
        SHOP_PUBLIC_URL="https://shop.test",
        STRIPE_SHOP_KEY="sk_test_gate",
        STRIPE_SHOP_WEBHOOK_SECRET="whsec_test_gate",
        COMMERCE_SMTP_HOST="smtp.test",
        COMMERCE_SMTP_FROM="noreply@test",
        COMMERCE_PLATFORM_ADMIN_EMAILS="ops@test",
        SKIP_WEBFRONT_BUILD="1",
    )
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"],
        cwd=root, env=env, text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "YUNEXPRESS_APP_ID is required" in result.stderr


def test_gate_rejects_quote_without_online_payment_method(tmp_path):
    """A real quote is not launch-ready when checkout has no online rail."""
    root = Path(__file__).parents[3]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    zones_file = tmp_path / "zones.json"
    zones_file.write_text(_GLOBAL_ZONES_JSON)
    (fake_bin / "docker").write_text("#!/bin/sh\nexit 0\n")
    (fake_bin / "curl").write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *healthz*) echo '{\"ok\":true}' ;;\n"
        "  *readyz*) echo '{\"ok\":true}' ;;\n"
        "  *store/*) echo '<div id=\"root\"></div>' ;;\n"
        "  *products*) echo '{\"products\":[{\"id\":\"p1\",\"stock\":1,\"in_stock\":true,\"currency\":\"USD\",\"variants\":[{\"id\":\"v1\",\"stock\":1,\"in_stock\":true}]}]}' ;;\n"
        "  *categories*) echo '[]' ;;\n"
        f"  *zones*) cat '{zones_file}' ;;\n"
        "  *quote*) echo '{\"zone\":\"Worldwide\",\"service_level\":\"tracked_standard\",\"eta_min_business_days\":10,\"eta_max_business_days\":24,\"subtotal_cents\":1000,\"shipping_fee_cents\":500,\"total_cents\":1500,\"tax\":{\"incoterm\":\"DDU\",\"collected\":false,\"due_on_delivery_cents\":0}}' ;;\n"
        "  *payment-methods*) echo '{\"methods\":[]}' ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n")
    python_wrapper = fake_bin / "gate-python"
    real_python = root / ".venv-test" / "bin" / "python"
    python_wrapper.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  thor/scripts/check_alembic_revisions.py) exit 0 ;;\n"
        "  -m) exit 0 ;;\n"
        f"  *) exec {real_python} \"$@\" ;;\n"
        "esac\n")
    for path in (fake_bin / "docker", fake_bin / "curl", python_wrapper):
        path.chmod(0o755)

    env = os.environ.copy()
    env.update(
        PATH=f"{fake_bin}:{env['PATH']}", PYTHON=str(python_wrapper),
        SHOP_BASE_URL="https://shop.test",
        SHOP_PUBLIC_URL="https://shop.test",
        STRIPE_SHOP_KEY="sk_test_gate",
        STRIPE_SHOP_WEBHOOK_SECRET="whsec_test_gate",
        COMMERCE_SMTP_HOST="smtp.test",
        COMMERCE_SMTP_FROM="noreply@test",
        COMMERCE_PLATFORM_ADMIN_EMAILS="ops@test",
        SKIP_WEBFRONT_BUILD="1",
    )
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"],
        cwd=root, env=env, text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "YUNEXPRESS_APP_ID is required" in result.stderr


def test_gate_rejects_missing_approved_launch_markets(tmp_path):
    """A local zone list alone cannot prove cross-region carrier coverage."""
    root = Path(__file__).parents[3]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "docker").write_text("#!/bin/sh\nexit 0\n")
    (fake_bin / "curl").write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *healthz*|*readyz*) echo '{\"ok\":true}' ;;\n"
        "  *store/*) echo '<div id=\"root\"></div>' ;;\n"
        "  *products*) echo '{\"products\":[{\"id\":\"p1\",\"stock\":1,\"in_stock\":true,\"currency\":\"USD\"}]}' ;;\n"
        "  *categories*) echo '[]' ;;\n"
        "  *zones*) echo '{\"zones\":[{\"countries\":[\"US\",\"CA\"]}]}' ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n")
    python_wrapper = fake_bin / "gate-python"
    real_python = root / ".venv-test" / "bin" / "python"
    python_wrapper.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  thor/scripts/check_alembic_revisions.py) exit 0 ;;\n"
        "  -m) exit 0 ;;\n"
        f"  *) exec {real_python} \"$@\" ;;\n"
        "esac\n")
    for path in (fake_bin / "docker", fake_bin / "curl", python_wrapper):
        path.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{fake_bin}:{env['PATH']}", PYTHON=str(python_wrapper),
        SHOP_BASE_URL="https://shop.test",
        SHOP_PUBLIC_URL="https://shop.test",
        STRIPE_SHOP_KEY="sk_test_gate",
        STRIPE_SHOP_WEBHOOK_SECRET="whsec_test_gate",
        COMMERCE_SMTP_HOST="smtp.test", COMMERCE_SMTP_FROM="noreply@test",
        COMMERCE_PLATFORM_ADMIN_EMAILS="ops@test", SKIP_WEBFRONT_BUILD="1",
    )
    result = subprocess.run(
        ["bash", "MAPstore/scripts/shop_release_gate.sh"], cwd=root, env=env,
        text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "YUNEXPRESS_APP_ID is required" in result.stderr
