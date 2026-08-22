"""MAPstore domain model package.

The ORDER outbox model is registered eagerly so schema bootstrap and boundary
checks see the table even when a caller imports another MAPstore model module.
"""
from . import order_event_models  # noqa: F401

__all__ = ["order_event_models"]
