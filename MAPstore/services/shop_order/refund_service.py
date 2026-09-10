"""Order-owned payment refund workflow.

The platform used to host this helper.  Keeping it beside the Order service
ensures refund state, settlement reversal and restocking use the ORDER
session, while the platform remains a transport/authentication facade.
"""
import hashlib
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError


_KNOWN_REFUND_STATUSES = frozenset({
    "pending", "requires_action", "succeeded", "failed", "canceled",
})


class RefundNotSettledError(RuntimeError):
    """The provider created a refund object but has not proven money returned."""


class RefundEvidenceError(RuntimeError):
    """A terminal provider refund does not prove the expected money facts."""


class RefundReceiptCollisionError(RuntimeError):
    """A provider identity or idempotency key maps to incompatible evidence."""


def require_succeeded_refund(refund: object) -> dict:
    """Return a terminally successful refund or fail without changing local money state.

    Stripe can return a Refund object while its status is still ``pending`` or
    ``requires_action`` and can later move it to ``failed``/``canceled``.  The
    object id proves only that an operation exists; only ``succeeded`` proves
    that the money movement completed.  Callers deliberately use a stable
    idempotency key, so a retry addresses the same provider operation while the
    eventual ``charge.refunded`` webhook remains the reconciliation authority.
    """
    if not isinstance(refund, dict) or not refund.get("id"):
        raise RefundNotSettledError(
            "payment provider did not confirm refund")
    raw_status = str(refund.get("status") or "").strip().lower()
    if raw_status != "succeeded":
        # Never echo an arbitrary provider value into an operator/API error.
        status = raw_status if raw_status in _KNOWN_REFUND_STATUSES else "unknown"
        raise RefundNotSettledError(
            f"payment provider refund is not settled (status={status})")
    return refund


async def ensure_succeeded_refund(provider, refund: object) -> dict:
    """Re-read an in-flight refund once, then require terminal success.

    Stripe idempotency safely returns the same Refund id on an API retry.  Its
    original response may still say ``pending``, so use that id to fetch the
    current object instead of treating the cached creation response as proof.
    Successful ``charge.refunded`` webhooks remain an independent convergence
    path for orders while orphan-checkout recovery can converge by polling.
    """
    try:
        return require_succeeded_refund(refund)
    except RefundNotSettledError:
        if not isinstance(refund, dict):
            raise
        status = str(refund.get("status") or "").strip().lower()
        refund_id = str(refund.get("id") or "").strip()
        lookup = getattr(provider, "retrieve_refund", None)
        if status not in {"pending", "requires_action"} or not refund_id or lookup is None:
            raise
        latest = await lookup(refund_id)
        return require_succeeded_refund(latest)


def refund_idempotency_key(order, cumulative_refunded_cents: int) -> str:
    """Build the stable Stripe key for one cumulative refund position.

    The remote refund can succeed immediately before the Order transaction
    commits. A retry must therefore address the same Stripe operation rather
    than create a second refund. Binding the key to the Order identity and the
    post-operation cumulative amount gives retries the same key while making
    each later refund position a distinct Stripe idempotency scope.
    """
    identity = str(getattr(order, "id", "") or getattr(order, "order_no", ""))
    if not identity:
        raise ValueError("order identity required for refund idempotency")
    material = f"{identity}:{int(cumulative_refunded_cents)}".encode("utf-8")
    digest = hashlib.sha256(material).hexdigest()[:40]
    return f"map-refund-{digest}"


def webhook_refund_idempotency_key(provider: str, event_id: str) -> str:
    """Build a bounded, deterministic ledger key for a signed delivery."""
    provider_name = _required_provider_text(provider, limit=32).lower()
    verified_event_id = _required_provider_text(event_id, limit=128)
    digest = hashlib.sha256(
        f"{provider_name}:{verified_event_id}".encode("utf-8")
    ).hexdigest()[:40]
    return f"map-webhook-refund-{digest}"


def _required_provider_text(value: object, *, limit: int) -> str:
    """Normalize a bounded provider reference without retaining raw payloads."""
    if not isinstance(value, str):
        raise RefundEvidenceError("provider evidence is not a string")
    text = value.strip()
    if not text or len(text) > limit:
        raise RefundEvidenceError("provider evidence is missing or oversized")
    return text


def _required_provider_amount(value: object) -> int:
    # JSON number → Python int.  Do not silently coerce bools/strings: money
    # evidence with an ambiguous type must not advance an Order ledger.
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RefundEvidenceError("provider refund amount is invalid")
    return value


