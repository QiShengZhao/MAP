"""OAuth 社交登录/注册（GitHub/Google）端点测试。"""
import json
from urllib.parse import parse_qs, urlparse

import pytest

from thor_platform.config import settings
from thor.security.jwt_keys import verify


class _Resp:
    def __init__(self, payload):
        self._p = payload
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


class _FakeHttpxClient:
    """替身：token 交换 + provider profile 拉取。"""

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, **kw):
        assert "token" in url
        return _Resp({"access_token": "prov-token"})

    async def get(self, url, **kw):
        if url.endswith("/user/emails"):
            return _Resp([])
        if "api.github.com/user" in url:
            # email 非公开 → 回退 noreply 邮箱
            return _Resp({"id": 777, "email": None,
                          "login": "octocat", "name": "Octo Cat"})
        if "openidconnect.googleapis.com" in url:
            return _Resp({"sub": "google-1", "email": "X@Y.com", "name": "X Y"})
        raise AssertionError("unexpected url: " + url)


@pytest.fixture
def github_cfg(monkeypatch):
    monkeypatch.setattr(settings, "GITHUB_CLIENT_ID", "gh-cid")
    monkeypatch.setattr(settings, "GITHUB_CLIENT_SECRET", "gh-secret")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "gg-cid")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "gg-secret")


@pytest.fixture
def fake_httpx(monkeypatch):
    from thor.platform.api import routes_auth
    monkeypatch.setattr(routes_auth.httpx, "AsyncClient", _FakeHttpxClient)


def _fragment_qs(location: str) -> dict:
    frag = urlparse(location).fragment
    return {k: v[0] for k, v in parse_qs(frag).items()}


async def test_providers_empty_when_unconfigured(client):
    r = await client.get("/v1/auth/oauth/providers")
    assert r.status_code == 200
    assert r.json()["providers"] == []


async def test_start_unconfigured_404(client):
    r = await client.get("/v1/auth/oauth/github/start")
    assert r.status_code == 404


async def test_start_redirects_to_provider(client, github_cfg):
    r = await client.get("/v1/auth/oauth/github/start")
    assert r.status_code == 307
    loc = r.headers["location"]
    assert loc.startswith("https://github.com/login/oauth/authorize")
    qs = parse_qs(urlparse(loc).query)
    assert qs["client_id"] == ["gh-cid"]
    assert qs["redirect_uri"] == ["http://localhost:8000/v1/auth/oauth/github/callback"]
    assert qs["state"]


async def test_callback_rejects_bad_state(client, github_cfg):
    r = await client.get("/v1/auth/oauth/github/callback?code=x&state=bogus")
    assert r.status_code == 307
    assert "oauth_error=invalid_state" in r.headers["location"]


async def test_callback_new_user_full_flow(client, github_cfg, fake_httpx):
    # start 取合法 state
    r = await client.get("/v1/auth/oauth/github/start")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]

    r = await client.get(f"/v1/auth/oauth/github/callback?code=abc&state={state}")
    assert r.status_code == 307
    frag = _fragment_qs(r.headers["location"])
    assert frag["oauth_token"]
    claims = verify(frag["oauth_token"])
    assert claims["role"] == "owner"  # 社交注册自动建租户并成为 owner

    # 新用户无邮箱公开 → noreply 邮箱可登录
    tenants = json.loads(frag["oauth_tenants"])
    assert tenants and tenants[0]["role"] == "owner"

    # 二次登录：同 provider 身份直接复用（不新建用户/租户）
    r = await client.get("/v1/auth/oauth/github/start")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    r = await client.get(f"/v1/auth/oauth/github/callback?code=abc&state={state}")
    frag2 = _fragment_qs(r.headers["location"])
    assert verify(frag2["oauth_token"])["sub"] == claims["sub"]
    assert json.loads(frag2["oauth_tenants"]) == tenants


async def test_callback_links_existing_email(client, github_cfg, fake_httpx):
    # 先用密码注册同邮箱账号
    await client.post("/v1/auth/register", json={
        "email": "x@y.com", "password": "Abcdef123!x", "tenant_name": "acme"})

    r = await client.get("/v1/auth/oauth/google/start")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    r = await client.get(f"/v1/auth/oauth/google/callback?code=abc&state={state}")
    frag = _fragment_qs(r.headers["location"])
    claims = verify(frag["oauth_token"])

    # 绑定到原账号（密码登录仍可用，sub 一致）
    rl = await client.post("/v1/auth/login",
                           json={"email": "x@y.com", "password": "Abcdef123!x"})
    assert rl.status_code == 200
    assert verify(rl.json()["access_token"])["sub"] == claims["sub"]


async def test_callback_provider_denied(client, github_cfg):
    r = await client.get("/v1/auth/oauth/github/callback?error=access_denied")
    assert r.status_code == 307
    assert "oauth_error=provider_denied" in r.headers["location"]


async def test_password_login_rejects_oauth_only_user(client, github_cfg, fake_httpx):
    # 社交注册用户无密码：密码登录必须失败（而非报错）
    r = await client.get("/v1/auth/oauth/github/start")
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    await client.get(f"/v1/auth/oauth/github/callback?code=abc&state={state}")

    rl = await client.post("/v1/auth/login", json={
        "email": "octocat@users.noreply.github.com", "password": "Whatever123!"})
    assert rl.status_code == 401
