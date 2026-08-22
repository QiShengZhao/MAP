"""Order status vocabulary shared across the commerce services.

This module deliberately contains no SQLAlchemy models or service imports.  It is
safe to copy into an individual microservice image and is the only dependency
ERP/platform code should have for order status predicates.
"""

PENDING_PAYMENT = "pending_payment"
PAID = "paid"
PARTIALLY_SHIPPED = "partially_shipped"
SHIPPED = "shipped"
DELIVERED = "delivered"
CANCELLED = "cancelled"
PARTIALLY_REFUNDED = "partially_refunded"
REFUNDED = "refunded"

TERMINAL = frozenset({REFUNDED})

ALLOWED: dict[str, frozenset[str]] = {
    PENDING_PAYMENT: frozenset({PAID, CANCELLED}),
    PAID: frozenset({PARTIALLY_SHIPPED, SHIPPED, PARTIALLY_REFUNDED,
                     REFUNDED}),
    PARTIALLY_SHIPPED: frozenset({SHIPPED, PARTIALLY_REFUNDED, REFUNDED}),
    SHIPPED: frozenset({DELIVERED, PARTIALLY_REFUNDED, REFUNDED}),
    DELIVERED: frozenset({PARTIALLY_REFUNDED, REFUNDED}),
    CANCELLED: frozenset({PAID, REFUNDED}),
    PARTIALLY_REFUNDED: frozenset({PARTIALLY_SHIPPED, SHIPPED, DELIVERED,
                                   REFUNDED}),
    REFUNDED: frozenset(),
}

PAID_STATUSES = (PAID, PARTIALLY_SHIPPED, SHIPPED, DELIVERED,
                 PARTIALLY_REFUNDED)
REFUNDABLE_STATUSES = (PAID, PARTIALLY_SHIPPED, SHIPPED, DELIVERED,
                       PARTIALLY_REFUNDED)
SHIPPABLE_STATUSES = (PAID, PARTIALLY_SHIPPED, PARTIALLY_REFUNDED)

