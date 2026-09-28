"""Version operations persist their event on the Thor-owned platform session."""
from datetime import datetime, timezone

from thor.domain.models import VersionOperationOutbox
from thor.intelligence.operations import (
    OperationRecord, _append_outbox, build_operation_event,
)


class RecordingSession:
    def __init__(self):
        self.rows = []

    def add(self, row):
        self.rows.append(row)


def test_version_operation_event_is_not_an_erp_outbox_row():
    record = OperationRecord(
        operation="promotion", operation_id="event-1", tenant_id="tenant-1",
        target="agent-x", env="sim", version="v2",
        at=datetime(2026, 9, 27, tzinfo=timezone.utc))
    session = RecordingSession()
    _append_outbox(session, build_operation_event(record))
    assert len(session.rows) == 1
    row = session.rows[0]
    assert isinstance(row, VersionOperationOutbox)
    assert row.tenant_id == "tenant-1"
    assert row.event_type == "version.promotion"
    assert row.payload["version"] == "v2"
