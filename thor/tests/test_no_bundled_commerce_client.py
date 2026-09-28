"""The platform transport must not bundle Commerce ORM/RPC implementations."""

from pathlib import Path


def test_platform_service_client_has_no_commerce_owner_implementation():
    source = (Path(__file__).resolve().parents[1]
              / "platform/infra/service_client.py").read_text()
    assert "class CatalogClient(" not in source
    assert "class OrderClient(" not in source
    assert "class SupportClient(" not in source
    assert "session_for(CATALOG)" not in source
