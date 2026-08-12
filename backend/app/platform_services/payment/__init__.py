"""收单网关注册表。用法照 `payout_gateway.get_payout_gateway()`：按 provider
名取实例；未知/未配置一律安全降级，不抛异常（异常只在真实调用失败时才有）。
"""
from __future__ import annotations

from .base import CheckoutResult, PaymentError, PaymentProvider

_PROVIDERS: dict[str, type[PaymentProvider]] = {}


def _registry() -> dict[str, type[PaymentProvider]]:
    if not _PROVIDERS:
        from .stripe import StripePaymentProvider
        _PROVIDERS["stripe"] = StripePaymentProvider
    return _PROVIDERS


def get_payment_provider(name: str) -> PaymentProvider:
    """按 provider 名返回实例；未知名字返回未配置的 stub（``available()=False``）。"""
    cls = _registry().get((name or "").lower())
    return cls() if cls else PaymentProvider()


__all__ = ["CheckoutResult", "PaymentError", "PaymentProvider",
          "get_payment_provider"]
