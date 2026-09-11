"""测试 LLM 通道可用性（统一经 NewAPI 网关）。

用法（容器内）：
    python scripts/test_llm.py
    # 或指定网关：
    NEWAPI_BASE_URL=http://new-api:3000 python scripts/test_llm.py

认证优先用 NewAPI 租户令牌（诊断专用租户，NEWAPI_TEST_TENANT 可配置，
默认 ``diagnostic``——不借用任何生产租户令牌），未配置网关时回退 OPENAI 直连
仅用于本地兼容诊断；运行时所有 LLM 调用统一走 model_router（见
``MAPstore/services/shop_erp/erp_ai.py``），不再有全平台共享令牌。
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx  # noqa: E402


async def main() -> None:
    base = (os.environ.get("NEWAPI_BASE_URL")
            or os.environ.get("NEWAPI_PUBLIC_URL")
            or "http://new-api:3000").rstrip("/")
    key = os.environ.get("NEWAPI_KEY", "")
    test_tenant = os.environ.get("NEWAPI_TEST_TENANT", "diagnostic")

    if not key:
        from thor.platform_services.newapi import NewApiClient  # noqa: E402
        cli = NewApiClient()
        try:
            tk = await cli.ensure_tenant_token(test_tenant, ["deepseek-chat"])
            key = tk.get("key") or ""
        except Exception as e:  # noqa: BLE001
            print("newapi token ERR:", str(e)[:200])
    print("BASE:", base)
    print("KEY_PREFIX:", key[:12] if key else "EMPTY")

    body = json.dumps({
        "model": os.environ.get("NEWAPI_MODEL", "deepseek-chat"),
        "messages": [{"role": "user", "content": "say hi"}],
        "max_tokens": 10,
    }).encode()
    url = base + "/v1/chat/completions"
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(url, content=body,
                         headers={"Content-Type": "application/json",
                                  "Authorization": "Bearer " + key})
        print("STATUS:", r.status_code)
        print(r.text[:300])


if __name__ == "__main__":
    asyncio.run(main())
