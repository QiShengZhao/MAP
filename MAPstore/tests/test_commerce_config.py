import ast
import importlib
import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_settings_has_an_owned_module_without_thor_imports():
    path = ROOT / "MAPstore/core/config.py"
    assert path.is_file(), "Commerce must own its runtime configuration module"

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            imports.append(node.module or "")

    assert not [name for name in imports
                if name.split(".", 1)[0] in {"thor", "thor.core"}]


def _commerce_settings_class():
    spec = importlib.util.find_spec("MAPstore.core.config")
    assert spec is not None, "CommerceSettings must be implemented in MAPstore.core.config"
    return importlib.import_module("MAPstore.core.config").CommerceSettings


def _valid_order_settings(**overrides):
    values = {
        "_env_file": None,
        "ENV": "production",
        "SERVICE_ROLE": "shop-order",
        "COMMERCE_JWT_KEYS": {"commerce-1": "commerce-test-jwt-secret-with-more-than-32-bytes"},
        "COMMERCE_JWT_ACTIVE_KID": "commerce-1",
        "COMMERCE_INTERNAL_TOKEN": "commerce-test-internal-token-with-more-than-32-bytes",
        "CORS_ORIGINS": ["https://shop.example"],
        "TRUSTED_HOSTS": ["shop.example"],
        "SECURE_COOKIES": True,
        "SHOP_PUBLIC_URL": "https://shop.example",
        "COMMERCE_SECRET_ENCRYPTION_KEYS": "payment-keyring-is-configured",
        "COMMERCE_S3_ACCESS_KEY": "commerce-access",
        "COMMERCE_S3_SECRET_KEY": "commerce-secret",
        "COMMERCE_S3_BUCKET": "agent-artifacts",
        "STRIPE_SHOP_WEBHOOK_SECRET": "whsec_test_secret_123456",
    }
    values.update(overrides)
    return _commerce_settings_class()(**values)


def test_commerce_settings_reads_only_its_nacos_environment(monkeypatch):
    # Import before enabling Commerce Nacos: module startup uses the process
    # environment, while this assertion is about a fresh explicit settings
    # instance and must not contact the configured remote service.
    settings_class = _commerce_settings_class()
    monkeypatch.setenv("COMMERCE_NACOS_ENABLED", "true")
    monkeypatch.setenv("COMMERCE_NACOS_DATA_ID", "commerce-stage")
    monkeypatch.setenv("NACOS_ENABLED", "false")
    monkeypatch.setenv("NACOS_DATA_ID", "thor-config")

    settings = settings_class(_env_file=None)

    assert settings.NACOS_ENABLED is True
    assert settings.NACOS_DATA_ID == "commerce-stage"
    assert not hasattr(settings, "THOR_AGENT_ENV")
    assert not hasattr(settings, "DATABASE_URL")


def test_commerce_nacos_defaults_to_its_own_data_id(monkeypatch):
    settings_class = _commerce_settings_class()
    monkeypatch.delenv("COMMERCE_NACOS_DATA_ID", raising=False)
    monkeypatch.setenv("NACOS_DATA_ID", "thor-config")

    settings = settings_class(_env_file=None)

    assert settings.NACOS_DATA_ID == "commerce-config"


def test_commerce_settings_parses_compose_cors_allowlist():
    settings = _commerce_settings_class()(
        _env_file=None,
        CORS_ORIGINS="[https://shop.example,https://erp.example]",
    )

    assert settings.CORS_ORIGINS == [
        "https://shop.example", "https://erp.example"]


def test_commerce_object_storage_ignores_legacy_generic_s3_environment(monkeypatch):
    settings_class = _commerce_settings_class()
    monkeypatch.setenv("S3_ACCESS_KEY", "thor-access")
    monkeypatch.setenv("S3_SECRET_KEY", "thor-secret")
    monkeypatch.setenv("S3_BUCKET", "thor-bucket")
    for name in ("COMMERCE_S3_ACCESS_KEY", "COMMERCE_S3_SECRET_KEY",
                 "COMMERCE_S3_BUCKET"):
        monkeypatch.delenv(name, raising=False)

    settings = settings_class(_env_file=None)

    assert settings.COMMERCE_S3_ACCESS_KEY == ""
    assert settings.COMMERCE_S3_SECRET_KEY == ""
    assert settings.COMMERCE_S3_BUCKET == ""


