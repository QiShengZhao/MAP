import json
from types import SimpleNamespace
from pathlib import Path

import httpx
import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_commerce_nacos_client_uses_v1_config_and_service_apis():
    from MAPstore.core.nacos_client import NacosClient

    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path.endswith("/cs/configs"):
            return httpx.Response(200, text='{"EVENT_BUS":"kafka"}')
        return httpx.Response(200, text="ok")

    client = NacosClient(
        server="http://nacos:8848/",
        namespace="shop-tenant",
        transport=httpx.MockTransport(respond),
    )
    try:
        assert client.get_config_json("commerce-config", "SHOP_GROUP") == {
            "EVENT_BUS": "kafka"}
        assert client.register_service(
            "shop-order", "10.0.0.8", 8011,
            metadata={"app": "shop-order"}, group="SHOP_GROUP")
        client._send_heartbeat(("shop-order", "10.0.0.8", 8011))
        client.deregister_service(
            "shop-order", "10.0.0.8", 8011, group="SHOP_GROUP")
    finally:
        client.close()

    config = requests[0]
    assert config.url.path == "/nacos/v1/cs/configs"
    assert config.url.params["dataId"] == "commerce-config"
    assert config.url.params["group"] == "SHOP_GROUP"
    assert config.url.params["tenant"] == "shop-tenant"

    registration = next(r for r in requests if r.method == "POST" and
                        r.url.path.endswith("/ns/instance"))
    assert registration.read().decode().find("serviceName=shop-order") >= 0
    assert registration.read().decode().find("groupName=SHOP_GROUP") >= 0
    assert registration.read().decode().find("namespaceId=shop-tenant") >= 0

    heartbeat = next(r for r in requests if r.url.path.endswith("/instance/beat"))
    assert heartbeat.url.params["serviceName"] == "shop-order"
    assert heartbeat.url.params["namespaceId"] == "shop-tenant"
    assert json.loads(heartbeat.url.params["beat"])["port"] == 8011

    deregistration = next(r for r in requests if r.method == "DELETE")
    assert deregistration.url.params["serviceName"] == "shop-order"
    assert deregistration.url.params["groupName"] == "SHOP_GROUP"
    assert deregistration.url.params["namespaceId"] == "shop-tenant"


def test_commerce_nacos_client_refreshes_token_before_reported_expiry():
    from MAPstore.core.nacos_client import NacosClient

    now = [100.0]
    logins = []
    calls = []

    def respond(request):
        if request.url.path.endswith("/auth/login"):
            logins.append(request)
            return httpx.Response(200, json={
                "accessToken": f"token-{len(logins)}", "tokenTtl": 10})
        calls.append(request)
        return httpx.Response(200, text='{"EVENT_BUS":"kafka"}')

    client = NacosClient(
        server="http://nacos:8848", username="user", password="pass",
        transport=httpx.MockTransport(respond), clock=lambda: now[0])
    try:
        client.get_config_json("commerce-config")
        assert calls[-1].url.params["accessToken"] == "token-1"
        now[0] = 109.5
        client.get_config_json("commerce-config")
        assert calls[-1].url.params["accessToken"] == "token-2"
    finally:
        client.close()

    assert len(logins) == 2


def test_commerce_nacos_client_reauthenticates_once_on_expired_token():
    from MAPstore.core.nacos_client import NacosClient

    logins = []
    seen_tokens = []

    def respond(request):
        if request.url.path.endswith("/auth/login"):
            logins.append(request)
            return httpx.Response(200, json={
                "accessToken": f"token-{len(logins)}", "tokenTtl": 100})
        token = request.url.params.get("accessToken")
        seen_tokens.append(token)
        if token == "token-1":
            return httpx.Response(403, text="expired")
        return httpx.Response(200, text='{"EVENT_BUS":"kafka"}')

    client = NacosClient(
        server="http://nacos:8848", username="user", password="pass",
        transport=httpx.MockTransport(respond))
    try:
        assert client.get_config_json("commerce-config") == {
            "EVENT_BUS": "kafka"}
    finally:
        client.close()

    assert seen_tokens == ["token-1", "token-2"]
    assert len(logins) == 2


