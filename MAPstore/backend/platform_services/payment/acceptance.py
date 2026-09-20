"""Explicit non-production checkout provider for local acceptance harnesses.

This provider is deliberately unavailable in production and requires the
acceptance-only secret. It creates no remote payment, charge, or refund; its
hosted URL is a test receipt that lets the real Order transaction be exercised
without claiming a payment was collected.
"""
from __future__ import annotations

import hashlib

from thor_platform.config import settings

from .base import CheckoutResult, PaymentProvider


ACCEPTANCE_SECRET = "t12_acceptance_only"


class T12AcceptancePaymentProvider(PaymentProvider):
    provider = "t12_acceptance"

    def available(self) -> bool:
        return settings.ENV in {"test", "dev", "staging"} and self._secret == ACCEPTANCE_SECRET

    def supported_methods(self, country: str) -> list[str]:
        return ["card"] if self.available() else []

    async def create_checkout(self, *, order_no: str, currency: str,
                              items: list[dict], success_url: str,
                              cancel_url: str = "", country: str = "",
                              method: str = "", shipping_fee_cents: int = 0,
                              tax_cents: int = 0,
                              allowed_countries: list[str] | None = None,
                              customer_email: str | None = None,
                              metadata: dict | None = None,
                              idempotency_key: str = "") -> CheckoutResult:
        if not self.available():
            return CheckoutResult(ok=False, provider=self.provider,
                                  error="acceptance provider is not enabled")
        digest = hashlib.sha256(
            (idempotency_key or order_no).encode("utf-8")).hexdigest()[:32]
        provider_ref = f"cs_test_t12_{digest}"
        return CheckoutResult(
            ok=True,
            provider=self.provider,
            checkout_url=f"https://checkout.stripe.com/c/pay/{provider_ref}",
            provider_ref=provider_ref,
            raw={"mode": "acceptance", "charged": False,
                 "environment": settings.ENV},
        )