def _refund_payment_reference(refund: dict) -> str:
    """Read the normalized provider payment reference from a refund object.

    Stripe returns ``payment_intent``; additional providers can expose the
    provider-neutral ``payment_ref``/``payment_reference`` field.  A charge
    id is deliberately not accepted as a substitute for the Order payment
    reference, because it cannot prove that this refund belongs to the same
    payment intent.
    """
    for field in ("payment_ref", "payment_reference", "payment_intent"):
        value = refund.get(field)
        if value not in (None, ""):
            return _required_provider_text(value, limit=128)
    raise RefundEvidenceError("provider refund payment reference is missing")


def verified_refund_evidence(refund: dict, *, provider: str, order,
                             payment_ref: str, amount_cents: int,
                             idempotency_key: str,
                             cumulative_refunded_cents: int,
                             source: str = "order_execution",
                             verified_webhook_event_id: str = "",
                             webhook_verified_at: datetime | None = None) -> dict:
    """Return only the proven, non-PII facts eligible for durable receipt.

    The provider's terminal status is necessary but insufficient: amount,
    currency, and the payment reference must all match the Order-side intent
    before a local counter, settlement reversal, or state transition changes.
    """
    provider_name = _required_provider_text(provider, limit=32).lower()
    provider_refund_id = _required_provider_text(refund.get("id"), limit=128)
    actual_amount = _required_provider_amount(refund.get("amount"))
    expected_currency = _required_provider_text(
        getattr(order, "currency", ""), limit=8).upper()
    actual_currency = _required_provider_text(
        refund.get("currency"), limit=8).upper()
    actual_payment_ref = _refund_payment_reference(refund)
    expected_payment_ref = _required_provider_text(payment_ref, limit=128)
    if (actual_amount != int(amount_cents)
            or actual_currency != expected_currency
            or actual_payment_ref != expected_payment_ref):
        raise RefundEvidenceError("provider refund facts do not match order")
    if source not in {"order_execution", "provider_webhook"}:
        raise RefundEvidenceError("refund receipt source is invalid")
    webhook_event_id = ""
    if verified_webhook_event_id:
        webhook_event_id = _required_provider_text(verified_webhook_event_id,
                                                   limit=128)
        if not isinstance(webhook_verified_at, datetime):
            raise RefundEvidenceError("verified webhook timestamp is missing")
    return {
        "tenant_id": _required_provider_text(
            getattr(order, "tenant_id", ""), limit=36),
        "provider": provider_name,
        "provider_refund_id": provider_refund_id,
        "order_id": _required_provider_text(getattr(order, "id", ""),
                                              limit=36),
        "order_no": _required_provider_text(
            getattr(order, "order_no", ""), limit=64),
        "payment_ref": expected_payment_ref,
        "amount_cents": actual_amount,
        "cumulative_refunded_cents": int(cumulative_refunded_cents),
        "currency": expected_currency,
        "idempotency_key": _required_provider_text(idempotency_key,
                                                     limit=128),
        "status": "succeeded",
        "source": source,
        "verified_webhook_event_id": webhook_event_id,
        "webhook_verified_at": webhook_verified_at,
    }


def _receipt_matches(receipt, evidence: dict) -> bool:
    """Compare all immutable receipt facts; never accept a partial match."""
    fields = (
        "tenant_id", "provider", "provider_refund_id", "order_id",
        "order_no", "payment_ref", "amount_cents",
        "cumulative_refunded_cents", "currency", "idempotency_key",
        "status", "source", "verified_webhook_event_id",
    )
    return all(getattr(receipt, field, None) == evidence[field]
               for field in fields)


def _receipt_money_matches(receipt, evidence: dict) -> bool:
    """Compare evidence facts that must agree across execution and webhook."""
    fields = (
        "tenant_id", "provider", "provider_refund_id", "order_id",
        "order_no", "payment_ref", "amount_cents",
        "cumulative_refunded_cents", "currency", "status",
    )
    return all(getattr(receipt, field, None) == evidence[field]
               for field in fields)


async def _find_receipt_collision(db, evidence: dict):
    """Find an existing receipt through every immutable uniqueness identity."""
    from MAPstore.backend.domain.commerce_order_models import PaymentRefundReceipt

    by_refund = await db.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.provider == evidence["provider"],
        PaymentRefundReceipt.provider_refund_id == evidence["provider_refund_id"],
    ))
    by_key = await db.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.provider == evidence["provider"],
        PaymentRefundReceipt.idempotency_key == evidence["idempotency_key"],
    ))
    by_position = await db.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == evidence["order_id"],
        PaymentRefundReceipt.cumulative_refunded_cents
        == evidence["cumulative_refunded_cents"],
    ))
    rows = [row for row in (by_refund, by_key, by_position) if row is not None]
    if not rows:
        return None
    # One provider refund, one provider idempotency key, and one Order counter
    # position must all identify the *same* immutable evidence row.
    first = rows[0]
    if any(row.id != first.id for row in rows[1:]) or not _receipt_matches(
            first, evidence):
        raise RefundReceiptCollisionError("incompatible receipt identity")
    return first


