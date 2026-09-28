"""Commerce-owned helpers for converting transport DTOs to attribute views."""
from types import SimpleNamespace


def ns(value: dict | SimpleNamespace | None) -> SimpleNamespace | None:
    """Convert a mapping DTO to an attribute-access snapshot."""
    if value is None or isinstance(value, SimpleNamespace):
        return value
    return SimpleNamespace(**value)
