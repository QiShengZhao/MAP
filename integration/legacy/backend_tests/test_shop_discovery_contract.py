"""Release-contract behavior over an isolated local HTTP fixture, no business writes."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import threading

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "MAPstore/scripts/verify_shop_discovery_contract.py"
spec = importlib.util.spec_from_file_location("shop_discovery_gate", SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def product():
    return {"id": "local-product", "price_cents": 1299, "currency": "USD",
            "seller": {"tenant_id": "merchant-a", "store_slug": "merchant-a"}}


@contextmanager
def local_api(overrides=None):
    requests = []
    routes = {
        "/v1/shop/storefront/theme": (200, {"theme": {"primary": "#2563eb"}, "site": None}),
        "/v1/shop/marketplace/products?page=1&page_size=12": (200, {"products": [product()], "fallback": False}),
        "/v1/shop/storefront/previews/release-gate-invalid-token/frame": (404, {"detail": "not found"}),
    }
    routes.update(overrides or {})

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.command, self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
            status, body = routes[self.path]
            encoded = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if status == 302:
                self.send_header("Location", "/must-not-follow")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_real_http_contract_is_read_only_and_redacts_bodies():
    with local_api() as (origin, requests):
        report = gate.run_checks(origin)
    assert report["ok"]
    assert len(requests) == 3
    assert all(method == "GET" and auth is None and cookie is None for method, _, auth, cookie in requests)
    assert "local-product" not in json.dumps(report)
    assert all("response_sha256" in check for check in report["checks"])


@pytest.mark.parametrize("payload,error", [
    ({"products": []}, "marketplace_has_no_products"),
    ({"products": [product()], "fallback": True}, "mock_or_fallback_response"),
    ({"products": [product()], "mock": "false"}, "mock_or_fallback_response"),
    ({"products": [{**product(), "seller": {}}]}, "missing_seller_identity"),
    ({"products": [{**product(), "price_cents": True}]}, "invalid_minor_unit_price"),
    ({"products": [{**product(), "price_cents": -1}]}, "invalid_minor_unit_price"),
    ({"products": [{**product(), "currency": "usd"}]}, "invalid_currency"),
    ({"products": [product(), product()]}, "duplicate_seller_product"),
])
def test_marketplace_fails_closed(payload, error):
    with pytest.raises(gate.ContractError, match=error):
        gate.validate_marketplace(payload)


@pytest.mark.parametrize("payload", [{}, {"theme": []}, {"theme": {}, "fallback": True}])
def test_theme_fails_closed(payload):
    with pytest.raises(gate.ContractError):
        gate.validate_theme(payload)


def test_unconfigured_theme_is_legitimate():
    assert gate.validate_theme({"theme": None, "site": None}) == {"configured": False}


@pytest.mark.parametrize("status", [200, 302, 500])
def test_invalid_preview_and_redirects_never_pass(status):
    path = "/v1/shop/storefront/previews/release-gate-invalid-token/frame"
    with local_api({path: (status, {})}) as (origin, requests):
        report = gate.run_checks(origin)
    assert not report["ok"]
    assert report["checks"][-1]["error"] == "invalid_preview_token_not_denied"
    assert len(requests) == 3


@pytest.mark.parametrize("origin", ["https://user:secret@example.com", "file:///tmp/data", "https://example.com/store", "https://example.com?token=secret"])
def test_origin_rejects_credentials_and_ambiguous_targets(origin):
    with pytest.raises(gate.ContractError):
        gate.normalize_base(origin)


def test_cli_writes_evidence_and_nonzero_on_real_http_failure(tmp_path):
    evidence = tmp_path / "gate.json"
    with local_api({"/v1/shop/storefront/theme": (503, {"internal": "must-not-leak"})}) as (origin, _):
        result = subprocess.run([sys.executable, str(SCRIPT), "--base-url", origin, "--output", str(evidence)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert json.loads(evidence.read_text())["checks"][0]["http_status"] == 503
    assert "must-not-leak" not in result.stdout


def test_release_gate_requires_discovery_contract():
    shell = (SCRIPT.parent / "shop_release_gate.sh").read_text()
    assert "MAPstore/scripts/verify_shop_discovery_contract.py" in shell
    assert "integration/legacy/backend_tests/test_shop_discovery_contract.py" in shell
