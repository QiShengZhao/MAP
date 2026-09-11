"""试验 new-api 渠道创建 body 格式。"""
import os
import asyncio
import sys

sys.path.insert(0, "/srv")

import httpx  # noqa: E402
from thor.platform_services.newapi import NewApiClient  # noqa: E402

DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")  # 从环境变量读取，勿硬编码


async def try_create(cli, body, label):
    token = await cli._login()
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{cli.base_url}/api/channel/", json=body,
                         headers={"Authorization": f"Bearer {token}"})
        ok = False
        try:
            j = r.json()
            ok = bool(j.get("success"))
        except Exception:
            pass
        print(f"[{label}] status={r.status_code} ok={ok} body={r.text[:200]}")
        return ok


async def main() -> None:
    cli = NewApiClient()
    ch = {
        "type": 1,
        "name": "DeepSeek",
        "key": DEEPSEEK_KEY,
        "base_url": "https://api.deepseek.com",
        "models": "deepseek-chat,deepseek-reasoner",
        "group": "default",
        "model_mapping": "",
        "priority": 10,
        "weight": 10,
    }
    # 格式1: 直接对象
    ok = await try_create(cli, ch, "direct")
    if ok:
        return
    # 格式2: {"channel": {...}}
    ok = await try_create(cli, {"channel": ch}, "wrapped")
    if ok:
        return
    # 格式3: 用 GET 看现有渠道结构（了解字段）
    token = await cli._login()
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{cli.base_url}/api/channel/?p=0&page_size=100",
                        headers={"Authorization": f"Bearer {token}"})
        print("GET channels:", r.text[:300])


asyncio.run(main())
