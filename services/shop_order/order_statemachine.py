"""订单状态机：``Order.status`` 的唯一合法变更入口（CAS 乐观锁）。

二期批次 B · B1-1（docs/phase2/batchB-plan.md §3）。

订单是**唯一没有状态机的主聚合**：Run 有 ``app/execution/run_statemachine.py``、
退货有 ``shop_rma.py``、工单有 ``support_flow.py``，而订单的状态散在 11 处
``order.status = "..."`` 直赋里，每处各配一个临时 ``if status != X: raise 409``。
散落的后果不是「不好看」，是**会漏**——``shop_erp/api.py`` 的 ``ship_batch``
就完全没有状态守卫：批次创建时校验过 ``paid``，但创建到发货之间订单可被取消
或退款，发货照样把状态覆写成 ``shipped``。

照 ``run_statemachine.py`` 的模式（ALLOWED 表 + CAS + StaleTransition），
**不照 ``shop_rma.py``**——那个只有迁移表、没有 CAS，挡不住并发。

与 Run 版有两处**有意偏离**：

1. ``commit`` 默认 **False**。Run 的状态变更基本是独立一步，订单不是——它总
   和退款、分账冲回、库存回补绑在同一个事务里。函数内部自作主张 commit 会把
   这些切成两半，出现「状态改了钱没退」这类半成品。
2. 不写 ``status_reason``：``Order`` 没有这一列（Run 有）。理由只进日志。
"""
import logging

from sqlalchemy import update

from app.domain.models import Order

log = logging.getLogger("api.shop.order_sm")

PENDING_PAYMENT = "pending_payment"
PAID = "paid"
SHIPPED = "shipped"
DELIVERED = "delivered"
CANCELLED = "cancelled"
REFUNDED = "refunded"

# 只有退款是终态。**cancelled 不是终态**——买家在超时取消后仍可能完成支付，
# webhook 到达时要能把订单复活成 paid（复活不了则退款）。把 cancelled 当终态
# 的系统，这笔迟到的钱就既不履约也不退还。
TERMINAL = frozenset({REFUNDED})

ALLOWED: dict[str, frozenset] = {
    PENDING_PAYMENT: frozenset({PAID, CANCELLED}),
    # paid 不能直接回到 cancelled：钱已收，必须走退款留下资金痕迹
    PAID: frozenset({SHIPPED, REFUNDED}),
    SHIPPED: frozenset({DELIVERED, REFUNDED}),
    DELIVERED: frozenset({REFUNDED}),          # 妥投后仍可走 RMA 退款
    CANCELLED: frozenset({PAID, REFUNDED}),    # 迟到支付：复活，或退款
    REFUNDED: frozenset(),
}

# B1-4 会引入 partially_shipped / partially_refunded（由行级状态派生）。
# 此刻不预先写进表：现在没有任何代码产出这两个状态，写进去就是描述一个不存在
# 的事实，读表的人会以为系统已经支持部分发货。


class InvalidOrderTransition(Exception):
    """非法状态迁移；调用方转成 409。"""

    def __init__(self, order_no: str, from_s: str, to_s: str):
        self.order_no, self.from_s, self.to_s = order_no, from_s, to_s
        super().__init__(f"order {order_no}: {from_s} -> {to_s} not allowed")


class StaleOrderTransition(Exception):
    """乐观锁失败：状态已被并发方改走；调用方转 409 并让对方重读。"""

    def __init__(self, order_no: str, expected: str):
        self.order_no, self.expected = order_no, expected
        super().__init__(f"order {order_no}: expected status '{expected}', "
                         f"concurrently changed")


def can_transition(from_status: str, to_status: str) -> bool:
    return to_status in ALLOWED.get(from_status, frozenset())


def is_terminal(status: str) -> bool:
    return status in TERMINAL


async def transition(db, order: Order, to_status: str, *, reason: str = "",
                     extra: dict | None = None, commit: bool = False) -> None:
    """把订单推进到 ``to_status``；非法或并发冲突时抛异常。

    用 ``UPDATE ... WHERE id = ? AND status = ?`` 做 CAS：受影响行数为 0 说明
    状态已被并发方改走（例如买家点取消的同时 webhook 正在确认支付），此时抛
    ``StaleOrderTransition`` 而不是覆盖对方的结果。``Order`` 没有版本列，也
    **不要**为此加一列——那会影响所有既有写路径（batchB-plan §3.3）。

    ``extra`` 里的字段与状态在同一条 UPDATE 里落盘（如 ``paid_at``、
    ``refunded_cents``），使「状态变了但配套字段没变」不可能发生。

    成功后同步内存里的 ORM 实例：Core 层的 update 不会更新已加载的对象，
    调用方紧接着读 ``order.status`` 会拿到旧值。
    """
    from_status = order.status
    if not can_transition(from_status, to_status):
        raise InvalidOrderTransition(order.order_no, from_status, to_status)

    values: dict = {"status": to_status}
    if extra:
        values.update(extra)

    # synchronize_session=False 不是优化，是**正确性要求**。默认的 'auto' 会
    # 按 WHERE 条件比对身份映射里的对象、先行把内存实例改掉；CAS 判负时我们
    # 抛异常，但那个实例已经变脏，之后任意一次 autoflush 都会把它刷进库——
    # 于是「检测到并发冲突」和「照样覆盖了对方的结果」同时发生，状态机形同虚设。
    # 关掉同步后失败路径不留任何痕迹，成功路径由下面的显式 setattr 负责。
    result = await db.execute(
        update(Order)
        .where(Order.id == order.id, Order.status == from_status)
        .values(**values)
        .execution_options(synchronize_session=False))
    if result.rowcount == 0:
        raise StaleOrderTransition(order.order_no, from_status)

    for key, val in values.items():
        setattr(order, key, val)

    if commit:
        await db.commit()
    log.info("order %s: %s -> %s (%s)", order.order_no, from_status,
             to_status, reason or "-")
