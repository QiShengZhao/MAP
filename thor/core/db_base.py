"""SQLAlchemy primitives shared by independently deployed services.

This module intentionally contains no ORM entity definitions.  Service-owned
model modules may share the registry without importing the platform model
catalog as a side effect.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import DeclarativeBase


def uid() -> str:
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.utcnow()


class Base(DeclarativeBase):
    pass
