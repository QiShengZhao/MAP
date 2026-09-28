"""Thor must never open a Commerce owner database from its own runtime."""

import pytest

from thor.core import db
from thor.core.db_bindings import LOGICAL_DBS, TABLE_DB, PLATFORM, AGENT_CONTROL


def test_thor_registry_contains_only_thor_database_owners():
    assert set(LOGICAL_DBS) == {PLATFORM, AGENT_CONTROL}
    assert set(TABLE_DB.values()) <= {PLATFORM, AGENT_CONTROL}
    assert "erp_t15_signal_outbox" not in TABLE_DB


@pytest.mark.parametrize("name", ["catalog", "order", "support", "erp"])
def test_thor_rejects_commerce_database_sessions(name):
    with pytest.raises(ValueError, match="unknown logical db"):
        db.url_of(name)
    with pytest.raises(ValueError, match="unknown logical db"):
        db.session_maker(name)
