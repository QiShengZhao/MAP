"""Commerce owns its HTTP client for Commerce ERP event RPCs."""
import ast
import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

from MAPstore.core import config
from MAPstore.runtime.erp_events_client import CommerceErpEventsClient


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_callers_do_not_import_thor_erp_events_client():
    for relative in (
        "MAPstore/backend/platform_services/shop_automation.py",
        "MAPstore/services/shop_catalog/content_governance_api.py",
    ):
        tree = ast.parse((ROOT / relative).read_text())
        imported = [node.module for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom)]
        assert "thor.platform.infra.erp_events_client" not in imported


def test_price_change_uses_commerce_url_and_internal_auth(monkeypatch):
    captured = {}

    class Response:
        status_code = 200
        content = b'{"enqueued": true}'
        text = ""

        def json(self):
            return {"enqueued": True}

    class Client:
        def __init__(self, **kwargs):
            captured["timeout"] = kwargs["timeout"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            captured.update(method=method, url=url, **kwargs)
            return Response()

    monkeypatch.setattr(config.settings, "COMMERCE_ERP_SERVICE_URL", "http://erp.local/")
    monkeypatch.setattr(config.settings, "COMMERCE_INTERNAL_TOKEN", "commerce-internal-key")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-internal-key")
    monkeypatch.setattr("MAPstore.runtime.erp_events_client.httpx.AsyncClient", Client)
    client = CommerceErpEventsClient()
    assert asyncio.run(client.enqueue_price_changed(
        tenant_id="tenant-1", product_id="prod-2", old_cents=120,
        new_cents=150, currency="USD", source="automation")) is True
    assert captured["url"] == "http://erp.local/internal/erp/events/price-changed"
    assert captured["headers"]["X-Internal-Token"] == "commerce-internal-key"
    assert captured["json"]["tenant_id"] == "tenant-1"
    assert captured["json"]["new_cents"] == 150


def test_commerce_event_rpc_fails_closed_without_erp_url(monkeypatch):
    monkeypatch.setattr(config.settings, "COMMERCE_ERP_SERVICE_URL", "")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(CommerceErpEventsClient().record_audit(
            tenant_id="t", actor_id="u", actor_kind="merchant",
            action="content.publish"))
    assert exc.value.status_code == 503
