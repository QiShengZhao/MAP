"""收单侧支付网关抽象（买家侧付款，与 payout_gateway.py 的商家出金对称）。

二期批次 A 唯一的电商任务（docs/phase2/dev/commerce.md §4.1）：商城收单原本是
薄封装 `StripeShopClient`，但四个调用面（routes_platform.py / scheduler.py /
shop_erp/api.py / shop_order/api.py）直接依赖它，接 Adyen/Airwallex 就要在
四处撒 if-else。这里把它提升为接口，Stripe 降级为其中一个实现。

**不动 `stripe_shop.py`**：`StripePaymentProvider` 通过组合（懒加载 import）
包装现有 `StripeShopClient`，不改写它的任何实现——这样 ~20 个既有测试对
`stripe_shop.StripeShopClient` 的直接 monkeypatch 继续按原样生效，
批次 A 的验收标准「全部现有支付测试通过、行为零变化」才立得住。
"""
from __future__ import annotations

from dataclasses import dataclass, field


class PaymentError(RuntimeError):
    """支付网关调用失败（网络/API 错误）。未配置凭据不算这类——那种情况
    `available()` 返回 False，调用方应先检查它，不应该走到抛异常这条路。"""


@dataclass
class CheckoutResult:
    ok: bool
    provider: str
    checkout_url: str = ""
    provider_ref: str = ""          # session id / 后续 retrieve、refund 用它
    expires_at: str | None = None
    error: str = ""
    raw: dict = field(default_factory=dict)


class PaymentProvider:
    """收单网关接口。方法签名照 `PayoutGateway` 的模式：默认实现即安全桩，
    子类按需覆盖。"""

    provider: str = "stub"
    env_required: tuple[str, ...] = ()

    def __init__(self, secret: str = ""):
        # B6-5：通道表解密出的密钥。空串 = 没有注入，子类可回落 env。
        self._secret = secret

    def available(self) -> bool:
        """凭据是否已配置。False 时调用方不应发起真实请求。"""
        return False

    async def ping(self) -> dict:
        """连通性自测（B6-6）。成功 ``{ok: True}``；失败不抛，返回 error。"""
        return {"ok": False, "error": "provider not configured"}

    async def create_checkout(
            self, *, order_no: str, currency: str, items: list[dict],
            success_url: str, cancel_url: str = "", country: str = "",
            method: str = "", shipping_fee_cents: int = 0,
            tax_cents: int = 0, allowed_countries: list[str] | None = None,
            customer_email: str | None = None,
            metadata: dict | None = None,
            idempotency_key: str = "") -> CheckoutResult:
        """创建一次收银台会话。

        ``shipping_fee_cents``/``tax_cents``/``allowed_countries`` 是电商场景
        的实际必需字段（运费与税费需独立行项目展示、结算地域要限定收货国），
        不是文档草图签名的一部分，但真实调用点（下单收银台）离不开它们——
        接口签名必须覆盖真实用法，而不是削足适履迁就一个示意签名。
        """
        return CheckoutResult(ok=False, provider=self.provider,
                              error="provider not configured")

    async def retrieve(self, provider_ref: str) -> dict:
        """查询一次收银台会话的真实状态（取消前预检 / 继续支付）。"""
        return {}

    async def expire_checkout(self, provider_ref: str) -> dict:
        """Expire an unpaid hosted checkout during durable saga recovery."""
        return {"ok": False, "error": "provider does not support expiration"}

    async def refund(self, provider_ref: str, amount_cents: int = 0,
                     idempotency_key: str = "") -> dict:
        """退款；``amount_cents<=0`` 表示全额退。

        ``idempotency_key`` is optional so non-Stripe/stub providers keep their
        old contract. Providers that support remote retries should forward it
        to their API client.
        """
        return {"ok": False, "error": "provider not configured"}

    async def retrieve_refund(self, refund_ref: str) -> dict:
        """Read an existing refund so pending operations can converge safely."""
        return {}

    def verify_webhook(self, payload: bytes, sig: str) -> dict:
        """校验 webhook 签名并解析事件；校验失败返回空 dict（falsy）。"""
        return {}

    def normalize_webhook_event(self, event: dict) -> dict:
        """把 provider 原生事件翻成规范形状（B6-1）。

        handler 此前直读 ``obj.get("payment_intent")`` 等 Stripe 字段——
        接第二家收单时，webhook 处理就要整段复制。规范形状::

            {"kind":         "checkout_completed" | "refund" | "dispute"
                             | ""   # 不认识或与收单无关，调用方应直接忽略
             "event_id":     provider 事件号（幂等键）
             "order_ref":    业务订单号（我们塞进 metadata 的那个）
             "payment_ref":  收款引用（退款/对账用它定位订单）
             "amount_cents": 本次事件涉及金额
             "currency":     收款币种（ISO 4217 大写）
             "total_cents":  原始收款总额（退款对账区分全额/部分）
             "dispute_ref":  争议单号
             "reason":       争议原因
             "raw":          原生事件（渐进迁移期兜底）}

        默认实现一律 ``kind=""``——没写 normalizer 的 provider 其事件被
        安全忽略，而不是被按 Stripe 的字段猜。
        """
        return {"kind": "", "event_id": "", "order_ref": "",
                "payment_ref": "", "amount_cents": 0, "currency": "",
                "total_cents": 0,
                "dispute_ref": "", "reason": "", "raw": event}

    def supported_methods(self, country: str) -> list[str]:
        """该地区可用的本地支付方式（批次 B/E 的本地支付入口）。"""
        return []
