import pytest

from app.config import Settings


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
