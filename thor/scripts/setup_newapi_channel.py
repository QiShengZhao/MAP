"""把 DeepSeek 配置为 new-api 渠道（带 mode 字段），并验证全链路。"""
import asyncio
import json
import os
import sys

sys.path.insert(0, "/srv")

import httpx  # noqa: E402
from thor.platform_services.newapi import NewApiClient  # noqa: E402

DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "")  # 从环境变量读取，勿硬编码


async def ensure_channel(cli: NewApiClient) -> int | None:
    data = await cli._req("GET", "/api/channel/?p=0&page_size=100")
    items = (data or {}).get("items") or [] if isinstance(data, dict) else []
    for ch in items:
        if ch.get("name") == "DeepSeek":
            print("channel exists:", ch.get("id"), "| models:", ch.get("models"))
            return ch.get("id")
    body = {
        "mode": "single",
        "channel": {
            "type": 1,
            "name": "DeepSeek",
            "key": DEEPSEEK_KEY,
            "base_url": "https://api.deepseek.com",
            "models": "deepseek-chat,deepseek-reasoner",
            "group": "default",
            "model_mapping": "",
            "priority": 10,
            "weight": 10,
            "status": 1,
        },
    }
    created = await cli._req("POST", "/api/channel/", json=body)
    print("channel created:", created)
    return created.get("id") if isinstance(created, dict) else None


async def main() -> None:
    cli = NewApiClient()
    ch_id = await ensure_channel(cli)
    print("channel_id:", ch_id)

    models = await cli.list_models()
    print("MODELS:", json.dumps(models, ensure_ascii=False)[:300])

    tk = await cli.ensure_tenant_token("ai-chat-probe", ["deepseek-chat"])
    key = tk.get("key")
    print("TOKEN_KEY:", (key or "")[:18] or "NONE")
    if key:
        base = os.environ.get("NEWAPI_BASE_URL", "http://new-api:3000")
        body = json.dumps({
            "model": "deepseek-chat",
            "messages": [{"role": "user", "content": "用一句话介绍你自己"}],
            "max_tokens": 60,
        }).encode()
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(f"{base}/v1/chat/completions", content=body,
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + key})
            print("CHAT STATUS:", r.status_code)
            if r.status_code == 200:
                d = r.json()
                print("REPLY:", d["choices"][0]["message"]["content"][:150])
            else:
                print(r.text[:300])


asyncio.run(main())
