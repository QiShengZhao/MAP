"""Dedicated Commerce after-sales credentials reach only ERP and Order."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
KEY = "COMMERCE_AFTER_SALES_HMAC_KEY"
REPLAY = "COMMERCE_AFTER_SALES_REPLAY_REDIS_URL"


def test_compose_scopes_dedicated_after_sales_credentials():
    for name in ("docker-compose.yml", "docker-compose.shop.yml"):
        services = yaml.safe_load((ROOT / name).read_text())["services"]
        order = services["shop-order"]["environment"]
        erp = services["shop-erp"]["environment"]
        assert order[KEY].startswith("${" + KEY + ":?")
        assert erp[KEY] == order[KEY]
        assert order[REPLAY].startswith("${" + REPLAY + ":?")
        assert REPLAY not in erp
        for other in ("shop-catalog", "shop-support"):
            assert KEY not in services[other]["environment"]
            assert REPLAY not in services[other]["environment"]


def test_k8s_fetches_dedicated_secrets_from_each_service_scope():
    docs = [item for item in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text()) if item]
    deployments = {item["metadata"]["name"]: item for item in docs
                   if item.get("kind") == "Deployment"}
    for service in ("shop-order", "shop-erp"):
        container = deployments[service]["spec"]["template"]["spec"]["containers"][0]
        env = {item["name"]: item for item in container["env"]}
        assert env[KEY]["valueFrom"]["secretKeyRef"] == {
            "name": f"{service}-env", "key": KEY}
        if service == "shop-order":
            assert env[REPLAY]["valueFrom"]["secretKeyRef"] == {
                "name": "shop-order-env", "key": REPLAY}
        else:
            assert REPLAY not in env