async def persist_verified_refund_receipt(db, evidence: dict):
    """Insert one immutable receipt or return the exact same prior receipt.

    The nested transaction lets a uniqueness race roll back only the attempted
    receipt insert.  The caller can then fail closed on incompatible facts
    without leaving its outer ORDER transaction unusable.
    """
    from MAPstore.backend.domain.commerce_order_models import PaymentRefundReceipt

    existing = await _find_receipt_collision(db, evidence)
    if existing is not None:
        return existing, True
    receipt = PaymentRefundReceipt(**evidence)
    try:
        async with db.begin_nested():
            db.add(receipt)
            await db.flush()
    except IntegrityError:
        existing = await _find_receipt_collision(db, evidence)
        if existing is None:
            raise
        return existing, True
    return receipt, False


async def _link_verified_webhook(receipt, evidence: dict) -> None:
    """Attach the first signed-delivery proof without replacing receipt facts."""
    event_id = evidence["verified_webhook_event_id"]
    if not event_id:
        return
    existing = str(getattr(receipt, "verified_webhook_event_id", "") or "")
    if not existing:
        receipt.verified_webhook_event_id = event_id
        receipt.webhook_verified_at = evidence["webhook_verified_at"]
    # A later delivery is still preserved by ProcessedWebhookEvent.  Keep this
    # ledger's first link immutable rather than turning a retry into an update
    # channel for provider-derived data.


async def persist_verified_webhook_refund_receipt(db, evidence: dict):
    """Create or link transaction evidence from a signed provider webhook.

    A refund created locally has a provider idempotency key, while the later
    signed delivery has its own event id.  They are the same money movement,
    not a collision: the provider refund id and every verified money fact must
    match, then the webhook proof is linked to the already-immutable receipt.
    """
    from MAPstore.backend.domain.commerce_order_models import PaymentRefundReceipt

    by_refund = await db.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.provider == evidence["provider"],
        PaymentRefundReceipt.provider_refund_id == evidence["provider_refund_id"],
    ))
    if by_refund is not None:
        if not _receipt_money_matches(by_refund, evidence):
            raise RefundReceiptCollisionError("provider refund conflicts with receipt")
        await _link_verified_webhook(by_refund, evidence)
        return by_refund, True

    # A different refund cannot claim an existing request key or an already
    # recorded post-refund Order position.
    by_key = await db.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.provider == evidence["provider"],
        PaymentRefundReceipt.idempotency_key == evidence["idempotency_key"],
    ))
    by_position = await db.scalar(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == evidence["order_id"],
        PaymentRefundReceipt.cumulative_refunded_cents
        == evidence["cumulative_refunded_cents"],
    ))
    if by_key is not None or by_position is not None:
        raise RefundReceiptCollisionError("webhook refund conflicts with receipt")

    receipt = PaymentRefundReceipt(**evidence)
    try:
        async with db.begin_nested():
            db.add(receipt)
            await db.flush()
    except IntegrityError:
        by_refund = await db.scalar(select(PaymentRefundReceipt).where(
            PaymentRefundReceipt.provider == evidence["provider"],
            PaymentRefundReceipt.provider_refund_id
            == evidence["provider_refund_id"],
        ))
        if by_refund is None or not _receipt_money_matches(by_refund, evidence):
            raise RefundReceiptCollisionError(
                "webhook refund raced with incompatible receipt")
        await _link_verified_webhook(by_refund, evidence)
        return by_refund, True
    return receipt, False


async def _lock_order_for_refund(db, order):
    """Serialize all Order refund entry points before computing remaining money."""
    from MAPstore.backend.domain.commerce_order_models import Order

    order_id = getattr(order, "id", "")
    if not isinstance(order_id, str) or not order_id:
        raise HTTPException(409, "order identity required for refund")
    locked = await db.scalar(select(Order).where(Order.id == order_id)
                             .with_for_update())
    if locked is None:
        raise HTTPException(404, "order not found")
    # SQLite ignores ``FOR UPDATE`` and can release a lone SAVEPOINT as the
    # effective root transaction when the preceding read has not begun a
    # physical write transaction.  That would strand a receipt if settlement
    # later fails and the caller rolls back.  Begin the same ORDER transaction
    # with a no-op write in the test/local dialect; PostgreSQL keeps its real
    # row lock above and never takes this branch.
    bind = db.get_bind(mapper=Order)
    if bind.dialect.name == "sqlite":
        await db.execute(update(Order).where(Order.id == order_id).values(
            refunded_cents=Order.refunded_cents))
    return locked


