"""收单网关注册表。用法照 `payout_gateway.get_payout_gateway()`：按 provider
名取实例；未知/未配置一律安全降级，不抛异常（异常只在真实调用失败时才有）。

B6-5 起真正的选路在 ``channels.get_payment_provider(db, name, country=...)``：
这里的 ``instantiate_provider`` 只负责「名字 → 类」，密钥注入由选路层做。
"""
from __future__ import annotations

from .base import CheckoutResult, PaymentError, PaymentProvider
from .channels import (get_payment_provider, rotate_channel_secrets,
                       startup_self_check)

_PROVIDERS: dict[str, type[PaymentProvider]] = {}


def _registry() -> dict[str, type[PaymentProvider]]:
    if not _PROVIDERS:
        from .stripe import StripePaymentProvider
        from .acceptance import T12AcceptancePaymentProvider
        _PROVIDERS["stripe"] = StripePaymentProvider
        _PROVIDERS["t12_acceptance"] = T12AcceptancePaymentProvider
    return _PROVIDERS


def instantiate_provider(name: str, *, secret: str = "") -> PaymentProvider:
    """按 provider 名构造实例；未知名字返回未配置的 stub。

    不查库、不解密。带密钥的选路走 ``get_payment_provider``。
    """
    cls = _registry().get((name or "").lower())
    return cls(secret=secret) if cls else PaymentProvider()


__all__ = ["CheckoutResult", "PaymentError", "PaymentProvider",
           "get_payment_provider", "instantiate_provider",
           "rotate_channel_secrets", "startup_self_check"]
