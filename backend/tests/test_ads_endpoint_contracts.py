"""3I3 ADS contracts for the six migrated response documents."""
from pathlib import Path

from thor.data.analytics.data_api import shape_endpoint_response
from thor.data.analytics.metrics.registry import CORE_METRICS


ROOT = Path(__file__).parents[2]
DDL = (ROOT / "backend" / "analytics" / "ddl" / "011_ads_3i_views.sql").read_text()
REGISTRY = {metric.name: metric for metric in CORE_METRICS}


VIEW_COLUMNS = {
    "ads_commerce_overview": ("channel", "active_products", "order_status",
                               "order_count", "last_order_at"),
    "ads_crm_overview": ("total_contacts", "at_risk", "open_tasks",
                          "contact_status", "contact_status_count"),
    "ads_settlement_report": ("currency", "period", "sales_cents",
                               "net_cents", "commission_rate"),
    "ads_agent_metrics": ("agent_type", "status", "runs",
                           "avg_duration_ms", "fallback_runs"),
    "ads_platform_overview": ("tenants", "users", "active_runs",
                               "total_tokens", "shop_json"),
    "ads_usage_summary": ("kind", "quantity"),
}


def test_six_ads_views_have_explicit_contract_columns_and_no_ods_bypass():
    for view, columns in VIEW_COLUMNS.items():
        start = DDL.index(f"CREATE VIEW IF NOT EXISTS {view}")
        tail = DDL[start:]
        section = tail[:tail.find("CREATE VIEW", 1)] if "CREATE VIEW" in tail[1:] else tail
        assert "ods_" not in section.lower()
        for column in columns:
            assert column in section, (view, column)
        assert "tenant_id" in section and "env" in section and "dt" in section


def test_core_metrics_point_at_dedicated_ads_contract_views():
    expected = {
        "commerce_overview": "ads_commerce_overview",
        "crm_overview": "ads_crm_overview",
        "settlement_report": "ads_settlement_report",
        "agent_metrics": "ads_agent_metrics",
        "platform_overview": "ads_platform_overview",
        "usage_summary": "ads_usage_summary",
    }
    for metric, view in expected.items():
        spec = REGISTRY[metric]
        assert f"FROM {view} " in spec.calc_sql
        assert "tenant_id = :tenant_id" in spec.calc_sql
        assert "env = :env" in spec.calc_sql
        assert "dt BETWEEN :start_dt AND :end_dt" in spec.calc_sql
        assert view in spec.depends_on_tables


def test_contract_rows_fold_back_to_complete_legacy_documents():
    commerce = shape_endpoint_response("commerce_overview", [{
        "channel": "own_store", "channel_state": "connected",
        "active_products": 3, "inventory_available": 8,
        "inventory_reserved": 1, "inventory_low_stock": 0,
        "order_status": "paid", "order_count": 2,
        "failed_listing": 1, "failed_collection": 0,
        "last_order_at": "2026-08-18T10:00:00",
    }])
    assert commerce["products"] == {"active": 3}
    assert commerce["inventory"]["available"] == 8
    assert commerce["orders"]["by_status"] == {"paid": 2}
    assert commerce["exceptions"]["failed_listing"] == 1

    usage = shape_endpoint_response("usage_summary", [
        {"kind": "tokens", "quantity": 7},
        {"kind": "tool_calls", "quantity": 2},
    ])
    assert usage == {"tokens": 7, "tool_calls": 2}
