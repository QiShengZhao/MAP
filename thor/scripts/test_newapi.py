"""测试 NewAPI 网关：登录、列模型、建 token、调 chat/completions。"""
import asyncio
import json
import os
import sys

sys.path.insert(0, "/srv")

import httpx  # noqa: E402
from thor.platform_services.newapi import NewApiClient  # noqa: E402


async def main() -> None:
    cli = NewApiClient()
    print("enabled:", cli.enabled)
    try:
        models = await cli.list_models()
        print("MODELS:", json.dumps(models, ensure_ascii=False)[:400])
    except Exception as e:
        print("list_models ERR:", str(e)[:300])
        return

    try:
        tk = await cli.ensure_tenant_token("probe-ai-chat", ["*"])
        print("TOKEN_KEY:", (tk.get("key") or "")[:20] or "NONE")
        key = tk.get("key")
        if key:
            # 容器内调 new-api（避免走公网 HTTPS）
            base = os.environ.get("NEWAPI_BASE_URL", "http://new-api:3000")
            body = json.dumps({
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "say hi in 3 words"}],
                "max_tokens": 20,
            }).encode()
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.post(f"{base}/v1/chat/completions", content=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
                print("CHAT STATUS:", r.status_code)
                print(r.text[:300])
    except Exception as e:
        print("token/chat ERR:", str(e)[:300])


asyncio.run(main())