def test_commerce_config_overlay_is_allowlisted_and_cannot_change_bootstrap(monkeypatch):
    from MAPstore.core import config

    class FakeNacosClient:
        def __init__(self, **kwargs):
            assert kwargs["server"] == "http://commerce-nacos:8848"

        def get_config_json(self, data_id, group):
            assert data_id == "commerce-config"
            assert group == "DEFAULT_GROUP"
            return {
                "EVENT_BUS": "kafka",
                "ENV": "production",
                "SERVICE_ROLE": "shop-order",
                "NACOS_SERVER": "http://attacker",
                "DATABASE_URL": "postgres://wrong",
                "NOT_A_SETTING": "ignored",
            }

        def close(self):
            pass

    monkeypatch.setattr(
        "MAPstore.core.nacos_client.NacosClient", FakeNacosClient,
        raising=False)
    base = config.CommerceSettings(
        _env_file=None, COMMERCE_NACOS_ENABLED=True,
        COMMERCE_NACOS_SERVER="http://commerce-nacos:8848")

    overrides = config.load_nacos_overrides(base)

    assert overrides == {"EVENT_BUS": "kafka"}
    final = config.CommerceSettings(**{**base.model_dump(), **overrides})
    assert final.EVENT_BUS == "kafka"
    assert final.ENV == base.ENV
    assert final.NACOS_SERVER == "http://commerce-nacos:8848"


def test_production_configuration_can_be_completed_by_its_nacos_document(
        monkeypatch):
    from MAPstore.core import config

    class FakeNacosClient:
        def __init__(self, **kwargs):
            pass

        def get_config_json(self, data_id, group):
            return {
                "JWT_SECRET": "commerce-test-jwt-secret-with-more-than-32-bytes",
                "INTERNAL_TOKEN": "commerce-test-internal-token-with-more-than-32-bytes",
                "CORS_ORIGINS": ["https://shop.example"],
                "TRUSTED_HOSTS": ["shop.example"],
                "SECURE_COOKIES": True,
                "SHOP_PUBLIC_URL": "https://shop.example",
                    "COMMERCE_SECRET_ENCRYPTION_KEYS": "payment-keyring-is-configured",
                    "COMMERCE_S3_ACCESS_KEY": "commerce-access",
                    "COMMERCE_S3_SECRET_KEY": "commerce-secret",
                    "COMMERCE_S3_BUCKET": "agent-artifacts",
                    "STRIPE_SHOP_WEBHOOK_SECRET": "whsec_test_secret_123456",
            }

        def close(self):
            pass

    monkeypatch.setattr(
        "MAPstore.core.nacos_client.NacosClient", FakeNacosClient)
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("SERVICE_ROLE", "shop-order")
    monkeypatch.setenv("COMMERCE_NACOS_ENABLED", "true")
    monkeypatch.setenv("COMMERCE_NACOS_SERVER", "http://commerce-nacos:8848")
    # Auth credentials are provisioned by the app environment, not Nacos or
    # Thor's legacy JWT_SECRET/INTERNAL_TOKEN fields in the document above.
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-test-internal-token-with-more-than-32-bytes")
    monkeypatch.setenv("COMMERCE_JWT_KEYS", '{"commerce-1":"commerce-test-jwt-secret-with-more-than-32-bytes"}')
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "commerce-1")

    settings = config.load_settings(_env_file=None)

    assert settings.ENV == "production"
    assert settings.SERVICE_ROLE == "shop-order"
    assert settings.SHOP_PUBLIC_URL == "https://shop.example"
    assert settings.COMMERCE_JWT_ACTIVE_KID == "commerce-1"


@pytest.mark.parametrize("response", [
    None, [], "not-json", httpx.ConnectError("nacos unreachable")])
