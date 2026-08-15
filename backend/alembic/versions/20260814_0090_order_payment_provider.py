"""二期批次 B · B6-2：订单加通道无关的收单标识。

此前订单只有三个通道专有列（stripe_session_id / waffo_session_id /
waffo_order_id），退款侧只能靠 ``pi_`` 前缀猜「这单是哪个通道收的款」——
接第二家收单后靠猜必然猜错。加 ``payment_provider`` + ``payment_ref``，
退款按列路由，前缀推断只留给存量旧单兜底。

存量回填的口径（与退款侧的兜底推断保持一致，两边必须同一套判据）：

- ``payment_ref`` ← ``waffo_order_id``（该列一直是「通用支付单号」，
  Stripe 通道存的就是 pi_*，见 models.py 注释）
- ``waffo_order_id LIKE 'pi\\_%'`` 或有 ``stripe_session_id`` → ``stripe``
- 其余但凡有 waffo 会话/单号的 → ``waffo``
- 两者皆无（未支付/超时取消的单）→ 留空，本来也无款可退

Revision ID: 0090
Revises: 0089
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0090"
down_revision: Union[str, None] = "0089"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    if not _has_column("orders", "payment_provider"):
        op.add_column("orders", sa.Column(
            "payment_provider", sa.String(16), nullable=False,
            server_default=""))
    if not _has_column("orders", "payment_ref"):
        op.add_column("orders", sa.Column(
            "payment_ref", sa.String(128), nullable=False,
            server_default=""))
        op.create_index("ix_orders_payment_ref", "orders",
                        ["payment_ref"])

    # 回填。escape 下划线：LIKE 里 _ 是单字符通配，不转义会把
    # "pixxx" 这类也当成 pi_ 前缀。
    op.execute(
        "UPDATE orders SET payment_ref = waffo_order_id "
        "WHERE payment_ref = '' AND waffo_order_id != ''")
    op.execute(
        "UPDATE orders SET payment_provider = 'stripe' "
        "WHERE payment_provider = '' AND "
        "(waffo_order_id LIKE 'pi\\_%' ESCAPE '\\' "
        " OR stripe_session_id != '')")
    op.execute(
        "UPDATE orders SET payment_provider = 'waffo' "
        "WHERE payment_provider = '' AND "
        "(waffo_session_id != '' OR waffo_order_id != '')")


def downgrade() -> None:
    if _has_column("orders", "payment_ref"):
        op.drop_index("ix_orders_payment_ref", table_name="orders")
        op.drop_column("orders", "payment_ref")
    if _has_column("orders", "payment_provider"):
        op.drop_column("orders", "payment_provider")
