"""Commerce-owned application settings.

This module deliberately does not import Thor configuration.  Settings are
limited to values consumed by MAPstore runtime code; Thor/Agent flags are not
accepted as Commerce authority.
"""
from __future__ import annotations

import json
import logging
import os
from contextvars import ContextVar
from typing import Any
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)
from pydantic_settings.sources import EnvSettingsSource

log = logging.getLogger("commerce.config")
_DEFER_PRODUCTION_VALIDATION: ContextVar[bool] = ContextVar(
    "commerce_defer_production_validation", default=False)


class _CorsAllowlistEnvSource(EnvSettingsSource):
    """Pass the CORS value through so the validator can parse Compose lists."""

    def decode_complex_value(self, field_name, field, value):
        if field_name == "CORS_ORIGINS":
            return value
        return super().decode_complex_value(field_name, field, value)


class CommerceConfigurationError(RuntimeError):
    """A Commerce configuration source is missing or invalid."""


class CommerceSettings(BaseSettings):
    """Only Commerce-consumed settings, with role-specific production gates."""

    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", populate_by_name=True)

    ENV: str = "dev"
    SERVICE_ROLE: str = ""

    # Commerce owns this setting even while some deployments temporarily point
    # it at the same Redis database used by the legacy identity authority.
    COMMERCE_REDIS_URL: str = Field(
        default="", validation_alias="COMMERCE_REDIS_URL")
    COMMERCE_IDENTITY_DATABASE_URL: str = Field(
        default="", validation_alias="COMMERCE_IDENTITY_DATABASE_URL")
    COMMERCE_IDENTITY_URL: str = Field(
        default="", validation_alias="COMMERCE_IDENTITY_URL")
    COMMERCE_ERP_SERVICE_URL: str = Field(
        default="", validation_alias="COMMERCE_ERP_SERVICE_URL")
    COMMERCE_CATALOG_SERVICE_URL: str = Field(
        default="", validation_alias="COMMERCE_CATALOG_SERVICE_URL")
    COMMERCE_ORDER_SERVICE_URL: str = Field(
        default="", validation_alias="COMMERCE_ORDER_SERVICE_URL")
    COMMERCE_PLATFORM_TENANT_ID: str = Field(
        default="", validation_alias="COMMERCE_PLATFORM_TENANT_ID")
    THOR_PLATFORM_SERVICE_URL: str = Field(
        default="", validation_alias="THOR_PLATFORM_SERVICE_URL")
    # Commerce never accepts Thor human sessions; cutover imports records, not tokens.
    COMMERCE_AUTH_MODE: Literal["commerce"] = Field(
        default="commerce", validation_alias="COMMERCE_AUTH_MODE")
    COMMERCE_JWT_KEYS: dict[str, str] = Field(
        default_factory=dict, validation_alias="COMMERCE_JWT_KEYS", repr=False)
    COMMERCE_JWT_ACTIVE_KID: str = Field(
        default="", validation_alias="COMMERCE_JWT_ACTIVE_KID")
    COMMERCE_SMTP_HOST: str = ""
    COMMERCE_SMTP_PORT: int = 465
    COMMERCE_SMTP_USER: str = ""
    COMMERCE_SMTP_PASSWORD: str = ""
    COMMERCE_SMTP_FROM: str = ""
    COMMERCE_S3_ENDPOINT: str = ""
    COMMERCE_S3_ACCESS_KEY: str = ""
    COMMERCE_S3_SECRET_KEY: str = ""
    COMMERCE_S3_BUCKET: str = ""
    COMMERCE_GA_MEASUREMENT_ID: str = ""
    COMMERCE_GA_API_SECRET: str = ""
    COMMERCE_NEWAPI_PUBLIC_URL: str = ""
    COMMERCE_RATE_LIMIT_DEFAULT: str = "120/minute"
    COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS: list[str] = ["'self'"]
    COMMERCE_OTP_PEPPER: str = ""
    COMMERCE_PLATFORM_ADMIN_EMAILS: str = ""
    COMMERCE_EMAIL_CODE_TTL_SECONDS: int = 600
    COMMERCE_REQUIRE_EMAIL_CODE: bool = True
    COMMERCE_LINE_CHANNEL_ACCESS_TOKEN: str = ""
    COMMERCE_WHATSAPP_ACCESS_TOKEN: str = ""
    COMMERCE_WHATSAPP_PHONE_NUMBER_ID: str = ""
    COMMERCE_WHATSAPP_API_VERSION: str = "v20.0"
    OTEL_EXPORTER_OTLP_ENDPOINT: str = Field(
        default="", validation_alias="COMMERCE_OTEL_EXPORTER_OTLP_ENDPOINT")
    OTEL_EXPORTER_HEADERS: str = Field(
        default="", validation_alias="COMMERCE_OTEL_EXPORTER_HEADERS")

    # Nacos values are intentionally namespaced; generic NACOS_* remains Thor's.
    NACOS_ENABLED: bool = Field(
        default=False, validation_alias="COMMERCE_NACOS_ENABLED")
    NACOS_SERVER: str = Field(
        default="http://nacos:8848", validation_alias="COMMERCE_NACOS_SERVER")
    NACOS_NAMESPACE: str = Field(
        default="", validation_alias="COMMERCE_NACOS_NAMESPACE")
    NACOS_GROUP: str = Field(
        default="DEFAULT_GROUP", validation_alias="COMMERCE_NACOS_GROUP")
    NACOS_DATA_ID: str = Field(
        default="commerce-config", validation_alias="COMMERCE_NACOS_DATA_ID")
    NACOS_USERNAME: str = Field(
        default="", validation_alias="COMMERCE_NACOS_USERNAME")
    NACOS_PASSWORD: str = Field(
        default="", validation_alias="COMMERCE_NACOS_PASSWORD")
    NACOS_SERVICE_NAME: str = Field(
        default="", validation_alias="COMMERCE_NACOS_SERVICE_NAME")
    NACOS_IP: str = Field(
        default="", validation_alias="COMMERCE_NACOS_IP")

    # Legacy Thor values are optional comparison inputs, never signing authority.
    LEGACY_JWT_SECRET: str = Field(default="", validation_alias="JWT_SECRET", repr=False)
    LEGACY_JWT_KEYS: dict[str, str] = Field(
        default_factory=dict, validation_alias="JWT_KEYS", repr=False)
    COMMERCE_INTERNAL_TOKEN: str = Field(default="", repr=False)
    COMMERCE_THOR_SERVICE_CREDENTIALS: str = Field(default="", repr=False)
    COMMERCE_THOR_CONNECTOR_TOKEN: str = Field(default="", repr=False)
    COMMERCE_THOR_ANALYTICS_TOKEN: str = Field(default="", repr=False)
    COMMERCE_THOR_MODEL_TOKEN: str = Field(default="", repr=False)

    @property
    def JWT_SECRET(self) -> str:
        """Existing Commerce HMAC consumers use the active Commerce-owned key."""
        return self.COMMERCE_JWT_KEYS.get(self.COMMERCE_JWT_ACTIVE_KID, "")

    @property
    def INTERNAL_TOKEN(self) -> str:
        """Compatibility name for Commerce signers, never the generic env key."""
        return self.COMMERCE_INTERNAL_TOKEN

    SECURE_COOKIES: bool = False
    CORS_ORIGINS: list[str] = [
        "http://localhost:8000", "http://127.0.0.1:8000",
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:5174", "http://127.0.0.1:5174",
    ]
    TRUSTED_HOSTS: list[str] = ["*"]
    MAX_BODY_BYTES: int = Field(
        default=2 * 1024 * 1024, validation_alias="COMMERCE_MAX_BODY_BYTES")
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    SEO_SOCIAL_LINKS: list[str] = []

    AGENT_SERVICE_URL: str = ""
    ANALYTICS_VIA_DORIS_ENABLED: bool = False
    BILLING_PUBLIC_URL: str = "http://localhost:8000"
    DOMAIN_EVENTS_KAFKA_ENABLED: bool = False
    DOMAIN_EVENTS_SHADOW_INTERVAL_SEC: int = 3600
    DOMAIN_EVENTS_SHADOW_REPORT_ENABLED: bool = False
    COMMERCE_KAFKA_ENABLED: bool = False
    COMMERCE_EVENT_BUS: Literal["redis", "kafka"] = "redis"
    COMMERCE_KAFKA_BOOTSTRAP: str = "kafka:9092"
    COMMERCE_KAFKA_RF: int = 1
    COMMERCE_KAFKA_SECURITY_PROTOCOL: str = "PLAINTEXT"
    COMMERCE_KAFKA_SASL_MECHANISM: str = "SCRAM-SHA-512"
    COMMERCE_KAFKA_SASL_USERNAME: str = ""
    COMMERCE_KAFKA_SASL_PASSWORD: str = ""
    COMMERCE_KAFKA_SSL_CAFILE: str = ""
    COMMERCE_KAFKA_TOPIC_DOMAIN_EVENTS: str = "domain-events"
    COMMERCE_SCHEMA_REGISTRY_URL: str = "http://schema-registry:8081"
    COMMERCE_SCHEMA_REGISTRY_USER: str = ""
    COMMERCE_SCHEMA_REGISTRY_PASSWORD: str = ""
    ERP_AI_ENABLED: bool = True
    ERP_AI_MODEL: str = ""
    ERP_AI_TIMEOUT: float = 30.0
    ERP_STATS_CACHE_TTL: int = 0
    ERP_SUPPLIER_WEBHOOK_SECRET: str = ""
    EVENT_BUS: str = "redis"
    # Transitional Thor configuration retained for non-event Commerce modules.
    KAFKA_BOOTSTRAP: str = "kafka:9092"
    KAFKA_TOPIC_DOMAIN_EVENTS: str = "domain-events"

    NEWAPI_BASE_URL: str = ""
    NEWAPI_PUBLIC_URL: str = ""
    PAYOUT_MAX_RETRIES: int = 2
    PAYOUT_PROVIDER: str = "stub"
    PAYOUT_RETRY_BACKOFF: float = 0.5
    PAYOUT_SANDBOX: bool = True
    PAYOUT_STUB_LATENCY: float = 0.0
    PAYOUT_STRIPE_WEBHOOK_SECRET: str = Field(default="", repr=False)
    PAYOUT_WISE_WEBHOOK_SECRET: str = Field(default="", repr=False)
    PAYPAL_CLIENT_ID: str = ""
    PAYPAL_SECRET: str = ""
    SHOP_ABANDONED_CHECKOUT_MINUTES: int = 60
    SHOP_ABANDONED_CHECKOUT_POLL_SECONDS: int = 300
    SHOP_PUBLIC_URL: str = ""
    STRIPE_SECRET_KEY: str = ""
    STRIPE_SHOP_KEY: str = ""
    STRIPE_SHOP_WEBHOOK_SECRET: str = ""
    COMMERCE_SECRET_ENCRYPTION_KEYS: str = ""
    SUPPLY_1688_ACCESS_TOKEN: str = ""
    SUPPLY_1688_API_SECRET: str = ""
    SUPPLY_1688_APP_KEY: str = ""
    SUPPLY_1688_GATEWAY: str = "https://gw.open.1688.com/openapi"
    AMAZON_SP_API_REGION: str = "na"
    AMAZON_CLIENT_ID: str = ""
    AMAZON_CLIENT_SECRET: str = ""
    AMAZON_REFRESH_TOKEN: str = ""
    AMAZON_MARKETPLACE_ID: str = ""
    TEMU_APP_KEY: str = ""
    TEMU_APP_SECRET: str = ""
    TEMU_ACCESS_TOKEN: str = ""
    TIKTOK_SHOP_APP_KEY: str = ""
    TIKTOK_SHOP_APP_SECRET: str = ""
    TIKTOK_SHOP_ACCESS_TOKEN: str = ""
    TIKTOK_SHOP_SHOP_ID: str = ""
    TRACK17_API_BASE: str = "https://api.17track.net/track/v2.2"
    TRACK17_API_KEY: str = ""
    TRACK17_POLL_MINUTES: int = 30
    FOURPX_APP_KEY: str = ""
    FOURPX_APP_SECRET: str = ""
    WAFFO_STORE_ID: str = ""
    COMMERCE_WAFFO_MERCHANT_ID: str = ""
    COMMERCE_WAFFO_MERCHANT_PRIVATE_KEY: str = ""
    COMMERCE_WAFFO_API_BASE: str = ""
    WISE_API_TOKEN: str = ""

    @classmethod
    def settings_customise_sources(
            cls, settings_cls,
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, _CorsAllowlistEnvSource(settings_cls),
                dotenv_settings, file_secret_settings)

    @field_validator("LEGACY_JWT_KEYS", "COMMERCE_JWT_KEYS", "CORS_ORIGINS", "TRUSTED_HOSTS",
                     "SEO_SOCIAL_LINKS", "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS",
                     mode="before")
    @classmethod
    def _parse_json_list_or_dict(cls, value: Any):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                raw = value.strip()
                if raw.startswith("[") and raw.endswith("]"):
                    values = [item.strip().strip("'\"")
                              for item in raw[1:-1].split(",")]
                    if values and all(values):
                        return values
                return value
        return value

    @field_validator("COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS")
    @classmethod
    def _validate_commerce_preview_frame_ancestors(
            cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError(
                "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS must not be empty")
        normalized: list[str] = []
        for value in values:
            source = value.strip()
            if source in {"'self'", "self"}:
                normalized.append("'self'")
                continue
            parsed = urlsplit(source)
            if (parsed.scheme not in {"http", "https"} or not parsed.netloc
                    or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment):
                raise ValueError(
                    "COMMERCE_STOREFRONT_PREVIEW_FRAME_ANCESTORS entries "
                    "must be 'self' or an absolute origin")
            normalized.append(f"{parsed.scheme}://{parsed.netloc}")
        return list(dict.fromkeys(normalized))

    @field_validator("COMMERCE_RATE_LIMIT_DEFAULT")
    @classmethod
    def _validate_commerce_rate_limit_default(cls, value: str) -> str:
        try:
            count_text, unit = value.split("/", 1)
            count = int(count_text)
        except (AttributeError, ValueError) as exc:
            raise ValueError(
                "COMMERCE_RATE_LIMIT_DEFAULT must use count/second|minute|hour") from exc
        if count < 1 or unit not in {"second", "minute", "hour"}:
            raise ValueError(
                "COMMERCE_RATE_LIMIT_DEFAULT must use count/second|minute|hour")
        return value

    @model_validator(mode="after")
    def _production_hardening(self):
        if self.ENV != "production" or _DEFER_PRODUCTION_VALIDATION.get():
            return self

        role = (self.SERVICE_ROLE or "").strip().lower()
        shop_roles = {"shop-catalog", "shop-order", "shop-support", "shop-erp"}
        identity_role = role == "commerce-identity"
        problems: list[str] = []
        if role not in shop_roles | {"commerce-identity"}:
            problems.append("SERVICE_ROLE must identify a Commerce service")
        from MAPstore.core.service_credentials import (
            validate_service_token, validate_thor_service_credentials)
        try:
            validate_service_token(self.COMMERCE_INTERNAL_TOKEN, production=True)
        except ValueError:
            problems.append("COMMERCE_INTERNAL_TOKEN required (>=32 bytes and nonblank)")
        keys = self.COMMERCE_JWT_KEYS
        active = self.COMMERCE_JWT_ACTIVE_KID
        if (not keys or active not in keys or any(
                not kid or not isinstance(secret, str)
                or len(secret.encode("utf-8")) < 32
                for kid, secret in keys.items())):
            problems.append("Commerce JWT active keyring must be configured")
        if keys and len(set(keys.values())) != len(keys):
            problems.append("Commerce JWT keyring values must be unique")
        legacy_keys = set(self.LEGACY_JWT_KEYS.values()) | {
            self.LEGACY_JWT_SECRET, os.environ.get("JWT_SECRET", "")}
        if any(secret in legacy_keys for secret in keys.values()):
            problems.append("Commerce JWT keys must be independent from Thor")
        if self.COMMERCE_THOR_SERVICE_CREDENTIALS:
            try:
                validate_thor_service_credentials(
                    self.COMMERCE_THOR_SERVICE_CREDENTIALS,
                    internal_token=self.COMMERCE_INTERNAL_TOKEN,
                    connector_token=self.COMMERCE_THOR_CONNECTOR_TOKEN,
                    extra_tokens=(self.COMMERCE_THOR_ANALYTICS_TOKEN,
                                  self.COMMERCE_THOR_MODEL_TOKEN),
                    production=True)
            except ValueError:
                problems.append("COMMERCE_THOR_SERVICE_CREDENTIALS is invalid")
        if self.COMMERCE_THOR_CONNECTOR_TOKEN:
            try:
                validate_service_token(self.COMMERCE_THOR_CONNECTOR_TOKEN, production=True)
            except ValueError:
                problems.append("COMMERCE_THOR_CONNECTOR_TOKEN must be >=32 bytes and nonblank")
            if self.COMMERCE_THOR_CONNECTOR_TOKEN == self.COMMERCE_INTERNAL_TOKEN:
                problems.append("COMMERCE_THOR_CONNECTOR_TOKEN must be independent")
        cross_tokens = [self.COMMERCE_THOR_CONNECTOR_TOKEN]
        for field in ("COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN"):
            value = getattr(self, field)
            if not value:
                continue
            try:
                validate_service_token(value, production=True)
            except ValueError:
                problems.append(f"{field} must be >=32 bytes and nonblank")
            if value == self.COMMERCE_INTERNAL_TOKEN or value in cross_tokens:
                problems.append(f"{field} must be independent")
            cross_tokens.append(value)
        if identity_role:
            identity_url = self.COMMERCE_IDENTITY_DATABASE_URL.strip()
            if not identity_url.startswith("postgresql+asyncpg://"):
                problems.append(
                    "COMMERCE_IDENTITY_DATABASE_URL must use PostgreSQL asyncpg")
            if not self.COMMERCE_REDIS_URL.strip():
                problems.append("COMMERCE_REDIS_URL is required")
            if len(self.COMMERCE_OTP_PEPPER.encode("utf-8")) < 32:
                problems.append("COMMERCE_OTP_PEPPER must be >=32 bytes")
            if not self.COMMERCE_REQUIRE_EMAIL_CODE:
                problems.append("COMMERCE_REQUIRE_EMAIL_CODE must be true")
            if (self.COMMERCE_SMTP_PORT not in {465, 587}
                    or not self.COMMERCE_SMTP_HOST.strip()
                    or not (self.COMMERCE_SMTP_FROM.strip()
                            or self.COMMERCE_SMTP_USER.strip())):
                problems.append("Commerce SMTP must be configured for identity")
            if problems:
                raise RuntimeError(
                    "PRODUCTION CONFIG REFUSED:\n- " + "\n- ".join(problems))
            return self
        if "*" in self.CORS_ORIGINS:
            problems.append("CORS_ORIGINS must not contain '*'")
        if "*" in self.TRUSTED_HOSTS:
            problems.append("TRUSTED_HOSTS must be explicit")
        if not self.SECURE_COOKIES:
            problems.append("SECURE_COOKIES must be true")
        if role == "shop-catalog" and not self.COMMERCE_PLATFORM_TENANT_ID.strip():
            problems.append("COMMERCE_PLATFORM_TENANT_ID is required for catalog maintenance")
        if role == "shop-erp" and len(self.ERP_SUPPLIER_WEBHOOK_SECRET) < 32:
            problems.append(
                "ERP_SUPPLIER_WEBHOOK_SECRET must be >=32 bytes in production")
        if role in {"shop-order", "shop-erp"}:
            if not self.COMMERCE_S3_ACCESS_KEY.strip():
                problems.append("COMMERCE_S3_ACCESS_KEY is required")
            if not self.COMMERCE_S3_SECRET_KEY.strip():
                problems.append("COMMERCE_S3_SECRET_KEY is required")
            if not self.COMMERCE_S3_BUCKET.strip():
                problems.append("COMMERCE_S3_BUCKET is required")
        if role == "shop-order":
            shop_url = self.SHOP_PUBLIC_URL.strip().rstrip("/")
            parsed_shop_url = urlsplit(shop_url) if shop_url else None
            if not shop_url:
                problems.append(
                    "SHOP_PUBLIC_URL is required for production checkout redirects")
            elif parsed_shop_url.scheme != "https" or not parsed_shop_url.netloc:
                problems.append("SHOP_PUBLIC_URL must be an absolute HTTPS URL")
            elif (parsed_shop_url.hostname or "").lower() in {
                    "localhost", "127.0.0.1", "::1"}:
                problems.append("SHOP_PUBLIC_URL must not point to localhost")
            if not self.COMMERCE_SECRET_ENCRYPTION_KEYS.strip():
                problems.append(
                    "COMMERCE_SECRET_ENCRYPTION_KEYS is required for production payment-channel custody")
            webhook_secrets = [item.strip() for item in
                               self.STRIPE_SHOP_WEBHOOK_SECRET.split(",")
                               if item.strip()]
            if not webhook_secrets or any(
                    not item.startswith("whsec_") or len(item) < 16
                    for item in webhook_secrets):
                problems.append(
                    "STRIPE_SHOP_WEBHOOK_SECRET requires one or more valid whsec_ values")

        if problems:
            raise RuntimeError("PRODUCTION CONFIG REFUSED:\n- " + "\n- ".join(problems))
        return self


_NACOS_LOCKED_FIELDS = frozenset({
    "LEGACY_JWT_SECRET", "LEGACY_JWT_KEYS",
    "COMMERCE_INTERNAL_TOKEN", "COMMERCE_THOR_SERVICE_CREDENTIALS",
    "COMMERCE_THOR_CONNECTOR_TOKEN",
    "COMMERCE_THOR_ANALYTICS_TOKEN", "COMMERCE_THOR_MODEL_TOKEN",
    "ENV", "SERVICE_ROLE", "COMMERCE_REDIS_URL",
    "COMMERCE_IDENTITY_DATABASE_URL", "COMMERCE_IDENTITY_URL",
    "COMMERCE_PLATFORM_TENANT_ID",
    "COMMERCE_AUTH_MODE",
    "COMMERCE_JWT_KEYS",
    "COMMERCE_JWT_ACTIVE_KID", "NACOS_ENABLED", "NACOS_SERVER",
    "NACOS_NAMESPACE", "NACOS_GROUP", "NACOS_DATA_ID",
    "NACOS_USERNAME", "NACOS_PASSWORD", "NACOS_SERVICE_NAME", "NACOS_IP",
    "COMMERCE_SMTP_HOST", "COMMERCE_SMTP_PORT", "COMMERCE_SMTP_USER",
    "COMMERCE_SMTP_PASSWORD", "COMMERCE_SMTP_FROM",
    "COMMERCE_PLATFORM_ADMIN_EMAILS",
    "COMMERCE_OTP_PEPPER",
    "COMMERCE_EMAIL_CODE_TTL_SECONDS", "COMMERCE_REQUIRE_EMAIL_CODE",
    "COMMERCE_LINE_CHANNEL_ACCESS_TOKEN", "COMMERCE_WHATSAPP_ACCESS_TOKEN",
    "COMMERCE_WHATSAPP_PHONE_NUMBER_ID",
})


def load_nacos_overrides(base: CommerceSettings) -> dict[str, Any]:
    """Load only Commerce-declared, non-bootstrap values from Commerce Nacos."""
    if not base.NACOS_ENABLED:
        return {}

    from MAPstore.core.nacos_client import NacosClient

    client = NacosClient(
        server=base.NACOS_SERVER,
        namespace=base.NACOS_NAMESPACE,
        username=base.NACOS_USERNAME,
        password=base.NACOS_PASSWORD,
    )
    try:
        data = client.get_config_json(base.NACOS_DATA_ID, base.NACOS_GROUP)
        if not isinstance(data, dict):
            raise CommerceConfigurationError(
                "Commerce Nacos config is missing or invalid")
        known = CommerceSettings.model_fields.keys()
        return {
            key: value for key, value in data.items()
            if key in known and key not in _NACOS_LOCKED_FIELDS
        }
    except CommerceConfigurationError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.error("Commerce Nacos configuration fetch failed")
        raise CommerceConfigurationError(
            "Commerce Nacos configuration fetch failed") from exc
    finally:
        client.close()


def load_settings(*, _env_file: str | None = ".env") -> CommerceSettings:
    """Build settings and revalidate after any trusted Commerce Nacos overlay."""
    token = _DEFER_PRODUCTION_VALIDATION.set(True)
    try:
        base = CommerceSettings(_env_file=_env_file)
    finally:
        _DEFER_PRODUCTION_VALIDATION.reset(token)
    overrides = load_nacos_overrides(base)
    # Validate once after the remote overlay. This allows Nacos to own runtime
    # secrets without ever letting the unvalidated bootstrap object escape.
    return CommerceSettings(**{**base.model_dump(), **overrides})


settings = load_settings()
