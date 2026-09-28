"""商城邮件通知：买家侧（下单/支付/发货）+ 平台管理员侧（低库存/争议告警）。

复用 SMTP mailer；未配置或发送失败仅记日志，不阻塞支付/发货主流程。
"""
import logging

from MAPstore.core.config import settings
from MAPstore.core.mailer import send_email

log = logging.getLogger(__name__)


def _money(cents: int, currency: str) -> str:
    return f"{currency} {cents / 100:.2f}"


async def _buyer_email(db, order) -> str:
    # Guest checkout already snapshots the address on the Order row.  Reading
    # it first is both cheaper and essential in the split deployment: ORDER
    # does not own the platform users table.
    guest_email = (getattr(order, "guest_email", "") or "").strip()
    if guest_email:
        return guest_email
    user_id = (getattr(order, "user_id", "") or "").strip()
    if not user_id:
        return ""
    try:
        # Login users belong to Platform; never query User through an ORDER
        # session. user_brief uses the Platform RPC when services are split and
        # only falls back to a local lookup in explicitly supported monoliths.
        from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
        brief = await platform_client.user_brief(user_id, db=db)
        return (brief.get("email", "") or "").strip()
    except Exception:  # noqa: BLE001 - email is non-critical to payment
        log.warning("buyer email lookup failed user=%s order=%s",
                    user_id, getattr(order, "order_no", ""), exc_info=True)
        return ""


async def notify_paid(db, order, items: list) -> None:
    """支付成功通知：订单号、金额、商品清单、收货地址摘要。"""
    to = await _buyer_email(db, order)
    if not to:
        return
    addr = order.address or {}
    lines = [f"{i.product_name} ×{i.qty} — "
             f"{_money(i.unit_price_cents * i.qty, order.currency)}"
             for i in items]
    body = (
        f"您好，您的订单已支付成功。\n\n"
        f"订单号：{order.order_no}\n"
        f"支付金额：{_money(order.total_cents, order.currency)}"
        f"（含运费 {_money(order.shipping_fee_cents, order.currency)}）\n\n"
        f"商品清单：\n" + "\n".join(lines) + "\n\n"
        f"收货地址：{addr.get('name', '')} "
        f"{addr.get('line1', '')} {addr.get('line2', '')}, "
        f"{addr.get('city', '')} {addr.get('state', '')} "
        f"{addr.get('zip', '')}, {addr.get('country', '')}\n\n"
        f"商家发货后您可在客户端「我的订单」中查看物流轨迹。\n"
        f"— MAP 商城"
    )
    try:
        await send_email(to, f"【MAP 商城】订单 {order.order_no} 支付成功", body)
    except Exception:
        log.warning("notify_paid mail failed order=%s", order.order_no,
                    exc_info=True)


def _admin_emails() -> list[str]:
    return [e.strip() for e in
            (settings.COMMERCE_PLATFORM_ADMIN_EMAILS or "").split(",")
            if e.strip()]


async def _send_admin(subject: str, body: str) -> None:
    for to in _admin_emails():
        try:
            await send_email(to, subject, body)
        except Exception:
            log.warning("admin notify mail failed to=%s", to, exc_info=True)


async def notify_placed(db, order, items: list) -> None:
    """下单确认通知：订单号、商品清单、应付金额与支付指引。"""
    to = await _buyer_email(db, order)
    if not to:
        return
    lines = [f"{i.product_name} ×{i.qty} — "
             f"{_money(i.unit_price_cents * i.qty, order.currency)}"
             for i in items]
    body = (
        f"您好，您的订单已创建成功，请尽快完成支付。\n\n"
        f"订单号：{order.order_no}\n"
        f"应付金额：{_money(order.total_cents, order.currency)}"
        f"（含运费 {_money(order.shipping_fee_cents, order.currency)}）\n\n"
        f"商品清单：\n" + "\n".join(lines) + "\n\n"
        f"若支付页面已关闭，可在客户端「我的订单」中点击「继续支付」。\n"
        f"超时未支付的订单将自动取消并回补库存。\n"
        f"— MAP 商城"
    )
    try:
        await send_email(to, f"【MAP 商城】订单 {order.order_no} 已创建，等待支付", body)
    except Exception:
        log.warning("notify_placed mail failed order=%s", order.order_no,
                    exc_info=True)


