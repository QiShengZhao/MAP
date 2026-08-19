"""幂等初始化 Waffo Pancake：店铺 → 订阅商品 → Webhook。

用法（需 WAFFO_MERCHANT_ID 与 WAFFO_MERCHANT_PRIVATE_KEY 环境变量）：
    python scripts/init_waffo.py --webhook-url https://www.example.com/v1/billing/waffo-webhook

结束后输出需要写入 .env 的 WAFFO_STORE_ID / WAFFO_PRODUCT_* 配置行。
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings                 # noqa: E402
from MAPstore.backend.platform_services.waffo import PancakeClient  # noqa: E402

STORE_NAME = "MAP Platform"
PRODUCTS = [
    # (env 字段, 商品名, 周期, 美元定价, metadata.plan)
    ("WAFFO_PRODUCT_PRO_MONTH", "MAP Pro Monthly", "monthly", "14.99", "pro"),
    ("WAFFO_PRODUCT_TEAM_MONTH", "MAP Team Monthly", "monthly", "42.99", "team"),
]
WEBHOOK_EVENTS = [
    "order.completed", "subscription.activated",
    "subscription.payment_succeeded", "subscription.canceling",
    "subscription.uncanceled", "subscription.canceled",
    "subscription.past_due", "refund.succeeded", "refund.failed",
]


async def ensure_store(client: PancakeClient) -> dict:
    stores = await client.list_stores()
    if settings.WAFFO_STORE_ID:
        for s in stores:
            if s["id"] == settings.WAFFO_STORE_ID:
                return s
    if len(stores) == 1:
        return stores[0]
    if not stores:
        store = await client.create_store(STORE_NAME)
        print(f"[+] store created: {store.get('id')} ({store.get('slug')})")
        return store
    raise SystemExit("多个店铺且未配置 WAFFO_STORE_ID，请先指定：\n"
                     + "\n".join(f"  {s['id']}  {s['name']}" for s in stores))


async def ensure_products(client: PancakeClient, store_id: str) -> dict:
    prods = await client.list_subscription_products(store_id)
    # 仅认 active 商品，避免历史重名/已停用商品干扰
    existing = {p["name"]: p for p in prods if p.get("status") == "active"}
    out = {}
    for env_key, name, period, amount, plan in PRODUCTS:
        configured = getattr(settings, env_key, "")
        if configured:
            out[env_key] = configured
            continue
        if name in existing:
            out[env_key] = existing[name]["id"]
            print(f"[=] product exists: {name} -> {existing[name]['id']}")
            continue
        product = await client.create_subscription_product(
            store_id, name, period, amount,
            currency=settings.WAFFO_CURRENCY, metadata={"plan": plan})
        out[env_key] = product.get("id", "")
        print(f"[+] product created: {name} {amount} {settings.WAFFO_CURRENCY}"
              f" -> {out[env_key]}")
    return out


async def ensure_webhook(client: PancakeClient, store_id: str, url: str,
                         test_mode: bool) -> None:
    for wh in await client.list_webhooks(store_id):
        if wh.get("url") == url and wh.get("channel") == "http" \
                and bool(wh.get("testMode")) == test_mode:
            print(f"[=] webhook exists: {url} (testMode={test_mode})")
            return
    wh = await client.add_webhook(store_id, url, WEBHOOK_EVENTS,
                                  test_mode=test_mode)
    print(f"[+] webhook added: {url} id={wh.get('id')} (testMode={test_mode})")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--webhook-url", required=True,
                    help="线上 webhook 地址，如 https://域名/v1/billing/waffo-webhook")
    ap.add_argument("--prod", action="store_true",
                    help="注册生产模式 webhook（默认测试模式）")
    args = ap.parse_args()

    client = PancakeClient()
    store = await ensure_store(client)
    store_id = store["id"]
    print(f"[*] store: {store_id} ({store.get('name')})")

    product_ids = await ensure_products(client, store_id)
    await ensure_webhook(client, store_id, args.webhook_url,
                         test_mode=not args.prod)

    print("\n把以下配置写入 .env：")
    print(f"WAFFO_STORE_ID={store_id}")
    for env_key, pid in product_ids.items():
        print(f"{env_key}={pid}")


if __name__ == "__main__":
    asyncio.run(main())
