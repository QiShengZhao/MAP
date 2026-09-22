import pytest

from thor_platform.config import Settings


def test_agent_delegation_limits_have_approved_defaults():
    config = Settings(_env_file=None)

    assert config.AGENT_DELEGATION_MAX_DEPTH == 8
    assert config.AGENT_DELEGATION_TIMEOUT_SECONDS == 900


@pytest.mark.parametrize("setting", [
    "AGENT_DELEGATION_MAX_DEPTH",
    "AGENT_DELEGATION_TIMEOUT_SECONDS",
])
@pytest.mark.parametrize("value", [0, -1, 1.5, "not-an-integer", True])
def test_agent_delegation_limits_require_positive_integers(setting, value):
    with pytest.raises((TypeError, ValueError)):
        Settings(_env_file=None, **{setting: value})


def test_cors_allowlist_recovers_compose_unquoted_list(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "[https://a.example,https://b.example]")
    assert Settings(_env_file=None).CORS_ORIGINS == [
        "https://a.example", "https://b.example"]


def _production_settings(**overrides):
    values = {
        "ENV": "production",
        "JWT_SECRET": "j" * 32,
        "CORS_ORIGINS": ["https://erp.example.com"],
        "TRUSTED_HOSTS": ["erp.example.com"],
        "KAFKA_SECURITY_PROTOCOL": "SASL_SSL",
        "SANDBOX_BACKEND": "docker",
        "SANDBOX_DOCKER_ALLOW_NET": False,
        "INTERNAL_TOKEN": "i" * 32,
        "SECURE_COOKIES": True,
        "RISK_WEBHOOK_SECRET": "r" * 32,
        "ERP_SUPPLIER_WEBHOOK_SECRET": "e" * 32,
        "SHOP_PUBLIC_URL": "https://shop.example.com",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("domain_key", [
    "CATALOG_DATABASE_URL", "ORDER_DATABASE_URL",
    "SUPPORT_DATABASE_URL", "ERP_DATABASE_URL",
])
def test_production_service_accepts_only_its_own_database_url(domain_key):
    """A production shop Secret must not need the other three credentials."""
    urls = {key: "" for key in (
        "CATALOG_DATABASE_URL", "ORDER_DATABASE_URL",
        "SUPPORT_DATABASE_URL", "ERP_DATABASE_URL")}
    urls[domain_key] = f"postgresql+asyncpg://svc@db/{domain_key.lower()}"
    cfg = _production_settings(**urls)
    assert getattr(cfg, domain_key) == urls[domain_key]
    assert sum(bool(getattr(cfg, key)) for key in urls) == 1


def test_production_requires_erp_supplier_webhook_secret():
    with pytest.raises(RuntimeError, match="ERP_SUPPLIER_WEBHOOK_SECRET"):
        Settings(
            ENV="production",
            JWT_SECRET="j" * 32,
            CORS_ORIGINS=["https://erp.example.com"],
            TRUSTED_HOSTS=["erp.example.com"],
            KAFKA_SECURITY_PROTOCOL="SASL_SSL",
            SANDBOX_BACKEND="docker",
            SANDBOX_DOCKER_ALLOW_NET=False,
            INTERNAL_TOKEN="i" * 32,
            SECURE_COOKIES=True,
            RISK_WEBHOOK_SECRET="r" * 32,
            ERP_SUPPLIER_WEBHOOK_SECRET="",
        )


def _production_shop_settings(role: str, **overrides):
    values = {
        "ENV": "production",
        "SERVICE_ROLE": role,
        "JWT_SECRET": "j" * 32,
        "CORS_ORIGINS": ["https://shop.example.com"],
        "TRUSTED_HOSTS": ["shop.example.com"],
        "INTERNAL_TOKEN": "i" * 32,
        "SECURE_COOKIES": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("role", ["shop-catalog", "shop-support"])
def test_production_nonpayment_shop_services_do_not_require_agent_secrets(role):
    cfg = _production_shop_settings(role)
    assert cfg.ENV == "production"
    assert cfg.SERVICE_ROLE == role


def test_production_shop_order_requires_checkout_and_secret_custody():
    with pytest.raises(RuntimeError, match="SHOP_PUBLIC_URL"):
        _production_shop_settings(
            "shop-order", SECRET_ENCRYPTION_KEYS="not-empty",
            STRIPE_SHOP_WEBHOOK_SECRET="whsec_1234567890")
    with pytest.raises(RuntimeError, match="SECRET_ENCRYPTION_KEYS"):
        _production_shop_settings(
            "shop-order", SHOP_PUBLIC_URL="https://shop.example.com",
            STRIPE_SHOP_WEBHOOK_SECRET="whsec_1234567890")
    with pytest.raises(RuntimeError, match="STRIPE_SHOP_WEBHOOK_SECRET"):
        _production_shop_settings(
            "shop-order", SHOP_PUBLIC_URL="https://shop.example.com",
            SECRET_ENCRYPTION_KEYS="configured-by-secret-manager")
    cfg = _production_shop_settings(
        "shop-order", SHOP_PUBLIC_URL="https://shop.example.com",
        SECRET_ENCRYPTION_KEYS="configured-by-secret-manager",
        STRIPE_SHOP_WEBHOOK_SECRET=(
            "whsec_1234567890,whsec_0987654321"))
    assert cfg.SERVICE_ROLE == "shop-order"


def test_production_shop_erp_requires_only_its_supplier_webhook_secret():
    with pytest.raises(RuntimeError, match="ERP_SUPPLIER_WEBHOOK_SECRET"):
        _production_shop_settings("shop-erp")
    cfg = _production_shop_settings(
        "shop-erp", ERP_SUPPLIER_WEBHOOK_SECRET="e" * 32)
    assert cfg.SERVICE_ROLE == "shop-erp"


def test_production_rejects_compose_default_jwt_secret():
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        _production_settings(JWT_SECRET="dev-only-secret-change-in-production")


@pytest.mark.parametrize("url", ["", "http://shop.example.com",
                                  "https://localhost:8000"])
def test_production_rejects_unsafe_shop_checkout_redirect(url):
    with pytest.raises(RuntimeError, match="SHOP_PUBLIC_URL"):
        _production_settings(SHOP_PUBLIC_URL=url)
