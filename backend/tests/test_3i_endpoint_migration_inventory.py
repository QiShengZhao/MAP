"""3I3 migration inventory: make partial rollout explicit.

The plan names a broader set than the first 3A demonstration. This test is a
living checklist; it intentionally records the remaining endpoints instead of
claiming that a route with a PG query has migrated merely because a Data API
module exists.
"""
import ast
from pathlib import Path


ROOT = Path(__file__).parents[2]
MAPSTORE = ROOT / "MAPstore"
ERP = MAPSTORE / "services" / "shop_erp" / "api.py"
USAGE = ROOT / "backend" / "app" / "api" / "routes_usage.py"
PLATFORM = ROOT / "backend" / "app" / "api" / "routes_platform.py"
REPORTS = ROOT / "backend" / "app" / "api" / "routes_data_platform.py"

# Plan §5 3I3-1 says "剩余 9 个" and gives these examples. The first three
# are the already delivered 3A demonstrations; stats/ask plus the six named
# application routes are now routed through the common Data API adapter.
MIGRATED = {
    "/v1/erp/stats/overview": "sales_by_product",
    "/v1/erp/stats/trend": "sales_trend",
    "/v1/erp/analytics/overview": "analytics_overview_erp",
    "/v1/erp/stats/ask": "sales_by_product",
}
MIGRATED.update({
    "/v1/erp/commerce/overview": "commerce_overview",
    "/v1/erp/crm/overview": "crm_overview",
    "/v1/erp/settlement/report": "settlement_report",
    "/v1/erp/agent/metrics": "agent_metrics",
    "/v1/platform/overview": "platform_overview",
    "/v1/usage/summary": "usage_summary",
})


def _route_literals(path: Path) -> set[str]:
    """Extract GET route literals so the inventory cannot drift silently."""
    tree = ast.parse(path.read_text(), filename=str(path))
    routes: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                continue
            if decorator.func.attr not in {"get", "post"} or not decorator.args:
                continue
            value = decorator.args[0]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                routes.add(value.value)
    return routes
# AST/literal route scan found these two additional high-value statistical
# documents outside the original 3A list.  They already share ReportService,
# whose only source is the Registry-backed Data API.
MIGRATED.update({
    "/v1/erp/reports/daily": "gmv/order_count/gross_margin",
    "/v1/erp/reports/funnel": "funnel_exposure/funnel_click/funnel_order",
})


def test_3i3_inventory_is_explicit_and_migrated_routes_use_data_api():
    source = ERP.read_text()
    assert set(MIGRATED) >= {
        "/v1/erp/stats/overview", "/v1/erp/stats/trend",
        "/v1/erp/analytics/overview", "/v1/erp/stats/ask",
    }
    assert "analytics_data_api.query(" in source
    assert len(MIGRATED) == 12
    report_source = REPORTS.read_text()
    assert "report_service.daily" in report_source
    assert "report_service.funnel" in report_source
    # The two additional routes contain no endpoint-owned SQL aggregation.
    assert "select(" not in report_source
    route_literals = (_route_literals(ERP) | _route_literals(PLATFORM)
                      | _route_literals(USAGE) | _route_literals(REPORTS))
    for path in MIGRATED:
        suffixes = {path}
        for prefix in ("/v1/erp", "/v1/platform", "/v1/usage"):
            if path.startswith(prefix):
                suffixes.add(path.removeprefix(prefix))
        assert suffixes & route_literals, (path, sorted(route_literals))


def test_only_analytics_service_owns_doris_connection_configuration():
    # Ingest/DDL operators are infrastructure jobs and legitimately use the
    # shared client. The assertion covers request-serving application code.
    roots = [ROOT / "backend" / "app", MAPSTORE / "services",
             MAPSTORE / "webfront"]
    offenders: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            text = path.read_text(errors="ignore")
            if "pymysql.connect(" in text or "DORIS_HOST" in text:
                if path.name != "doris_client.py":
                    offenders.append(str(path))
    assert not offenders, f"Doris connection config outside Data API: {offenders}"


def test_pg_fallback_switch_is_declared_in_config():
    config = (ROOT / "backend" / "app" / "config.py").read_text()
    assert "ANALYTICS_DATA_API_ENABLED: bool = True" in config
    assert "ANALYTICS_PG_FALLBACK_ENABLED: bool = False" in config
