"""商家提现支付通道网关（联调用）。

设计要点：
- 默认 PAYOUT_PROVIDER="stub" 且 PAYOUT_SANDBOX=True → 不真实出金，仅返回成功。
  这是为了 CI / 本机 / 联调阶段安全：打款动作不会真的把钱转出去。
- 配置真实通道（stripe / wise / paypal）+ PAYOUT_SANDBOX=False 时，才真正调用
  对应支付机构 API。各真实通道 SDK 懒加载，缺失时调用即报错并提示安装，
  不影响其余功能与结算状态机。
- settle_payout 在 approve 时调用网关：
  · 成功 → 标记 paid 并写入 external_ref（支付机构交易号）
  · 失败 → 保持 requested，记录错误到 admin_note，留给人工重试（钱没出去就不改状态）

接入真实通道的步骤（等你给沙箱密钥）：
1. 配 PAYOUT_PROVIDER=stripe|wise|paypal 与对应密钥环境变量
2. PAYOUT_SANDBOX=False
3. 在对应 Gateway 的 payout() 里补全对真实 SDK 的调用（Stripe 已给最小可用示例）
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.config import settings

log = logging.getLogger(__name__)


@dataclass
class PayoutResult:
    success: bool
    provider: str
    transaction_id: str = ""
    error: str = ""
    raw: dict = field(default_factory=dict)


class PayoutGateway:
    provider: str = "base"

    async def payout(self, *, amount_cents: int, currency: str, method: str,
                     account_info: str, payout_id: str,
                     tenant_id: str) -> PayoutResult:
        raise NotImplementedError

    async def query_status(self, external_ref: str) -> str | None:
        """查询支付机构侧打款状态（paid/pending/failed/None=不支持）。"""
        return None

    def verify_webhook(self, payload: bytes, signature: str) -> dict | None:
        """校验并解析支付机构 webhook。返回事件 dict；校验失败/不支持返回 None。

        沙箱（PAYOUT_SANDBOX）下由调用方直接以测试事件喂入，不在此验签。
        """
        return None


class StubPayoutGateway(PayoutGateway):
    """沙箱桩：不真实出金，直接返回成功。CI/本机默认走这里。"""

    provider = "stub"

    async def payout(self, *, amount_cents: int, currency: str, method: str,
                     account_info: str, payout_id: str,
                     tenant_id: str) -> PayoutResult:
        import asyncio

        if settings.PAYOUT_STUB_LATENCY > 0:
            await asyncio.sleep(settings.PAYOUT_STUB_LATENCY)
        return PayoutResult(success=True, provider="stub",
                            transaction_id=f"stub_{payout_id}")

    async def query_status(self, external_ref: str) -> str:
        return "paid" if external_ref.startswith("stub_") else None


class StripePayoutGateway(PayoutGateway):
    """Stripe Payouts（最小可用示例：直接对平台账户出金）。

    真实多商家场景应使用 Stripe Connect（Express/Standard），
    以 destination 指向商家连通账户。此处先给可联调的骨架。
    幂等：以 payout_id 作 Idempotency-Key，重复打款不会双出。
    """

    provider = "stripe"

    async def payout(self, *, amount_cents: int, currency: str, method: str,
                     account_info: str, payout_id: str,
                     tenant_id: str) -> PayoutResult:
        if not settings.STRIPE_SECRET_KEY:
            return PayoutResult(success=False, provider="stripe",
                                error="STRIPE_SECRET_KEY 未配置")
        try:
            import stripe
        except ImportError:
            return PayoutResult(success=False, provider="stripe",
                                error="stripe SDK 未安装（pip install stripe）")
        stripe.api_key = settings.STRIPE_SECRET_KEY
        try:
            po = stripe.Payout.create(
                amount=int(amount_cents), currency=(currency or "usd").lower(),
                method="standard", description=f"payout {payout_id}",
                idempotency_key=payout_id,
            )
            return PayoutResult(success=True, provider="stripe",
                                transaction_id=po.get("id", ""), raw=dict(po))
        except Exception as ex:  # 真实通道异常不阻断业务状态机
            log.warning("stripe payout failed: %s", ex)
            return PayoutResult(success=False, provider="stripe", error=str(ex))

    async def query_status(self, external_ref: str) -> str | None:
        if not settings.STRIPE_SECRET_KEY:
            return None
        try:
            import stripe
        except ImportError:
            return None
        stripe.api_key = settings.STRIPE_SECRET_KEY
        try:
            po = stripe.Payout.retrieve(external_ref)
            st = (po.get("status") or "").lower()
            return {"paid": "paid", "pending": "pending",
                    "in_transit": "pending", "failed": "failed"}.get(st)
        except Exception:
            return None

    def verify_webhook(self, payload: bytes, signature: str) -> dict | None:
        secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", "")
        if not secret:
            return None
        try:
            import stripe
        except ImportError:
            return None
        stripe.api_key = settings.STRIPE_SECRET_KEY
        try:
            event = stripe.Webhook.construct_event(payload, signature, secret)
            return event
        except Exception as ex:
            log.warning("stripe webhook verify failed: %s", ex)
            return None


class WisePayoutGateway(PayoutGateway):
    """Wise（原 TransferWise）出金骨架。需接入 wise 官方 SDK。

    联调路径：用 WISE_API_TOKEN 调 /v1/quotes + /v1/transfers，
    回调以 X-Signature-SHA256（HMAC）验签。当前为骨架，待 SDK/直接 HTTP 接入。
    """

    provider = "wise"

    async def payout(self, *, amount_cents: int, currency: str, method: str,
                     account_info: str, payout_id: str,
                     tenant_id: str) -> PayoutResult:
        if not settings.WISE_API_TOKEN:
            return PayoutResult(success=False, provider="wise",
                                error="WISE_API_TOKEN 未配置")
        # TODO: 调 Wise quote + transfer 创建出金；当前返回未实现
        return PayoutResult(success=False, provider="wise",
                            error="Wise 适配未实现（待接入 wise 官方 SDK）")

    def verify_webhook(self, payload: bytes, signature: str) -> dict | None:
        token = settings.WISE_API_TOKEN
        if not token or not signature:
            return None
        import hashlib
        import hmac

        exp = hmac.new(token.encode(), payload, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(exp, signature):
            return None
        import json

        try:
            return json.loads(payload)
        except Exception:
            return None


class PaypalPayoutGateway(PayoutGateway):
    """PayPal Payouts 出金骨架。需接入 paypalrestsdk / direct REST。

    联调路径：用 PAYPAL_CLIENT_ID + PAYPAL_SECRET 拿 OAuth token，
    调 /v1/payments/payouts 发起批量付款；回调经 webhook 验签。当前骨架。
    """

    provider = "paypal"

    async def payout(self, *, amount_cents: int, currency: str, method: str,
                     account_info: str, payout_id: str,
                     tenant_id: str) -> PayoutResult:
        if not (settings.PAYPAL_CLIENT_ID and settings.PAYPAL_SECRET):
            return PayoutResult(success=False, provider="paypal",
                                error="PAYPAL 凭据未配置")
        # TODO: 调 PayPal payouts 发起付款；当前返回未实现
        return PayoutResult(success=False, provider="paypal",
                            error="PayPal Payouts 适配未实现（待接入 paypalrestsdk）")


_GATEWAYS = {
    "stripe": StripePayoutGateway,
    "wise": WisePayoutGateway,
    "paypal": PaypalPayoutGateway,
}


def gateway_for_provider(provider: str) -> PayoutGateway:
    """按 provider 名返回对应网关实例（用于 webhook 验签路由）。"""
    gw_cls = _GATEWAYS.get((provider or "").lower())
    return gw_cls() if gw_cls else StubPayoutGateway()


def get_payout_gateway() -> PayoutGateway:
    """按配置返回网关实例；沙箱/桩/off → Stub（不真实出金）。"""
    if settings.PAYOUT_SANDBOX:
        return StubPayoutGateway()
    if settings.PAYOUT_PROVIDER in ("stub", "off", ""):
        return StubPayoutGateway()
    gw_cls = _GATEWAYS.get(settings.PAYOUT_PROVIDER)
    if gw_cls is None:
        return StubPayoutGateway()
    return gw_cls()
