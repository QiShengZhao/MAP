"""Nacos 客户端 / 注册中心 / 配置中心集成测试。

不依赖真实 Nacos 服务：mock HTTP 端点验证：
- 配置拉取（get_config_json）与发布（publish_config）
- 服务注册 / 注销调用
- config.load_nacos_overrides 覆盖逻辑（NACOS_ENABLED=true 时）
"""
import json

import pytest


@pytest.fixture
def fake_nacos(monkeypatch):
    """把 NacosClient 的 HTTP 调用替换为本地内存实现。"""
    stored: dict = {}
    registered: list = []
    deregistered: list = []

    from thor_platform import nacos_client as nc_mod

    class _Fake:
        def __init__(self, *a, **kw):
            self._token = "t"
        def _login(self, u, p):
            return "t"
        def get_config(self, data_id, group="DEFAULT_GROUP"):
            return stored.get((data_id, group))
        def get_config_json(self, data_id, group="DEFAULT_GROUP"):
            raw = stored.get((data_id, group))
            return json.loads(raw) if raw else None
        def publish_config(self, data_id, content, group="DEFAULT_GROUP"):
            stored[(data_id, group)] = content
            return True
        def register_service(self, name, ip, port, metadata=None,
                             group="DEFAULT_GROUP"):
            registered.append((name, ip, port))
            return True
        def deregister_service(self, name, ip, port, group="DEFAULT_GROUP"):
            deregistered.append((name, ip, port))
        def close(self):
            pass

    monkeypatch.setattr(nc_mod, "NacosClient", _Fake)
    return {"stored": stored, "registered": registered,
            "deregistered": deregistered}


def test_get_and_publish_config(fake_nacos):
    from thor_platform.nacos_client import NacosClient
    nc = NacosClient(server="http://fake:8848")
    assert nc.publish_config("thor-config", '{"ENV":"prod"}') is True
    assert nc.get_config_json("thor-config") == {"ENV": "prod"}
    assert nc.get_config("missing") is None


def test_register_and_deregister(fake_nacos):
    from thor_platform.nacos_client import NacosClient
    nc = NacosClient(server="http://fake:8848")
    assert nc.register_service("shop-catalog", "10.0.0.5", 8010) is True
    assert fake_nacos["registered"] == [("shop-catalog", "10.0.0.5", 8010)]
    nc.deregister_service("shop-catalog", "10.0.0.5", 8010)
    assert ("shop-catalog", "10.0.0.5", 8010) in fake_nacos["deregistered"]
    nc.close()


def test_register_app_disabled_returns_none(fake_nacos, monkeypatch):
    """NACOS_ENABLED=false 时 register_app 返回 None，不注册。"""
    from thor_platform import nacos_registry
    monkeypatch.setattr(nacos_registry.settings, "NACOS_ENABLED", False)
    handle = nacos_registry.register_app(object(), "api", 8000)
    assert handle is None
    assert fake_nacos["registered"] == []


def test_register_app_enabled(monkeypatch):
    """NACOS_ENABLED=true 时 register_app 注册并返回句柄。"""
    import importlib
    from thor_platform import nacos_registry

    monkeypatch.setattr(nacos_registry.settings, "NACOS_ENABLED", True)
    monkeypatch.setattr(nacos_registry.settings, "NACOS_SERVER", "http://fake:8848")
    monkeypatch.setattr(nacos_registry.settings, "NACOS_SERVICE_NAME", "")
    monkeypatch.setattr(nacos_registry.settings, "NACOS_IP", "10.1.2.3")

    from thor_platform import nacos_client as nc_mod
    captured = []
    class _Fake:
        def __init__(self, *a, **kw):
            self._token = ""
        def register_service(self, name, ip, port, metadata=None, group="G"):
            captured.append((name, ip, port))
            return True
        def deregister_service(self, name, ip, port, group="G"):
            pass
        def close(self):
            pass
    monkeypatch.setattr(nc_mod, "NacosClient", _Fake)

    handle = nacos_registry.register_app(object(), "shop-order", 8011)
    assert handle is not None
    assert captured == [("shop-order", "10.1.2.3", 8011)]
    nacos_registry.deregister_app(handle)


def test_nacos_overrides_applied_only_known_keys(monkeypatch):
    """配置中心覆盖：只采纳 settings 已知字段，忽略未知键。"""
    from thor_platform import nacos_client as nc_mod

    stored = {
        ("thor-config", "DEFAULT_GROUP"): json.dumps({
            "DATABASE_URL": "postgresql+asyncpg://override:xx@db:5432/x",
            "REDIS_URL": "redis://override:6379/0",
            "UNKNOWN_KEY": "should-be-ignored",
        }),
    }

    class _Fake:
        def __init__(self, *a, **kw):
            pass
        def get_config_json(self, data_id, group="DEFAULT_GROUP"):
            raw = stored.get((data_id, group))
            return json.loads(raw) if raw else None
        def close(self):
            pass

    monkeypatch.setattr(nc_mod, "NacosClient", _Fake)
    import thor_platform.config as cfg_mod
    monkeypatch.setattr(cfg_mod.settings, "NACOS_ENABLED", True)

    overrides = cfg_mod.load_nacos_overrides()
    assert overrides["DATABASE_URL"].startswith("postgresql+asyncpg://override")
    assert "UNKNOWN_KEY" not in overrides
    assert "REDIS_URL" in overrides
