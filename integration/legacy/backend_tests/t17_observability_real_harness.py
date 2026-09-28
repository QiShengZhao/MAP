"""T17 isolated real-service gate for request correlation and readiness."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
PORTS = {"platform": 18857, "shopfront": 15187, "erp": 15188}


def configure(root: Path) -> None:
    os.environ.update({
        "DATABASE_URL": f"sqlite+aiosqlite:///{root / 'platform.db'}",
        "ENV": "test", "DB_ALLOW_SHARED_FALLBACK": "false",
        "JWT_SECRET": "t17-observability-secret-32-bytes",
        "JWT_ACTIVE_KID": "t17-observability", "REQUIRE_EMAIL_CODE": "false",
        "NACOS_ENABLED": "false", "ANALYTICS_VIA_DORIS_ENABLED": "false",
        "CATALOG_SERVICE_URL": "", "ORDER_SERVICE_URL": "", "ERP_SERVICE_URL": "",
        "SUPPORT_SERVICE_URL": "", "VITE_API_TARGET": f"http://127.0.0.1:{PORTS['platform']}",
        "VITE_API_BASE": "",
    })


async def wait_for(url: str) -> None:
    async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
        for _ in range(120):
            with suppress(httpx.HTTPError):
                response = await client.get(url)
                if response.status_code in (200, 503):
                    return
            await asyncio.sleep(0.1)
    raise RuntimeError(f"service did not start: {url}")


async def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="map-t17-observability-"))
    servers = []
    tasks = []
    frontends = []
    try:
        configure(root)
        import fakeredis.aioredis
        from thor.core import redis_client
        redis_client.redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        from app import main as platform_main
        server = uvicorn.Server(uvicorn.Config(platform_main.app, host="127.0.0.1",
                                               port=PORTS["platform"], lifespan="off",
                                               log_level="warning"))
        servers.append(server)
        tasks.append(asyncio.create_task(server.serve()))
        webfront = ROOT / "MAPstore" / "webfront"
        for workspace, port in (("@shop/shopfront", PORTS["shopfront"]), ("@shop/erp", PORTS["erp"])):
            frontends.append(subprocess.Popen(
                ["npm", "run", "dev", "--workspace", workspace, "--", "--host", "127.0.0.1", "--port", str(port)],
                cwd=webfront, env=os.environ.copy(), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL))
        await wait_for(f"http://127.0.0.1:{PORTS['platform']}/healthz")
        await wait_for(f"http://127.0.0.1:{PORTS['shopfront']}/store/")
        await wait_for(f"http://127.0.0.1:{PORTS['erp']}/login")
        async with httpx.AsyncClient(timeout=10, trust_env=False) as probe:
            responses = []
            for path, request_id in (("/healthz", "t17-health"), ("/readyz", "t17-ready")):
                response = await probe.get(f"http://127.0.0.1:{PORTS['platform']}{path}",
                                           headers={"X-Request-Id": request_id})
                body = response.json()
                if response.status_code != 200 or body.get("ok") is not True:
                    raise RuntimeError(f"{path} failed: {response.status_code} {body}")
                responses.append({"path": path, "status": response.status_code,
                                  "body": body, "request_id": response.headers.get("x-request-id"),
                                  "headers": {key: response.headers.get(key) for key in (
                                      "content-type", "x-content-type-options", "x-frame-options",
                                      "referrer-policy", "content-security-policy",
                                      "strict-transport-security") if response.headers.get(key) is not None}})
            response = await probe.post(
                f"http://127.0.0.1:{PORTS['platform']}/v1/shop/reviews",
                headers={"X-Request-Id": "t17-write", "Content-Type": "application/json"},
                content=b"{}")
            body = response.json()
            if response.status_code != 503 or body.get("error", {}).get("code") != "service_unavailable":
                raise RuntimeError(f"write error contract failed: {response.status_code} {body}")
            responses.append({"path": "/v1/shop/reviews", "method": "POST",
                              "status": response.status_code, "body": body,
                              "request_id": response.headers.get("x-request-id"),
                              "headers": {key: response.headers.get(key) for key in (
                                  "content-type", "x-content-type-options", "x-frame-options",
                                  "referrer-policy", "content-security-policy",
                                  "strict-transport-security") if response.headers.get(key) is not None}})
            http_facts = {"ok": True, "responses": responses}
        env = os.environ.copy()
        env.update({
            "T17_PLATFORM_URL": f"http://127.0.0.1:{PORTS['platform']}",
            "T17_SHOPFRONT_URL": f"http://127.0.0.1:{PORTS['shopfront']}",
            "T17_ERP_URL": f"http://127.0.0.1:{PORTS['erp']}",
            "T17_EVIDENCE": "/private/tmp/map-t17-observability/evidence.json",
            "T17_PLAYWRIGHT_RUNTIME": "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs",
            "T17_CHROME": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "T17_HTTP_FACTS_JSON": json.dumps(http_facts),
        })
        result = subprocess.run(
            ["node", str(ROOT / "integration/legacy/backend_tests/t17_observability_real_playwright.mjs")],
            cwd=ROOT, env=env, check=False)
        if result.returncode:
            raise SystemExit(result.returncode)
    finally:
        for frontend in frontends:
            frontend.terminate()
            with suppress(subprocess.TimeoutExpired):
                frontend.wait(timeout=5)
        for server in servers:
            server.should_exit = True
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
