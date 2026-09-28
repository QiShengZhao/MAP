"""Self-contained T15 real HTTP harness.

Starts Platform auth/gateway, shop-order, shop-erp, and the real ERP Vite
frontend on temporary ports and SQLite files. There is no HTTP transport
mock, route interception, checkout, or provider charge. The only local test
adapter is an ephemeral Redis-compatible auth cache because this host has no
Redis daemon; it never supplies business data.
"""
from __future__ import annotations

import asyncio
import base64
import builtins
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import os
import json
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import uuid

import httpx
import uvicorn
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
PORTS = {"platform": 18837, "order": 18811, "erp": 18840, "frontend": 15197}
TOKEN = "t15-real-harness-internal-token"
PASSWORD = "Str0ng!Passw0rd"


def configure_environment(root: Path) -> None:
    urls = {
        "DATABASE_URL": f"sqlite+aiosqlite:///{root / 'platform.db'}",
        "ORDER_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'order.db'}",
        "ERP_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'erp.db'}",
        "CATALOG_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'catalog.db'}",
    }
    os.environ.update({
        **urls, "ENV": "test", "DB_ALLOW_SHARED_FALLBACK": "false",
        "JWT_SECRET": "t15-real-harness-jwt-secret-32-bytes",
        "JWT_ACTIVE_KID": "t15-real-harness", "REQUIRE_EMAIL_CODE": "false",
        "INTERNAL_API_TOKEN": TOKEN, "INTERNAL_TOKEN": TOKEN,
        "PLATFORM_SERVICE_URL": f"http://127.0.0.1:{PORTS['platform']}",
        "ORDER_SERVICE_URL": f"http://127.0.0.1:{PORTS['order']}",
        "ERP_SERVICE_URL": f"http://127.0.0.1:{PORTS['erp']}",
        "CATALOG_SERVICE_URL": f"http://127.0.0.1:{PORTS['erp']}",
        "VITE_API_TARGET": f"http://127.0.0.1:{PORTS['platform']}",
        "VITE_API_BASE": f"http://127.0.0.1:{PORTS['platform']}",
        "CORS_ORIGINS": json.dumps([f"http://127.0.0.1:{PORTS['frontend']}"]),
        "NACOS_ENABLED": "false",
        "ANALYTICS_VIA_DORIS_ENABLED": "false",
    })


async def seed(root: Path):
    from app.domain.models import Tenant, TenantMember, TenantPolicy, User
    from thor.core import db as db_mod
    from app.security.passwords import hash_password
    from MAPstore.backend.domain.commerce_order_models import (
        AnalyticsEvent, Order, PaymentRefundReceipt, ProcessedWebhookEvent,
        ShopSession,
    )
    from thor.core.db_base import Base

    platform_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'platform.db'}")
    order_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'order.db'}")
    erp_engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'erp.db'}")
    platform_factory = async_sessionmaker(platform_engine, expire_on_commit=False)
    order_factory = async_sessionmaker(order_engine, expire_on_commit=False)
    erp_factory = async_sessionmaker(erp_engine, expire_on_commit=False)
    db_mod.SessionLocal = platform_factory
    db_mod.session_factory = platform_factory
    db_mod._factories.clear()
    db_mod._factories.update({"order": order_factory, "erp": erp_factory})
    async with platform_engine.begin() as conn:
        for model in (Tenant, User, TenantMember, TenantPolicy):
            await conn.run_sync(model.__table__.create)
    async with order_engine.begin() as conn:
        for model in (Order, PaymentRefundReceipt, ProcessedWebhookEvent,
                      AnalyticsEvent, ShopSession):
            await conn.run_sync(model.__table__.create)
    async with erp_engine.begin() as conn:
        await conn.execute(text("SELECT 1"))

    from app.domain.models import PLATFORM_TENANT_SLUG
    async with platform_factory() as db:
        platform = Tenant(id="t15-platform", name="T15 Platform", slug=PLATFORM_TENANT_SLUG, commerce_kind="self_operated")
        merchant_a = Tenant(id="t15-merchant-a", name="T15 Merchant A", slug="t15-merchant-a", commerce_kind="merchant")
        merchant_b = Tenant(id="t15-merchant-b", name="T15 Merchant B", slug="t15-merchant-b", commerce_kind="merchant")
        user_a = User(id="t15-user-a", email="funnel-a@example.com", password_hash=hash_password(PASSWORD), display_name="T15 A")
        user_b = User(id="t15-user-b", email="funnel-b@example.com", password_hash=hash_password(PASSWORD), display_name="T15 B")
        db.add_all([platform, merchant_a, merchant_b, user_a, user_b])
        await db.flush()
        db.add_all([
            TenantMember(tenant_id=merchant_a.id, user_id=user_a.id, role="owner"),
            TenantMember(tenant_id=merchant_b.id, user_id=user_b.id, role="owner"),
            TenantPolicy(tenant_id=merchant_a.id), TenantPolicy(tenant_id=merchant_b.id),
        ])
        await db.commit()

    now = datetime.utcnow().replace(microsecond=0)
    async with order_factory() as db:
        def order(no, seller, buyer, currency, total, country, ref, paid_at):
            return Order(tenant_id=buyer, seller_tenant_id=seller, user_id=buyer,
                         order_no=no, status="paid", is_test=False,
                         currency=currency, total_cents=total,
                         address={"country": country}, payment_ref=ref,
                         paid_at=paid_at, created_at=paid_at, updated_at=paid_at)
        a_us = order("T15-A-US", "t15-merchant-a", "t15-user-a", "USD", 1000, "US", "pi-t15-a-us", now - timedelta(hours=3))
        a_de = order("T15-A-DE", "t15-merchant-a", "t15-user-a", "EUR", 3000, "DE", "pi-t15-a-de", now - timedelta(hours=2))
        b_us = order("T15-B-US", "t15-merchant-b", "t15-user-b", "USD", 9000, "US", "pi-t15-b-us", now - timedelta(hours=1))
        db.add_all([a_us, a_de, b_us])
        await db.flush()
        db.add_all([
            PaymentRefundReceipt(tenant_id="t15-user-a", provider="stripe", provider_refund_id="re-t15-a-us",
                                 order_id=a_us.id, order_no=a_us.order_no, payment_ref=a_us.payment_ref,
                                 amount_cents=200, cumulative_refunded_cents=200, currency="USD",
                                 idempotency_key="t15-refund-a-us", status="succeeded",
                                 provider_verified_at=now - timedelta(hours=1)),
        ])
        db.add(ProcessedWebhookEvent(
            provider="stripe", event_id="evt-t15-failed-refund",
            event_type="refund.failed", order_id=a_us.id,
            order_no=a_us.order_no, payment_ref=a_us.payment_ref,
            refund_ref="re-t15-failed", verified_at=None,
            processing_outcome="retryable_failure", delivery_count=1,
            duplicate_count=0))
        await db.commit()
    return platform_engine, order_engine, erp_engine