def test_commerce_security_settings_use_only_commerce_namespaced_values(monkeypatch):
    settings_class = _commerce_settings_class()
    monkeypatch.setenv("MAX_BODY_BYTES", "7")
    monkeypatch.setenv("RATE_LIMIT_DEFAULT", "1/second")
    monkeypatch.setenv("GA_MEASUREMENT_ID", "G-thor")
    monkeypatch.setenv("GA_API_SECRET", "thor-secret")
    monkeypatch.setenv("STOREFRONT_PREVIEW_FRAME_ANCESTORS", '["*"]')
    monkeypatch.setenv("COMMERCE_MAX_BODY_BYTES", "4096")
    monkeypatch.setenv("COMMERCE_RATE_LIMIT_DEFAULT", "30/minute")
    monkeypatch.setenv("COMMERCE_GA_MEASUREMENT_ID", "G-commerce")
    monkeypatch.setenv("COMMERCE_GA_API_SECRET", "commerce-secret")
    monkeypatch.setenv(
        "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS",
        '["\'self\'", "https://editor.shop.example"]')

    settings = settings_class(_env_file=None)

    assert settings.MAX_BODY_BYTES == 4096
    assert settings.COMMERCE_RATE_LIMIT_DEFAULT == "30/minute"
    assert settings.COMMERCE_GA_MEASUREMENT_ID == "G-commerce"
    assert settings.COMMERCE_GA_API_SECRET == "commerce-secret"
    assert settings.COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS == [
        "'self'", "https://editor.shop.example"]


def test_commerce_preview_frame_ancestor_setting_rejects_wildcards():
    with pytest.raises(ValueError, match="absolute origin"):
        _commerce_settings_class()(
            _env_file=None,
            COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS=["*"])


def test_commerce_rate_limit_default_rejects_invalid_unit_or_count():
    settings_class = _commerce_settings_class()
    with pytest.raises(ValueError, match="count/second|minute|hour"):
        settings_class(_env_file=None, COMMERCE_RATE_LIMIT_DEFAULT="0/day")


def test_commerce_order_production_settings_keep_security_gates():
    settings = _valid_order_settings()
    assert settings.SERVICE_ROLE == "shop-order"

    with pytest.raises(RuntimeError, match="PRODUCTION CONFIG REFUSED") as exc:
        _valid_order_settings(
            COMMERCE_JWT_KEYS={"commerce-1": "short"},
            COMMERCE_INTERNAL_TOKEN="short",
            CORS_ORIGINS=["*"],
            TRUSTED_HOSTS=["*"],
            SECURE_COOKIES=False,
            SHOP_PUBLIC_URL="http://localhost:8000",
            COMMERCE_SECRET_ENCRYPTION_KEYS="",
            COMMERCE_S3_ACCESS_KEY="",
            COMMERCE_S3_SECRET_KEY="",
            COMMERCE_S3_BUCKET="",
            STRIPE_SHOP_WEBHOOK_SECRET="",
        )
    message = str(exc.value)
    assert "JWT active keyring" in message
    assert "COMMERCE_INTERNAL_TOKEN" in message
    assert "CORS_ORIGINS" in message
    assert "TRUSTED_HOSTS" in message
    assert "SECURE_COOKIES" in message
    assert "SHOP_PUBLIC_URL" in message
    assert "COMMERCE_SECRET_ENCRYPTION_KEYS" in message
    assert "COMMERCE_S3_ACCESS_KEY" in message
    assert "COMMERCE_S3_SECRET_KEY" in message
    assert "COMMERCE_S3_BUCKET" in message
    assert "STRIPE_SHOP_WEBHOOK_SECRET" in message