async def execute_order_refund(db, order, amount_cents: int = 0,
                               restock: bool = True, *,
                               goods_cents: int | None = None) -> tuple[dict, bool]:
    from MAPstore.backend.platform_services.payment import get_payment_provider
    from MAPstore.services.shop_order.api import (
        _restock_order, _unshipped_units, refund_settlement,
    )
    from MAPstore.services.shop_order import order_statemachine as osm

    # The RMA route reaches this helper without a row lock while the two ERP
    # routes already lock.  Always lock here, before deriving both refundable
    # balance and the provider idempotency position, so every entry point has
    # the same money-safety boundary.
    order = await _lock_order_for_refund(db, order)
    pay_id = order.payment_ref or order.waffo_order_id or ""
    provider_name = order.payment_provider or (
        "stripe" if pay_id.startswith("pi_") else "")
    provider = await get_payment_provider(db, provider_name)
    if not pay_id or getattr(provider, "provider", "") == "stub":
        raise HTTPException(400, "payment channel does not support online refund")
    already = int(getattr(order, "refunded_cents", 0) or 0)
    remaining = int(order.total_cents or 0) - already
    if remaining <= 0:
        raise HTTPException(409, "order already fully refunded")
    partial = bool(amount_cents and amount_cents < remaining)
    if amount_cents and amount_cents > remaining:
        raise HTTPException(400, "refund amount exceeds refundable balance")
    this_refund = amount_cents if partial else remaining
    refund_key = refund_idempotency_key(order, already + this_refund)
    refund = await provider.refund(
        pay_id, amount_cents=amount_cents if partial else 0,
        idempotency_key=refund_key)
    try:
        refund = await ensure_succeeded_refund(provider, refund)
    except RefundNotSettledError as exc:
        raise HTTPException(502, str(exc)) from exc
    cumulative_refunded_cents = already + this_refund
    try:
        evidence = verified_refund_evidence(
            refund,
            provider=(getattr(provider, "provider", "") or provider_name),
            order=order,
            payment_ref=pay_id,
            amount_cents=this_refund,
            idempotency_key=refund_key,
            cumulative_refunded_cents=cumulative_refunded_cents,
        )
    except RefundEvidenceError as exc:
        # A success status alone cannot prove this is the refund we requested.
        # Keep the message stable and secret-free; raw provider data belongs in
        # neither logs nor a buyer/operator-facing response.
        raise HTTPException(
            502, "payment provider refund evidence does not match order") from exc
    try:
        receipt, already_recorded = await persist_verified_refund_receipt(
            db, evidence)
    except RefundReceiptCollisionError as exc:
        raise HTTPException(409, "payment refund receipt collision") from exc
    if already_recorded:
        # A receipt and its Order counter are one transaction.  If an exact
        # receipt already exists, never apply settlement/tax/state a second
        # time; a missing matching counter is corruption that must be repaired
        # explicitly rather than hidden by a second local refund.
        if int(order.refunded_cents or 0) >= cumulative_refunded_cents:
            return {
                "id": receipt.provider_refund_id,
                "status": receipt.status,
                "amount": receipt.amount_cents,
                "currency": receipt.currency,
                "payment_ref": receipt.payment_ref,
            }, False
        raise HTTPException(409, "payment refund receipt conflicts with order state")
    was_unshipped = await _unshipped_units(db, order) > 0
    order.refunded_cents = cumulative_refunded_cents
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents
    tax_room = max(0, int(order.tax_cents or 0)
                   - int(order.refunded_tax_cents or 0))
    order.refunded_tax_cents = int(order.refunded_tax_cents or 0) + min(
        tax_room, creditable_tax_cents(order, this_refund,
                                       goods_cents=goods_cents))
    await refund_settlement(db, order, this_refund,
                            event_key=str(order.refunded_cents),
                            goods_cents=goods_cents)
    if partial:
        if order.status != osm.PARTIALLY_REFUNDED:
            try:
                await osm.transition(db, order, osm.PARTIALLY_REFUNDED,
                                     reason="partial refund")
            except (osm.InvalidOrderTransition, osm.StaleOrderTransition) as exc:
                raise HTTPException(409, f"order changed concurrently: {exc}") from exc
        return refund, False
    try:
        await osm.transition(db, order, osm.REFUNDED, reason="admin refund")
    except (osm.InvalidOrderTransition, osm.StaleOrderTransition) as exc:
        raise HTTPException(409, f"order changed concurrently: {exc}") from exc
    if was_unshipped and restock:
        await _restock_order(db, order)
        return refund, True
    return refund, False
