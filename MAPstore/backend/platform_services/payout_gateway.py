"""商家提现支付通道网关（联调用）。

设计要点：
- 默认 PAYOUT_PROVIDER="stub" 且 PAYOUT_SANDBOX=True → 不真实出金，仅返回成功。
  这是为了 CI / 本机 / 联调阶段安全：打款动作不会真的把钱转出去。
- 生产环境永远不会把 stub/sandbox 当作成功通道；缺少可用的真实通道时明确失败。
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

from MAPstore.core.config import settings

log = logging.getLogger(__name__)


@dataclass
class PayoutResult:
    success: bool
    provider: str
    transaction_id: str = ""
    # ``success`` means the provider accepted the request.  It does not imply
    # that money has reached the destination.  Only the explicit ``paid``
    # terminal state may advance our settlement ledger to paid; asynchronous
    # providers normally return ``pending`` and complete through a verified
    # webhook.
    transfer_status: str = "pending"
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
                            transaction_id=f"stub_{payout_id}",
                            transfer_status="paid")

    async def query_status(self, external_ref: str) -> str:
        return "paid" if external_ref.startswith("stub_") else None


class FailClosedPayoutGateway(PayoutGateway):
    """Production guard for an unusable payout configuration.

    Returning a failed result (rather than raising during service startup) keeps
    the payout record retryable while making it impossible for an operator to
    mistake an unconfigured production channel for a successful transfer.
    """

    provider = "unavailable"

    def __init__(self, error: str):
        self.error = error

    async def payout(self, **kwargs) -> PayoutResult:
        return PayoutResult(success=False, provider=self.provider,
                            error=self.error)

    def verify_webhook(self, payload: bytes, signature: str) -> dict | None:
        return None


class StripePayoutGateway(PayoutGateway):
    """Stripe Connect Payouts for one seller connected account.

    Stripe's normal Payout API acts on the platform account.  A seller payout
    must therefore carry a Connect account id (``acct_...``) and every API
    request is scoped with ``stripe_account``.  Missing/malformed account ids
    fail closed before any Stripe request is made.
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
        connected_account = _connected_account_id(account_info)
        if not connected_account:
            return PayoutResult(
                success=False, provider="stripe",
                error="Stripe Connect connected account is required")
        stripe.api_key = settings.STRIPE_SECRET_KEY
        try:
            po = stripe.Payout.create(
                amount=int(amount_cents), currency=(currency or "usd").lower(),
                method="standard", description=f"payout {payout_id}",
                idempotency_key=payout_id,
                stripe_account=connected_account,
            )
            provider_status = str(po.get("status") or "pending").lower()
            transfer_status = {
                "paid": "paid",
                "pending": "pending",
                "in_transit": "pending",
                "failed": "failed",
                "canceled": "failed",
                "cancelled": "failed",
            }.get(provider_status, "pending")
            accepted = transfer_status != "failed"
            return PayoutResult(success=accepted, provider="stripe",
                                transaction_id=po.get("id", ""),
                                transfer_status=transfer_status,
                                error=("provider returned terminal status "
                                       f"{provider_status}" if not accepted else ""),
                                raw=dict(po))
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
        # Payout webhooks use their own endpoint secret.  Keep the old secret
        # as a compatibility fallback for installations that predate this
        # setting, but never infer a secret from the body.
        dedicated = getattr(settings, "PAYOUT_STRIPE_WEBHOOK_SECRET", "")
        secret = dedicated
        if not secret and (settings.ENV or "").strip().lower() != "production":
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
    回调以 PAYOUT_WISE_WEBHOOK_SECRET 对 X-Signature-SHA256（HMAC）验签。
    当前出金仍为骨架，待 SDK/直接 HTTP 接入。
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
        # Wise's API token is not a webhook signing secret.  Keep the two
        # credentials separate so an API credential cannot accidentally become
        # the trust root for inbound callbacks.
        secret = getattr(settings, "PAYOUT_WISE_WEBHOOK_SECRET", "")
        if not secret or not signature:
            return None
        import hashlib
        import hmac

        exp = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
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


def _connected_account_id(account_info: str) -> str:
    """Extract an explicit Stripe Connect account id from a destination.

    ``account_info`` historically held a redacted bank label.  Accepting that
    value as a Stripe destination would silently route money to the platform,
    so only an explicit ``acct_`` id (or a JSON object containing one) is
    accepted.  Bank details are intentionally not interpreted here.
    """
    value = str(account_info or "").strip()
    if value.startswith("acct_") and len(value) >= 9:
        return value
    if not value.startswith("{"):
        return ""
    try:
        import json
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return ""
    if not isinstance(decoded, dict):
        return ""
    for key in ("connected_account", "connected_account_id", "account_id"):
        candidate = str(decoded.get(key) or "").strip()
        if candidate.startswith("acct_") and len(candidate) >= 9:
            return candidate
    return ""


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
    """按配置返回网关；开发沙箱可用 Stub，生产无效配置始终失败。"""
    provider = (settings.PAYOUT_PROVIDER or "").strip().lower()
    production = (settings.ENV or "").strip().lower() == "production"
    if production and settings.PAYOUT_SANDBOX:
        return FailClosedPayoutGateway(
            "payout sandbox is disabled in production")
    if settings.PAYOUT_SANDBOX:
        return StubPayoutGateway()
    if provider in ("stub", "off", ""):
        # Stub is available only through the explicit sandbox branch above.
        # PAYOUT_SANDBOX=False always means the operator requested a real
        # transfer, even in staging; silently switching back to Stub would make
        # a pre-production money test look successful without moving funds.
        return FailClosedPayoutGateway(
            "a real payout provider is required when payout sandbox is disabled")
    gw_cls = _GATEWAYS.get(provider)
    if gw_cls is None:
        return FailClosedPayoutGateway(
            f"unsupported payout provider: {provider or '<empty>'}")
    return gw_cls()