def test_commerce_erp_production_requires_a_supplier_webhook_secret():
    settings_class = _commerce_settings_class()
    values = {
        "_env_file": None,
        "ENV": "production",
        "SERVICE_ROLE": "shop-erp",
        "COMMERCE_JWT_KEYS": {"commerce-1": "commerce-test-jwt-secret-with-more-than-32-bytes"},
        "COMMERCE_JWT_ACTIVE_KID": "commerce-1",
        "COMMERCE_INTERNAL_TOKEN": "commerce-test-internal-token-with-more-than-32-bytes",
        "CORS_ORIGINS": ["https://erp.example"],
        "TRUSTED_HOSTS": ["erp.example"],
        "SECURE_COOKIES": True,
        "COMMERCE_S3_ACCESS_KEY": "commerce-access",
        "COMMERCE_S3_SECRET_KEY": "commerce-secret",
        "COMMERCE_S3_BUCKET": "agent-artifacts",
    }

    valid = settings_class(**{
        **values, "ERP_SUPPLIER_WEBHOOK_SECRET": "s" * 32})
    assert valid.SERVICE_ROLE == "shop-erp"

    with pytest.raises(RuntimeError, match="ERP_SUPPLIER_WEBHOOK_SECRET"):
        settings_class(**values)


def test_commerce_identity_production_requires_its_own_authorities():
    settings_class = _commerce_settings_class()
    commerce_key = "commerce-identity-signing-key-at-least-32-bytes"
    values = {
        "_env_file": None,
        "ENV": "production",
        "SERVICE_ROLE": "commerce-identity",
        "COMMERCE_IDENTITY_DATABASE_URL": "postgresql+asyncpg://identity:pw@identity-db/identity",
        "COMMERCE_REDIS_URL": "redis://identity-redis:6379/0",
        "COMMERCE_OTP_PEPPER": "p" * 32,
        "COMMERCE_REQUIRE_EMAIL_CODE": True,
        "COMMERCE_SMTP_HOST": "smtp.example",
        "COMMERCE_SMTP_PORT": 587,
        "COMMERCE_SMTP_FROM": "noreply@example.com",
        "COMMERCE_JWT_KEYS": {"commerce-1": commerce_key},
        "COMMERCE_JWT_ACTIVE_KID": "commerce-1",
        "COMMERCE_INTERNAL_TOKEN": "commerce-test-internal-token-with-more-than-32-bytes",
        # Identity must not require the unrelated Thor/shared runtime token.
        "JWT_SECRET": "",
        "JWT_KEYS": {},
    }

    assert settings_class(**values).SERVICE_ROLE == "commerce-identity"
    with pytest.raises(RuntimeError, match="JWT active keyring"):
        settings_class(**{**values, "COMMERCE_JWT_KEYS": {}})
    with pytest.raises(RuntimeError, match="independent from Thor"):
        settings_class(**{
            **values,
            "COMMERCE_JWT_KEYS": {"commerce-1": "thor-key-at-least-32-bytes-long-enough"},
            "JWT_SECRET": "thor-key-at-least-32-bytes-long-enough",
        })
    with pytest.raises(RuntimeError, match="values must be unique"):
        settings_class(**{
            **values,
            "COMMERCE_JWT_KEYS": {
                "commerce-1": commerce_key, "commerce-2": commerce_key,
            },
        })


def test_commerce_production_needs_no_thor_jwt_secret(monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("JWT_KEYS", raising=False)
    settings = _valid_order_settings(JWT_SECRET="", JWT_KEYS={})
    assert settings.JWT_SECRET == settings.COMMERCE_JWT_KEYS[settings.COMMERCE_JWT_ACTIVE_KID]


def test_legacy_thor_key_is_only_used_to_reject_reuse(monkeypatch):
    thor_key = "thor-test-signing-key-with-more-than-32-bytes"
    monkeypatch.setenv("JWT_SECRET", thor_key)
    configured = _valid_order_settings()
    assert configured.JWT_SECRET != thor_key
    with pytest.raises(RuntimeError, match="independent from Thor"):
        _valid_order_settings(COMMERCE_JWT_KEYS={"commerce-1": thor_key})


@pytest.mark.parametrize("keys,active", [({}, "commerce-1"), ({"commerce-1": "short"}, "commerce-1"), ({"commerce-1": "c" * 32}, "unknown")])
def test_all_commerce_roles_require_independent_jwt_keyring(keys, active):
    with pytest.raises(RuntimeError, match="JWT active keyring"):
        _valid_order_settings(COMMERCE_JWT_KEYS=keys, COMMERCE_JWT_ACTIVE_KID=active)