async def notify_low_stock(product_name: str, stock: int, threshold: int) -> None:
    """低库存预警：库存穿越阈值时通知平台管理员补货。"""
    if not _admin_emails():
        return
    body = (f"商品「{product_name}」当前库存 {stock}，"
            f"已低于预警阈值 {threshold}，请及时补货。\n— MAP 商城系统")
    await _send_admin(f"【MAP 商城】低库存预警：{product_name}（剩 {stock}）", body)


async def notify_dispute(order, dispute_id: str, reason: str) -> None:
    """Stripe 争议告警：通知平台管理员人工介入（不改订单状态）。"""
    if not _admin_emails():
        return
    body = (f"订单 {order.order_no} 收到买家支付争议（dispute）。\n\n"
            f"争议 ID：{dispute_id}\n"
            f"争议原因：{reason or '未知'}\n"
            f"订单金额：{_money(order.total_cents, order.currency)}\n\n"
            f"请登录 Stripe Dashboard 查看并提交申辩材料，"
            f"争议期间建议暂停该订单发货。\n— MAP 商城系统")
    await _send_admin(f"【MAP 商城】支付争议告警：订单 {order.order_no}", body)


async def notify_refund_stuck(order, error: str) -> None:
    """自动退款失败告警：买家的钱还在平台，必须人工退。

    这条比一般告警更紧急——订单已确认无法履约（库存不足），钱却没退回去。
    不告警就只能等买家投诉，而那时已经是资损 + 口碑双输。
    """
    if not _admin_emails():
        return
    body = (f"订单 {order.order_no} 自动退款失败，买家已付款但未退回。\n\n"
            f"订单金额：{_money(order.total_cents, order.currency)}\n"
            f"支付引用：{order.waffo_order_id or '（无）'}\n"
            f"失败原因：{error or '未知'}\n\n"
            f"该订单因库存不足无法履约，请立即在 Stripe Dashboard 或管理后台"
            f"手工退款；退款完成后 webhook 会自动对账。\n— MAP 商城系统")
    await _send_admin(f"【MAP 商城】自动退款失败待人工处理：{order.order_no}",
                      body)


async def notify_refund_request(db, order, reason: str) -> None:
    """买家退款申请：通知平台管理员到后台审批。"""
    if not _admin_emails():
        return
    email = await _buyer_email(db, order)
    body = (f"订单 {order.order_no} 收到买家退款申请，请前往管理后台审批。\n\n"
            f"买家：{email or '未知'}\n"
            f"订单金额：{_money(order.total_cents, order.currency)}\n"
            f"申请理由：{reason or '未填写'}\n— MAP 商城系统")
    await _send_admin(f"【MAP 商城】退款申请待审批：订单 {order.order_no}", body)


async def notify_refund_result(db, order, approved: bool) -> None:
    """售后审批结果通知买家。"""
    to = await _buyer_email(db, order)
    if not to:
        return
    if approved:
        subject = f"【MAP 商城】订单 {order.order_no} 退款成功"
        body = (f"您好，您的退款申请已通过，"
                f"{_money(order.total_cents, order.currency)} 将原路退回，"
                f"到账时间以支付渠道为准（通常 3-7 个工作日）。\n\n"
                f"订单号：{order.order_no}\n— MAP 商城")
    else:
        subject = f"【MAP 商城】订单 {order.order_no} 退款申请未通过"
        body = (f"您好，很抱歉您的退款申请未通过。\n\n"
                f"订单号：{order.order_no}\n"
                f"如有疑问请联系客服。\n— MAP 商城")
    try:
        await send_email(to, subject, body)
    except Exception:
        log.warning("notify_refund_result mail failed order=%s",
                    order.order_no, exc_info=True)


async def notify_shipped(db, order, shipment) -> None:
    """发货通知：承运商 + 运单号。"""
    to = await _buyer_email(db, order)
    if not to:
        return
    body = (
        f"您好，您的订单已发货。\n\n"
        f"订单号：{order.order_no}\n"
        f"承运商：{shipment.carrier or '—'}\n"
        f"运单号：{shipment.tracking_no or '—'}\n\n"
        f"物流轨迹将持续更新，您可在客户端「我的订单」中查看。\n"
        f"— MAP 商城"
    )
    try:
        await send_email(to, f"【MAP 商城】订单 {order.order_no} 已发货", body)
    except Exception:
        log.warning("notify_shipped mail failed order=%s", order.order_no,
                    exc_info=True)
