"""T17 reproducible local performance baseline on built Vite artifacts."""
from __future__ import annotations

import asyncio
from contextlib import suppress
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
PORTS = {"platform": 18859, "shopfront": 15199, "erp": 15198}


async def wait_for(url: str) -> None:
    async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
        for _ in range(120):
            with suppress(httpx.HTTPError):
                response = await client.get(url)
                if response.status_code in (200, 404, 503):
                    return
            await asyncio.sleep(0.1)
    raise RuntimeError(f"service did not start: {url}")


async def main() -> None:
    root = Path(tempfile.mkdtemp(prefix="map-t17-performance-"))
    server = None
    task = None
    previews = []
    try:
        env = os.environ.copy()
        env.update({
            "DATABASE_URL": f"sqlite+aiosqlite:///{root / 'platform.db'}",
            "ENV": "test", "DB_ALLOW_SHARED_FALLBACK": "false",
            "JWT_SECRET": "t17-performance-secret-32-bytes",
            "JWT_ACTIVE_KID": "t17-performance", "REQUIRE_EMAIL_CODE": "false",
            "NACOS_ENABLED": "false", "ANALYTICS_VIA_DORIS_ENABLED": "false",
            "CATALOG_SERVICE_URL": "", "ORDER_SERVICE_URL": "", "ERP_SERVICE_URL": "",
            "SUPPORT_SERVICE_URL": "", "VITE_API_TARGET": f"http://127.0.0.1:{PORTS['platform']}",
        })
        build = subprocess.run(["npm", "run", "build"], cwd=ROOT / "MAPstore/webfront", env=env, check=False)
        if build.returncode:
            raise SystemExit(build.returncode)
        import fakeredis.aioredis
        from thor.core import redis_client
        redis_client.redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        from app import main as platform_main
        server = uvicorn.Server(uvicorn.Config(platform_main.app, host="127.0.0.1", port=PORTS["platform"], lifespan="off", log_level="warning"))
        task = asyncio.create_task(server.serve())
        webfront = ROOT / "MAPstore/webfront"
        for workspace, port in (("@shop/shopfront", PORTS["shopfront"]), ("@shop/erp", PORTS["erp"])):
            previews.append(subprocess.Popen(["npm", "run", "preview", "--workspace", workspace, "--", "--host", "127.0.0.1", "--port", str(port)], cwd=webfront, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        await wait_for(f"http://127.0.0.1:{PORTS['platform']}/healthz")
        await wait_for(f"http://127.0.0.1:{PORTS['shopfront']}/store/")
        await wait_for(f"http://127.0.0.1:{PORTS['erp']}/erp/")
        node_env = env.copy()
        node_env.update({
            "T17_SHOPFRONT_URL": f"http://127.0.0.1:{PORTS['shopfront']}",
            "T17_ERP_URL": f"http://127.0.0.1:{PORTS['erp']}",
            "T17_PERFORMANCE_EVIDENCE": "/private/tmp/map-t17-performance/evidence.json",
            "T17_PLAYWRIGHT_RUNTIME": "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs",
            "T17_CHROME": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        })
        result = subprocess.run(["node", str(ROOT / "integration/legacy/backend_tests/t17_performance_gate.mjs")], cwd=ROOT, env=node_env, check=False)
        if result.returncode:
            raise SystemExit(result.returncode)
    finally:
        for preview in previews:
            preview.terminate()
            with suppress(subprocess.TimeoutExpired):
                preview.wait(timeout=5)
        if server is not None:
            server.should_exit = True
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
