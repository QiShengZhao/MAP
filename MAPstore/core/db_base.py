"""Commerce-owned SQLAlchemy primitives and declarative registry."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import DeclarativeBase


def uid() -> str:
    return str(uuid.uuid4())


def now() -> datetime:
    return datetime.utcnow()


class Base(DeclarativeBase):
    """Metadata registry for Commerce-owned business tables only."""
