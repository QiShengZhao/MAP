import ast
from pathlib import Path
import yaml

from MAPstore.core.tracing import setup_tracing


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_tracing_uses_namespaced_settings_and_otlp(monkeypatch):
    import MAPstore.core.tracing as tracing

    captured = {}

    class Provider:
        def __init__(self, *, resource):
            captured["resource"] = resource
            captured["processors"] = []

        def add_span_processor(self, processor):
            captured["processors"].append(processor)

    monkeypatch.setattr(tracing.settings, "OTEL_EXPORTER_OTLP_ENDPOINT",
                        "https://otel.example/v1/traces")
    monkeypatch.setattr(tracing.settings, "OTEL_EXPORTER_HEADERS",
                        "authorization=Bearer token,tenant=commerce")
    monkeypatch.setattr(tracing.trace, "set_tracer_provider",
                        lambda provider: captured.update(provider=provider))
    monkeypatch.setattr(tracing.trace, "get_tracer",
                        lambda name: f"tracer:{name}")
    monkeypatch.setattr(tracing, "TracerProvider", Provider)
    monkeypatch.setattr(tracing.Resource, "create", lambda attrs: attrs)
    monkeypatch.setattr(tracing, "OTLPSpanExporter",
                        lambda **kwargs: captured.update(exporter=kwargs) or kwargs)
    monkeypatch.setattr(tracing, "BatchSpanProcessor",
                        lambda exporter: ("batch", exporter))

    assert setup_tracing("shop-catalog") == "tracer:shop-catalog"
    assert captured["resource"] == {"service.name": "shop-catalog"}
    assert captured["exporter"] == {
        "endpoint": "https://otel.example/v1/traces",
        "headers": {"authorization": "Bearer token", "tenant": "commerce"},
        "insecure": False,
    }
    assert len(captured["processors"]) == 1


def test_commerce_tracing_module_and_service_entrypoints_do_not_import_thor():
    source = (ROOT / "MAPstore/core/tracing.py").read_text()
    tree = ast.parse(source)
    imports = [node.module or "" for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom)]
    imports += [alias.name for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names]
    assert not any(name == "thor" or name.startswith(("thor.", "thor.core"))
                   for name in imports)

    for service in ("shop_catalog", "shop_order", "shop_support", "shop_erp"):
        main = (ROOT / f"MAPstore/services/{service}/main.py").read_text()
        assert "from MAPstore.core.tracing import setup_tracing" in main
        assert "thor.core.observability.tracing" not in main


def test_commerce_tracing_is_packaged_and_configured_by_owner_deployments():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "MAPstore/core/tracing.py" in dockerfile
    assert "thor.core/observability/tracing.py" not in dockerfile

    for compose_path in (ROOT / "docker-compose.yml",
                         ROOT / "docker-compose.shop.yml"):
        compose = compose_path.read_text()
        assert compose.count("COMMERCE_OTEL_EXPORTER_OTLP_ENDPOINT") == 8
        assert compose.count("COMMERCE_OTEL_EXPORTER_HEADERS") == 8

    deployments = {doc["metadata"]["name"]: doc for doc in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text())
        if doc and doc.get("kind") == "Deployment"}
    for service in ("catalog", "order", "support", "erp"):
        entries = deployments[f"shop-{service}"]["spec"]["template"]["spec"]["containers"][0]["env"]
        env = {entry["name"]: entry for entry in entries}
        for field in ("COMMERCE_OTEL_EXPORTER_OTLP_ENDPOINT",
                      "COMMERCE_OTEL_EXPORTER_HEADERS"):
            assert env[field]["valueFrom"]["secretKeyRef"] == {
                "name": f"shop-{service}-env", "key": field, "optional": True}
