"""3J7 connector-pack contract, loader and boundary tests."""
from pathlib import Path

import pytest

from thor.control_plane.contracts import ConnectorContract
from thor.control_plane.packs import PackLoadError, available_pack_ids, load_pack


def test_mapstore_pack_covers_commerce_domains_and_explicit_write_controls():
    pack = load_pack("mapstore", version="1.0.0", tenant_id="tenant-1", env="sim")
    assert {source.source_id for source in pack.data_sources} == {
        "mapstore-products-read", "mapstore-products-write",
        "mapstore-orders-read", "mapstore-orders-write",
        "mapstore-inventory-read", "mapstore-inventory-write",
    }
    assert {connector.protocol for connector in pack.manifest.connector_packs} == {
        "data_api", "http_api",
    }
    capabilities = {capability.name: capability for capability in pack.manifest.capabilities}
    assert {name for name in capabilities if name.endswith(".read")} == {
        "products.read", "orders.read", "inventory.read",
    }
    for name in ("products.write", "orders.write", "inventory.write"):
        capability = capabilities[name]
        assert capability.access == "write"
        assert capability.risk_level in {"high", "critical"}
        assert capability.approval_required is True
        assert capability.approval_role
        assert capability.idempotency_key
    assert all(connector.secret_ref and connector.secret_ref.startswith("vault://")
               for connector in pack.manifest.connector_packs)


@pytest.mark.parametrize("application_id", ["mapquant", "mapindustrial"])
def test_industry_samples_are_contract_only_and_tenant_scoped(application_id):
    pack = load_pack(application_id, version="1.0.0", tenant_id="tenant-9", env="prod")
    assert pack.application_id == application_id
    assert len(pack.manifest.capabilities) == 2
    assert len(pack.manifest.connector_packs) == 2
    assert len(pack.data_sources) == 2
    assert all(item.tenant_id == "tenant-9" and item.env == "prod"
               for item in (*pack.manifest.capabilities,
                             *pack.manifest.connector_packs,
                             *pack.data_sources))
    assert len(pack.routes) == len(pack.manifest.capabilities)


def test_loader_rejects_unknown_identity_and_does_not_cross_sim_prod():
    assert available_pack_ids() == ("mapindustrial", "mapquant", "mapstore")
    with pytest.raises(PackLoadError, match="unknown application"):
        load_pack("unknown", version="1.0.0", tenant_id="tenant-1", env="sim")
    with pytest.raises(PackLoadError, match="version"):
        load_pack("mapstore", version="2.0.0", tenant_id="tenant-1", env="sim")
    with pytest.raises(PackLoadError, match="environment"):
        load_pack("mapstore", version="1.0.0", tenant_id="tenant-1", env="qa")
    with pytest.raises(PackLoadError, match="safe slug"):
        load_pack("mapstore", version="1.0.0", tenant_id="tenant/escape", env="sim")
    sim = load_pack("mapstore", version="1.0.0", tenant_id="tenant-1", env="sim")
    prod = load_pack("mapstore", version="1.0.0", tenant_id="tenant-1", env="prod")
    assert sim.manifest.env == "sim" and prod.manifest.env == "prod"
    assert sim.manifest.connector_packs[0].endpoint != prod.manifest.connector_packs[0].endpoint
    assert sim.manifest.connector_packs[0].secret_ref != prod.manifest.connector_packs[0].secret_ref


def test_endpoints_are_public_allowlisted_and_no_inline_credentials_or_sql():
    pack = load_pack("mapstore", version="1.0.0", tenant_id="tenant-1", env="sim")
    for item in (*pack.manifest.connector_packs, *pack.data_sources):
        assert item.endpoint.startswith("https://api.example.com/")
        assert "@" not in item.endpoint
        assert all(fragment not in item.endpoint.lower()
                   for fragment in ("localhost", "127.0.0.1", "select ", ";", "--"))
        assert item.secret_ref and "://" in item.secret_ref
        assert "secret" not in repr(item).lower() or "secret_ref" in repr(item)


def test_write_capabilities_cannot_route_to_read_only_sources():
    pack = load_pack("mapstore", version="1.0.0", tenant_id="tenant-1", env="sim")
    sources = {source.source_id: source for source in pack.data_sources}
    connectors = {connector.connector_id: connector
                  for connector in pack.manifest.connector_packs}
    for route in pack.routes:
        source = sources[route.source_id]
        connector = connectors[route.connector_id]
        if route.access == "write":
            assert source.access_mode == "read_write"
            assert source.protocol == connector.protocol == "http_api"
        else:
            assert source.access_mode == "read_only"
            assert source.protocol == connector.protocol == "data_api"
    assert len({route.capability_name for route in pack.routes}) == len(pack.routes)


def test_pack_modules_do_not_import_execution_or_engine_boundaries():
    root = Path(__file__).resolve().parents[3] / "thor" / "control_plane" / "packs"
    assert root.is_dir() and tuple(root.glob("*.py")), "pack boundary scan must not be empty"
    forbidden = ("thor.engine", "thor.execution", "thor.runtime", "sqlalchemy", "httpx")
    for path in root.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert not any(token in source for token in forbidden), path
        assert "password" not in source.lower()
        assert "api_key" not in source.lower()


def test_pack_contracts_are_reconstructable_without_secret_resolution():
    pack = load_pack("mapquant", version="1.0.0", tenant_id="tenant-1", env="sim")
    assert all(isinstance(connector, ConnectorContract)
               for connector in pack.manifest.connector_packs)
    assert all(connector.secret_ref.startswith("vault://")
               for connector in pack.manifest.connector_packs)
