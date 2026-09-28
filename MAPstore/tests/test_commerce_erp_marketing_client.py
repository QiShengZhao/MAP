"""Catalog owns its RPC client implementation for ERP marketing DTOs."""
import ast
import asyncio
from pathlib import Path

from MAPstore.core import config
from MAPstore.runtime import erp_marketing_client


ROOT = Path(__file__).resolve().parents[2]


def test_catalog_marketing_flows_do_not_import_thor_client():
    tree = ast.parse((ROOT / "MAPstore/services/shop_catalog/api.py").read_text())
    imports = [node.module for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom)]
    assert "thor.platform.infra.erp_marketing_client" not in imports
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "thor/platform/infra/erp_marketing_client.py" not in dockerfile


def test_commerce_marketing_client_preserves_rpc_methods(monkeypatch):
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-marketing-rpc-token")
    seen = []

    class Response:
        status_code = 200
        content = b'{"ok":true}'
        text = ""

        def json(self):
            return {"ok": True}

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def request(self, method, url, **kwargs):
            assert kwargs["headers"]["X-Internal-Token"] == "commerce-marketing-rpc-token"
            assert "X-Service-Identity" not in kwargs["headers"]
            seen.append((method, url, kwargs["json"]))
            return Response()

    monkeypatch.setattr(config.settings, "COMMERCE_ERP_SERVICE_URL",
                        "http://erp.local")
    monkeypatch.setattr("MAPstore.runtime.service_client.httpx.AsyncClient", Client)
    client = erp_marketing_client.commerce_erp_marketing_client
    assert asyncio.run(client.record_email_consent(
        tenant_id="t-1", email="a@example.test", status="unsubscribed",
        source="storefront")) == {"ok": True}
    assert asyncio.run(client.ingest_event({
        "tenant_id": "t-1", "event_type": "newsletter_unsubscribed"})) == {
            "ok": True}
    assert seen[0] == (
        "PUT", "http://erp.local/internal/erp/marketing/email-consent",
        {"tenant_id": "t-1", "email": "a@example.test",
         "status": "unsubscribed", "source": "storefront"})
    assert seen[1][0:2] == (
        "POST", "http://erp.local/internal/erp/marketing/events")
