"""Wire instants stay timezone-aware without rewriting the frozen DB schema."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import DateTime
from sqlalchemy.dialects import postgresql

from thor.domain.agent_control_models import AgentBinding


def _expiry_type():
    return AgentBinding.__table__.c.expires_at.type.dialect_impl(postgresql.dialect())


def test_binding_expiry_binds_utc_naive_for_existing_postgres_column():
    instant = datetime(2026, 9, 28, 18, 30, tzinfo=timezone(timedelta(hours=8)))
    processor = _expiry_type().bind_processor(postgresql.dialect())
    assert processor is not None
    assert processor(instant) == datetime(2026, 9, 28, 10, 30)
    assert str(AgentBinding.__table__.c.expires_at.type.compile(dialect=postgresql.dialect())) == (
        str(DateTime().compile(dialect=postgresql.dialect())))


def test_binding_expiry_reads_utc_aware_for_validation_and_updates():
    processor = _expiry_type().result_processor(postgresql.dialect(), None)
    assert processor is not None
    assert processor(datetime(2026, 9, 28, 10, 30)) == datetime(2026, 9, 28, 10, 30, tzinfo=timezone.utc)


def test_binding_expiry_still_rejects_timezone_ambiguous_writes():
    processor = _expiry_type().bind_processor(postgresql.dialect())
    assert processor is not None
    with pytest.raises(ValueError, match="explicit timezone"):
        processor(datetime(2026, 9, 28, 10, 30))
    with pytest.raises(ValueError, match="explicit timezone"):
        AgentBinding(expires_at=datetime(2026, 9, 28, 10, 30))