def test_enabled_commerce_nacos_fails_closed_on_missing_or_invalid_config(
        monkeypatch, response):
    from MAPstore.core import config

    class FakeNacosClient:
        def __init__(self, **kwargs):
            pass

        def get_config_json(self, data_id, group):
            if isinstance(response, Exception):
                raise response
            return response

        def close(self):
            pass

    monkeypatch.setattr(
        "MAPstore.core.nacos_client.NacosClient", FakeNacosClient,
        raising=False)
    base = config.CommerceSettings(_env_file=None, COMMERCE_NACOS_ENABLED=True)

    with pytest.raises(config.CommerceConfigurationError,
                       match="missing or invalid|fetch failed"):
        config.load_nacos_overrides(base)


def test_commerce_nacos_registry_uses_commerce_settings_and_owned_client(
        monkeypatch):
    from MAPstore.core import nacos_registry

    calls = []

    class FakeNacosClient:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        @staticmethod
        def local_ip():
            return "10.0.0.9"

        def register_service(self, name, ip, port, metadata=None, group=None):
            calls.append(("register", name, ip, port, metadata, group))
            return True

        def deregister_service(self, name, ip, port, group=None):
            calls.append(("deregister", name, ip, port, group))

        def close(self):
            calls.append(("close",))

    settings = SimpleNamespace(
        NACOS_ENABLED=True,
        NACOS_SERVICE_NAME="",
        NACOS_IP="",
        NACOS_SERVER="http://commerce-nacos:8848",
        NACOS_NAMESPACE="shop",
        NACOS_USERNAME="user",
        NACOS_PASSWORD="pass",
        NACOS_GROUP="SHOP_GROUP",
    )
    monkeypatch.setattr(nacos_registry, "settings", settings)
    monkeypatch.setattr(nacos_registry, "NacosClient", FakeNacosClient)
    app = SimpleNamespace(version="2.3")

    handle = nacos_registry.register_app(app, "shop-order", 8011)
    nacos_registry.deregister_app(handle)

    assert handle["name"] == "shop-order"
    assert calls[0] == ("init", {
        "server": "http://commerce-nacos:8848",
        "namespace": "shop",
        "username": "user",
        "password": "pass",
    })
    assert calls[1] == (
        "register", "shop-order", "10.0.0.9", 8011,
        {"app": "shop-order", "version": "2.3"}, "SHOP_GROUP")
    assert ("deregister", "shop-order", "10.0.0.9", 8011,
            "SHOP_GROUP") in calls


def test_commerce_deployments_use_only_the_dedicated_nacos_namespace():
    service_names = ("shop-catalog", "shop-order", "shop-support", "shop-erp")
    for filename in ("docker-compose.yml", "docker-compose.shop.yml"):
        compose = yaml.safe_load((ROOT / filename).read_text())
        for service_name in service_names:
            environment = compose["services"][service_name]["environment"]
            assert environment["COMMERCE_NACOS_ENABLED"].endswith("false}")
            assert environment["COMMERCE_NACOS_DATA_ID"].endswith(
                "commerce-config}")
            service_key = service_name.removeprefix("shop-").upper()
            assert environment["COMMERCE_NACOS_SERVICE_NAME"] == (
                "${COMMERCE_NACOS_" + service_key + "_SERVICE_NAME:-}")
            assert "NACOS_ENABLED" not in environment

    deployments = [doc for doc in yaml.safe_load_all(
        (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text())
                   if doc and doc.get("kind") == "Deployment"]
    by_app = {doc["metadata"]["name"]: doc for doc in deployments}
    for service_name in service_names:
        env = by_app[service_name]["spec"]["template"]["spec"][
            "containers"][0]["env"]
        names = {item["name"] for item in env}
        assert "COMMERCE_NACOS_ENABLED" in names
        assert "COMMERCE_NACOS_DATA_ID" in names
        assert "NACOS_ENABLED" not in names
