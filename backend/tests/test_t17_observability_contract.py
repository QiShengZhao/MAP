from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from thor.platform.infra.trace import reset_trace_id, set_trace_id
from thor_platform.observability.http_contract import install_http_contract
from MAPstore.services.shop_erp.audit import record_audit


@pytest.mark.asyncio
async def test_http_errors_are_structured_and_correlated():
    app = FastAPI()
    install_http_contract(app)

    @app.post("/write")
    async def write():
        raise HTTPException(409, "state transition is not legal")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        response = await client.post(
            "/write", headers={"X-Request-Id": "t17-write-1"})

    assert response.status_code == 409
    body = response.json()
    assert body["request_id"] == "t17-write-1"
    assert body["error"] == {
        "code": "conflict", "message": "state transition is not legal",
        "request_id": "t17-write-1",
    }
    assert response.headers["X-Request-Id"] == "t17-write-1"


def test_existing_erp_audit_receives_request_id_without_new_storage():
    class Capture:
        def __init__(self):
            self.rows = []

        def add(self, row):
            self.rows.append(row)

    capture = Capture()
    token = set_trace_id("t17-audit-1")
    try:
        record_audit(capture, SimpleNamespace(tenant_id="tenant-a", user_id="user-a"),
                     action="t17.test", entity_type="test", entity_id="row-a")
    finally:
        reset_trace_id(token)
    assert capture.rows[0].metadata_json["request_id"] == "t17-audit-1"
