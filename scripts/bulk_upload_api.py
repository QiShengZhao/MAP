"""通过平台管理端 API 批量上架阿里国际站风格商品（幂等，可重复执行）。

适用场景：本地无法直连数据库时，直接调用线上后台接口批量上数据。

用法：
    PLATFORM_EMAIL=admin@example.com PLATFORM_PASSWORD=*** \
        python scripts/bulk_upload_api.py

环境变量：
    BULK_BASE_URL       站点地址，默认 https://www.cabvqfg.kdns.fr
    PLATFORM_TOKEN      已登录的 access token（有则直接用，跳过登录）
    PLATFORM_EMAIL      平台管理员邮箱（无 token 时用账密登录）
    PLATFORM_PASSWORD   平台管理员密码

行为：
- 分类按 slug 幂等（存在则更新，不存在则创建）
- 商品按 name 幂等；规格按 sku 幂等（存在则更新）
- 有规格的商品主档 stock 置 0，库存下沉到规格层
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

# 复用直连库脚本里的数据定义，保持两处数据一致
from scripts.bulk_seed_alibaba import CATEGORIES, PRODUCTS  # noqa: E402

BASE_URL = os.environ.get("BULK_BASE_URL",
                          "https://www.cabvqfg.kdns.fr").rstrip("/")
TOKEN = os.environ.get("PLATFORM_TOKEN", "")
EMAIL = os.environ.get("PLATFORM_EMAIL", "")
PASSWORD = os.environ.get("PLATFORM_PASSWORD", "")


def req(client: httpx.Client, method: str, path: str, **kw) -> httpx.Response:
    """带重试的请求：应对线上容器瞬时重启/连接抖动。"""
    import time as _t
    last = None
    for i in range(5):
        try:
            r = client.request(method, f"{BASE_URL}{path}", **kw)
            if r.status_code >= 500:
                raise httpx.HTTPStatusError("server error", request=r.request,
                                            response=r)
            return r
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            last = e
            _t.sleep(2 * (i + 1))
    raise SystemExit(f"request failed after retries: {method} {path}: {last}")


def login(client: httpx.Client) -> str:
    r = req(client, "POST", "/v1/auth/login",
            json={"email": EMAIL, "password": PASSWORD})
    r.raise_for_status()
    token = r.json().get("access_token")
    if not token:
        raise SystemExit(f"login failed: {r.text}")
    return token


def _put_or_post(client: httpx.Client, list_key: str, get_path: str,
                 post_path: str, put_path_fmt: str, match_key: str,
                 payload: dict, label: str) -> dict:
    """按 match_key 幂等：存在则 PUT 更新，否则 POST 创建。返回目标对象。"""
    rows = req(client, "GET", get_path).json()[list_key]
    hit = next((x for x in rows if x[match_key] == payload[match_key]), None)
    if hit:
        r = req(client, "PUT", put_path_fmt.format(**hit), json=payload)
        verb = "updated"
    else:
        r = req(client, "POST", post_path, json=payload)
        verb = "created"
    if r.status_code >= 400:
        raise SystemExit(f"{verb} {label} failed: {r.status_code} {r.text}")
    print(f"{verb} {label}: {payload[match_key]}")
    return r.json()


def main() -> None:
    client = httpx.Client(timeout=30, verify=True)
    if TOKEN:
        token = TOKEN
        print("using provided PLATFORM_TOKEN")
    else:
        if not EMAIL or not PASSWORD:
            raise SystemExit("set PLATFORM_TOKEN or "
                             "PLATFORM_EMAIL / PLATFORM_PASSWORD first")
        token = login(client)
        print(f"logged in as {EMAIL}")
    client.headers["Authorization"] = f"Bearer {token}"

    # 1) 分类
    cat_id_by_slug: dict[str, str] = {}
    for spec in CATEGORIES:
        c = _put_or_post(
            client, "categories", "/v1/platform/categories",
            "/v1/platform/categories", "/v1/platform/categories/{id}",
            "slug", {k: spec.get(k, "") for k in
                     ("slug", "name", "description", "sort_order")
                     if k in spec} | {"parent_id": "", "active": True},
            "category")
        cat_id_by_slug[spec["slug"]] = c["id"]

    # 2) 商品 + 规格
    for spec in PRODUCTS:
        spec = dict(spec)
        cat_slug = spec.pop("category")
        variants = spec.pop("variants", [])
        payload = {
            "name": spec["name"],
            "description": spec["description"],
            "price_cents": spec["price_cents"],
            "currency": "USD",
            "stock": 0 if variants else spec["stock"],
            "weight_g": spec["weight_g"],
            "option_names": spec.get("option_names", []),
            "category_id": cat_id_by_slug[cat_slug],
            "zone_id": None,
            "active": True,
            "payment_provider": "stripe",
            "waffo_product_id": "",
            "image_url": "",
        }
        p = _put_or_post(client, "products", "/v1/platform/products",
                         "/v1/platform/products",
                         "/v1/platform/products/{id}", "name", payload,
                         "product")

        # 3) 规格：按 sku 幂等
        if variants:
            pid = p["id"]
            existing = req(client, "GET",
                           f"/v1/platform/products/{pid}/variants"
                           ).json()["variants"]
            by_sku = {v["sku"]: v for v in existing}
            for i, vs in enumerate(variants):
                vpayload = {"sku": vs["sku"], "options": vs["options"],
                            "price_cents": vs.get("price_cents", 0),
                            "stock": vs["stock"],
                            "weight_g": vs.get("weight_g", 0),
                            "image_url": "", "sort_order": i,
                            "active": True}
                hit = by_sku.get(vs["sku"])
                if hit:
                    r = req(client, "PUT", f"/v1/platform/variants/"
                            f"{hit['id']}", json=vpayload)
                    verb = "updated"
                else:
                    r = req(client, "POST",
                            f"/v1/platform/products/{pid}/variants",
                            json=vpayload)
                    verb = "created"
                if r.status_code >= 400:
                    raise SystemExit(
                        f"{verb} variant failed: {r.status_code} {r.text}")
                print(f"  {verb} variant: {vs['sku']}")

    # 4) 汇总校验
    n_products = len(req(client, "GET", "/v1/platform/products")
                     .json()["products"])
    n_cats = len(req(client, "GET", "/v1/platform/categories")
                 .json()["categories"])
    print(f"\ndone. categories={n_cats}, products={n_products}")


if __name__ == "__main__":
    main()
