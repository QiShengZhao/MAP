"""Waffo checkout credentials and client code belong to Commerce."""
from pathlib import Path

from MAPstore.backend.platform_services.waffo import PancakeClient
from MAPstore.core.config import settings


ROOT = Path(__file__).resolve().parents[2]


def test_waffo_uses_commerce_credentials(monkeypatch):
    monkeypatch.setattr(settings, "COMMERCE_WAFFO_MERCHANT_ID", "commerce-merchant")
    monkeypatch.setattr(settings, "COMMERCE_WAFFO_MERCHANT_PRIVATE_KEY", "test-key")
    monkeypatch.setattr(settings, "COMMERCE_WAFFO_API_BASE", "https://waffo.test")
    client = PancakeClient()
    assert client.merchant_id == "commerce-merchant"
    assert client.private_key_pem == "test-key"
    assert client.base_url == "https://waffo.test"


def test_waffo_runtime_has_no_thor_package_dependency():
    source = (ROOT / "MAPstore/backend/platform_services/waffo.py").read_text()
    assert "from thor." not in source
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "COPY thor/platform/infra/waffo.py" not in dockerfile
