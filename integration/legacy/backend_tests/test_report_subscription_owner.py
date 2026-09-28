"""Thor report subscriptions use only the Thor-owned platform database."""

import ast
import inspect
from pathlib import Path

from fastapi.params import Depends


ROOT = Path(__file__).resolve().parents[3]


def test_report_subscription_api_reads_and_writes_thor_platform_database():
    from thor.platform.api import routes_data_platform as routes

    for endpoint_name in ("create_report_subscription", "get_report_subscriptions"):
        endpoint = getattr(routes, endpoint_name)
        database = inspect.signature(endpoint).parameters["db"].default
        assert isinstance(database, Depends)
        assert database.dependency is routes.get_db_quality


def test_report_subscription_scheduler_opens_platform_owned_session():
    source = ROOT / "thor/data/analytics/report_subscription_job.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    session_call = next(node for node in calls
                        if isinstance(node.func, ast.Attribute)
                        and node.func.attr == "session_for")
    assert len(session_call.args) == 1
    assert isinstance(session_call.args[0], ast.Name)
    assert session_call.args[0].id == "PLATFORM"
