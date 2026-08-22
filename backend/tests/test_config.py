import pytest

from app.config import Settings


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
