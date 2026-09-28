"""B6-1：webhook 事件规范化（payment/base.py + stripe.py）。

handler 从「直读 Stripe 原生字段」改为消费规范形状——接第二家收单时
webhook 处理逻辑原样复用。这里钉住映射的每一条与两个安全默认。
"""
from MAPstore.backend.platform_services.payment.base import PaymentProvider
from MAPstore.backend.platform_services.payment.stripe import StripePaymentProvider


def _stripe(etype: str, obj: dict, event_id: str = "evt_1") -> dict:
    return {"id": event_id, "type": etype, "data": {"object": obj}}


def test_checkout_completed_maps_all_reference_fields():
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "checkout.session.completed",
        {"mode": "payment", "id": "cs_test_1", "payment_intent": "pi_123",
         "payment_status": "paid", "amount_total": 8600, "currency": "usd",
         "metadata": {"order_no": "SHOP-42"}}))
    assert norm["kind"] == "checkout_completed"
    assert norm["event_id"] == "evt_1"
    assert norm["order_ref"] == "SHOP-42"
    assert norm["payment_ref"] == "pi_123"
    assert norm["amount_cents"] == 8600
    assert norm["currency"] == "USD"


def test_checkout_without_paid_payment_intent_is_ignored():
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "checkout.session.completed",
        {"mode": "payment", "id": "cs_test_2",
         "payment_status": "paid", "metadata": {"order_no": "SHOP-43"}}))
    assert norm["kind"] == ""


def test_async_checkout_success_maps_like_completed():
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "checkout.session.async_payment_succeeded",
        {"mode": "payment", "payment_intent": "pi_async",
         "payment_status": "paid", "amount_total": 1200, "currency": "eur",
         "metadata": {"order_no": "SHOP-44"}}))
    assert norm["kind"] == "checkout_completed"
    assert norm["payment_ref"] == "pi_async"
    assert norm["currency"] == "EUR"


def test_completed_unpaid_session_is_ignored_until_async_success():
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "checkout.session.completed",
        {"mode": "payment", "payment_intent": "pi_pending",
         "payment_status": "unpaid", "amount_total": 1200,
         "metadata": {"order_no": "SHOP-46"}}))
    assert norm["kind"] == ""


def test_subscription_mode_checkout_is_ignored():
    """商城与订阅账单共用 Stripe 账号：mode!=payment 在 normalizer 里
    消化成 kind=""，业务 handler 不需要知道 mode 这个概念。"""
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "checkout.session.completed",
        {"mode": "subscription", "id": "cs_sub",
         "payment_status": "paid", "payment_intent": "pi_sub",
         "metadata": {"order_no": "SHOP-45"}}))
    assert norm["kind"] == ""
    assert norm["event_id"] == "evt_1"     # 幂等键仍在，重复订阅事件可短路


def test_refund_carries_both_refunded_and_original_amount():
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "charge.refunded",
        {"payment_intent": "pi_9", "amount_refunded": 500, "amount": 2000}))
    assert norm["kind"] == "refund"
    assert norm["payment_ref"] == "pi_9"
    assert norm["amount_cents"] == 500     # 本次退了多少
    assert norm["total_cents"] == 2000     # 原始收款额（区分全额/部分）


def test_dispute_maps_reference_and_reason():
    norm = StripePaymentProvider().normalize_webhook_event(_stripe(
        "charge.dispute.created",
        {"payment_intent": "pi_9", "id": "dp_1", "reason": "fraudulent"}))
    assert norm["kind"] == "dispute"
    assert norm["dispute_ref"] == "dp_1"
    assert norm["reason"] == "fraudulent"


def test_unknown_event_type_is_safely_ignored_with_raw_preserved():
    event = _stripe("customer.created", {"id": "cus_1"})
    norm = StripePaymentProvider().normalize_webhook_event(event)
    assert norm["kind"] == ""
    assert norm["raw"] is event            # 渐进迁移期还能读原生形状


def test_base_provider_defaults_to_ignore_not_guess():
    """没写 normalizer 的 provider：事件一律 kind=""（被忽略），
    而不是被按 Stripe 的字段结构去猜。"""
    norm = PaymentProvider().normalize_webhook_event(
        {"anything": {"weird": True}})
    assert norm["kind"] == ""
    assert norm["raw"] == {"anything": {"weird": True}}


def test_only_terminal_refund_objects_reconcile_money():
    for event_type in ('refund.created', 'refund.updated'):
        for status in ('pending', 'failed', 'requires_action', 'succeeded'):
            norm = StripePaymentProvider().normalize_webhook_event(_stripe(event_type, {
                'id': 're_1', 'payment_intent': 'pi_1', 'status': status}))
            assert norm['kind'] == ('refund_object' if status == 'succeeded' else '')