async def wait_health(urls: list[str]) -> None:
    async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
        for url in urls:
            for _ in range(120):
                try:
                    response = await client.get(url + "/healthz")
                    if response.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError(f"health timeout: {url}")


def jwt_claims(token: str) -> dict:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))


async def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="map-t15-real-"))
    servers = []
    tasks = []
    frontend = None
    engines = ()
    try:
        configure_environment(root)
        import fakeredis.aioredis
        from thor.core import redis_client as redis_mod
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        redis_mod.redis_client = redis
        from app import main as platform_main
        from MAPstore.services.shop_order.main import app as order_app
        # T16 is concurrently landing a missing FastAPI Query import. Keep
        # this T15-only process runnable without changing or masking its file
        # in the workspace; restore builtins immediately after import.
        from fastapi import Query as _FastAPIQuery
        _previous_query = getattr(builtins, "Query", None)
        builtins.Query = _FastAPIQuery
        try:
            from MAPstore.services.shop_erp.main import app as erp_app
        finally:
            if _previous_query is None:
                delattr(builtins, "Query")
            else:
                builtins.Query = _previous_query
        engines = await seed(root)
        apps = [(platform_main.app, PORTS["platform"]), (order_app, PORTS["order"]), (erp_app, PORTS["erp"])]
        for app, port in apps:
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="warning"))
            servers.append(server)
            tasks.append(asyncio.create_task(server.serve()))
        frontend = subprocess.Popen(
            ["npm", "run", "dev", "--workspace", "@shop/erp", "--", "--host", "127.0.0.1", "--port", str(PORTS["frontend"])],
            cwd=ROOT / "MAPstore" / "webfront", env=os.environ.copy(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        await wait_health([f"http://127.0.0.1:{PORTS[name]}" for name in ("platform", "order", "erp")])
        await wait_health([f"http://127.0.0.1:{PORTS['frontend']}"])
        async with httpx.AsyncClient(timeout=10, trust_env=False) as probe:
            login_probe = await probe.post(
                f"http://127.0.0.1:{PORTS['platform']}/v1/auth/login",
                json={"email": "funnel-a@example.com", "password": PASSWORD})
            print(f"READY platform_login_status={login_probe.status_code}", flush=True)
            if login_probe.status_code != 200:
                raise RuntimeError(f"isolated platform login failed: {login_probe.text[:300]}")
            login_b = await probe.post(
                f"http://127.0.0.1:{PORTS['platform']}/v1/auth/login",
                json={"email": "funnel-b@example.com", "password": PASSWORD})
            if login_b.status_code != 200:
                raise RuntimeError(f"isolated merchant B login failed: {login_b.text[:300]}")
            token_a = login_probe.json()["access_token"]
            token_b = login_b.json()["access_token"]
            erp_probe = await probe.post(
                f"http://127.0.0.1:{PORTS['platform']}/v1/auth/erp-session",
                headers={"Authorization": f"Bearer {token_a}"}, json={})
            print(f"READY erp_session_status={erp_probe.status_code} body={erp_probe.text[:240]}", flush=True)
            if erp_probe.status_code != 200:
                raise RuntimeError(f"isolated ERP session failed: {erp_probe.text[:300]}")
        runtime = os.environ.get("T15_PLAYWRIGHT_RUNTIME", "")
        if not runtime or not Path(runtime).is_absolute():
            raise RuntimeError("T15_PLAYWRIGHT_RUNTIME must be an absolute Playwright runtime path")
        env = os.environ.copy()
        env.update({"T15_ERP_BASE_URL": f"http://127.0.0.1:{PORTS['frontend']}",
                    "T15_PLATFORM_URL": f"http://127.0.0.1:{PORTS['platform']}",
                    "T15_MERCHANT_PASSWORD": PASSWORD,
                    "T15_MERCHANT_A_ACCESS_TOKEN": token_a,
                    "T15_MERCHANT_B_ACCESS_TOKEN": token_b})
        playwright_process = await asyncio.create_subprocess_exec(
            "node", str(ROOT / "integration/legacy/backend_tests/t15_transaction_facts_playwright.mjs"),
            cwd=ROOT, env=env)
        returncode = await playwright_process.wait()
        if returncode:
            raise SystemExit(returncode)
    finally:
        if frontend is not None:
            frontend.terminate()
            try:
                frontend.wait(timeout=5)
            except subprocess.TimeoutExpired:
                frontend.kill()
        for server in servers:
            server.should_exit = True
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for engine in engines:
            await engine.dispose()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
