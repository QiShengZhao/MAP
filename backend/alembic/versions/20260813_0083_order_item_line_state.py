"""二期批次 B · B1-3：OrderItem 行级履约/退款计数与金额分摊列。

订单状态将由行级状态**派生**（B1-4：全发=shipped，部分发=partially_shipped），
前提是行上有可数的量。此前 ``order_items`` 零状态列，全库 grep
``shipped_qty|fulfilled_qty|line_status`` 零命中。

**存量回填的口径（batchB-plan §3.3 要求二选一并写死在这里，不留给运行时猜）**

选择：**回填**。理由是它可证明、不是猜测——B2 之前部分发货在结构上不可能：
``Shipment.order_id`` 是 unique（一单一发货记录），``ship_batch`` 加载订单全部
OrderItem 并扣每行**全部** qty，没有子集选择参数。所以任何发过货的订单，必然
是整单全发。

逐列口径：

- ``shipped_qty``：按 **shipments 表存在性** 判定，而不是只看 ``status IN
  ('shipped','delivered')``。发货后又退款的订单当前状态是 refunded，只按状态
  判会把它的 shipped_qty 漏成 0，B1-4 派生时就会把一笔已发货订单当成未发货。
- ``cancelled_qty`` / ``refunded_qty``：整单取消 / 整单退款的订单按 qty 回填。
- ``returned_qty``：**不回填**。退货明细存在 ``return_requests.items`` 的 JSON
  里，形状随版本变过，逐行还原不可靠；宁可留 0 并在此说明，也不写入一批
  似是而非的数字。
- ``discount_cents`` / ``tax_cents``：**不回填**。历史上只有订单级金额落库，
  行级分摊是下单时的内存临时计算（``_stripe_items_with_discount``，余数全甩
  最后一行），事后无法精确还原——重放那套算法得到的仍是近似值。B3-1 起由下单
  流程正向写入，存量保持 0 表示「未分摊」。

Revision ID: 0083
Revises: 0082
Create Date: 2026-08-13
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

revision: str = "0083"
down_revision: Union[str, None] = "0082"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = ("shipped_qty", "refunded_qty", "returned_qty", "cancelled_qty",
            "discount_cents", "tax_cents")


# 回填语句提成模块级常量，好让测试执行**这一份**而不是它的副本。
# 迁移在测试里不会被跑（conftest 用 create_all 建表），而回填恰恰是本迁移
# 唯一有判断的部分——不测就等于没测。
BACKFILL_SQL: tuple[str, ...] = (
    # 发过货 = 有 shipment 记录，或状态已到 shipped/delivered。取并集，两边
    # 互为兜底：极少数历史订单可能状态到了但 shipment 行缺失。
    """
    UPDATE order_items SET shipped_qty = qty
    WHERE order_id IN (
        SELECT id FROM orders WHERE status IN ('shipped', 'delivered')
        UNION
        SELECT order_id FROM shipments
    )
    """,
    """
    UPDATE order_items SET cancelled_qty = qty
    WHERE order_id IN (SELECT id FROM orders WHERE status = 'cancelled')
    """,
    """
    UPDATE order_items SET refunded_qty = qty
    WHERE order_id IN (SELECT id FROM orders WHERE status = 'refunded')
    """,
)


def _has_column(bind, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("order_items"):
        return                      # 0001 用 create_all 的环境，表由模型直接建

    for col in _COLUMNS:
        if not _has_column(bind, "order_items", col):
            op.add_column("order_items", sa.Column(
                col, sa.Integer(), nullable=False, server_default="0"))

    # ---- 存量回填（口径见模块 docstring）----
    for stmt in BACKFILL_SQL:
        bind.execute(text(stmt))


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("order_items"):
        return
    for col in reversed(_COLUMNS):
        if _has_column(bind, "order_items", col):
            op.drop_column("order_items", col)
