from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pathlib import Path

from MAPstore.core.http_contract import install_http_contract, structured_error
from MAPstore.core.trace import get_trace_id


def test_http_contract_propagates_request_id_through_context_and_response():
    app = FastAPI()
    install_http_contract(app)

    @app.get("/trace")
    async def trace():
        return {"request_id": get_trace_id()}

    response = TestClient(app).get("/trace", headers={"X-Correlation-Id": "corr-42"})

    assert response.status_code == 200
    assert response.json() == {"request_id": "corr-42"}
    assert response.headers["x-request-id"] == "corr-42"


def test_http_contract_generates_request_id_and_sanitizes_errors():
    app = FastAPI()
    install_http_contract(app)

    @app.get("/failure")
    async def failure():
        raise HTTPException(400, "password=super-secret")

    response = TestClient(app).get("/failure")

    assert response.status_code == 400
    assert response.json()["detail"] == "bad request"
    assert response.json()["request_id"] == response.headers["x-request-id"]
    assert response.json()["request_id"]
    assert "super-secret" not in response.text
    assert structured_error(500, "token=abc", "rid-1")["detail"] == "request failed"


def test_all_commerce_services_use_commerce_owned_http_contract():
    root = Path(__file__).resolve().parents[1]
    for service in ("shop_catalog", "shop_order", "shop_support", "shop_erp"):
        source = (root / "services" / service / "main.py").read_text()
        assert "from MAPstore.core.http_contract import install_http_contract" in source
        assert "install_http_contract(app)" in source
        assert "thor.core.observability.http_contract" not in source
    dockerfile = (root / "services" / "Dockerfile.microservice").read_text()
    assert "MAPstore/core/http_contract.py" in dockerfile
    assert "thor.core/observability/http_contract.py" not in dockerfile
