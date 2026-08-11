"""WorkBuddy 平台管理员 CLI：用命令行完成管理控制台的全部运营操作。

设计目标：让 WorkBuddy（AI 智能体）通过本脚本"代替管理员"操作平台，
无需解析页面、无需手写 HTTP 请求。所有输出均为 JSON，便于 Agent 解析。

认证（环境变量，优先级 WB_TOKEN > 账密登录）：
    WB_BASE_URL   站点地址，默认 https://www.metaflowing.com
    WB_TOKEN      已登录的 access token（有则直接用）
    WB_EMAIL      平台管理员账号邮箱（无 token 时账密登录）
    WB_PASSWORD   平台管理员密码

用法示例：
    python workbuddy/wb_admin.py patrol                     # 每日巡检报告
    python workbuddy/wb_admin.py orders --status paid       # 待发货订单
    python workbuddy/wb_admin.py ship ORD-XXXX yunexpress LP123456
    python workbuddy/wb_admin.py refund-requests            # 待审批退款
    python workbuddy/wb_admin.py refund-approve <rr_id>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx

# 自动加载脚本同目录的 .env（文件值优先，WorkBuddy 无需单独配置环境变量）
_env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_env_file):
    with open(_env_file, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                if _v.strip():
                    os.environ[_k.strip()] = _v.strip()

BASE_URL = os.environ.get("WB_BASE_URL",
                          "https://www.metaflowing.com").rstrip("/")
TOKEN = os.environ.get("WB_TOKEN", "")
EMAIL = os.environ.get("WB_EMAIL", "")
PASSWORD = os.environ.get("WB_PASSWORD", "")

_client: "httpx.Client | None" = None


def _do_login(c: httpx.Client) -> None:
    """账密登录拿新 token，写入全局 TOKEN 与 client header（供 401 时自愈）。"""
    global TOKEN
    if not EMAIL or not PASSWORD:
        raise SystemExit(json.dumps(
            {"ok": False,
             "error": "set WB_TOKEN or WB_EMAIL / WB_PASSWORD first"}))
    rr = c.request("POST", f"{BASE_URL}/v1/auth/login",
                   json={"email": EMAIL, "password": PASSWORD})
    if rr.status_code >= 400:
        raise SystemExit(json.dumps({"ok": False, "error": "login failed",
                                     "detail": rr.text[:500]}))
    TOKEN = rr.json().get("access_token", "")
    if not TOKEN:
        raise SystemExit(json.dumps({"ok": False, "error": "login failed",
                                     "detail": rr.text[:500]}))
    c.headers["Authorization"] = f"Bearer {TOKEN}"


def _retry(client: httpx.Client, method: str, path: str, **kw) -> httpx.Response:
    """带重试的请求：应对线上容器瞬时重启/连接抖动；401 自动重登录。"""
    last = None
    for i in range(3):
        try:
            r = client.request(method, f"{BASE_URL}{path}", **kw)
            if r.status_code == 401 and i < 2:
                # token 过期：重登录拿新 token 后重试一次
                try:
                    _do_login(client)
                    continue
                except SystemExit:
                    return r  # 重登录失败，原样返回 401 错误
            if r.status_code >= 500:
                raise httpx.HTTPStatusError("server error", request=r.request,
                                            response=r)
            return r
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            last = e
            time.sleep(2 * (i + 1))
    raise SystemExit(json.dumps({"ok": False,
                                 "error": f"request failed after retries: "
                                          f"{method} {path}: {last}"}))


def client() -> httpx.Client:
    """懒初始化：首次调用时登录并缓存 token。"""
    global _client, TOKEN
    if _client is not None:
        return _client
    c = httpx.Client(timeout=30, verify=True)
    if not TOKEN:
        _do_login(c)
    else:
        c.headers["Authorization"] = f"Bearer {TOKEN}"
    _client = c
    return c


def api(method: str, path: str, **kw) -> dict | list:
    """发请求并解析 JSON；4xx 时输出结构化错误（含 detail），方便 Agent 自纠。"""
    r = _retry(client(), method, path, **kw)
    ct = r.headers.get("content-type", "")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text[:300])
        except Exception:
            detail = r.text[:300]
        raise SystemExit(json.dumps({"ok": False, "status": r.status_code,
                                     "error": detail}, ensure_ascii=False))
    if "csv" in ct:
        return {"ok": True, "csv": r.text}
    try:
        return r.json()
    except Exception:
        return {"ok": True, "raw": r.text[:2000]}


def out(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def resolve_order_id(order_ref: str) -> str:
    """order_ref 可以是订单 id 或订单号 ORD-xxxx；订单号自动解析为 id。"""
    if not order_ref.upper().startswith("ORD-"):
        return order_ref
    rows = api("GET", "/v1/platform/orders", params={"q": order_ref})
    for o in rows.get("orders", []):
        if o["order_no"].upper() == order_ref.upper():
            return o["id"]
    raise SystemExit(json.dumps({"ok": False,
                                 "error": f"order not found: {order_ref}"}))


# ---------- 巡检 ----------
def cmd_patrol(_args) -> None:
    """每日巡检：聚合待办事项，一条命令掌握全平台状态。"""
    ov = api("GET", "/v1/platform/overview")
    paid = api("GET", "/v1/platform/orders", params={"status": "paid"})
    rrs = api("GET", "/v1/platform/refund-requests", params={"status": "pending"})
    rets = api("GET", "/v1/platform/returns", params={"status": "requested"})
    reviews = api("GET", "/v1/platform/reviews", params={"status": "pending"})
    products = api("GET", "/v1/platform/products")
    threshold = products.get("low_stock_threshold", 5)
    low = [{"id": p["id"], "name": p["name"], "stock": p["stock"]}
           for p in products.get("products", [])
           if p.get("active") and p.get("stock", 0) <= threshold]
    out({"overview": ov,
         "to_ship": [{"order_no": o["order_no"], "id": o["id"],
                      "total_cents": o["total_cents"]}
                     for o in paid.get("orders", [])],
         "pending_refund_requests": [
             {"id": r["id"], "order_no": r["order_no"],
              "amount_cents": r["amount_cents"], "reason": r["reason"]}
             for r in rrs.get("refund_requests", [])],
         "pending_returns": [{"id": r["id"], "rma_no": r["rma_no"],
                              "reason": r["reason"]}
                             for r in rets.get("returns", [])],
         "pending_reviews": [{"id": r["id"], "product_name": r["product_name"],
                              "rating": r["rating"]}
                             for r in reviews.get("reviews", [])],
         "low_stock": low})


# ---------- 命令注册 ----------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wb_admin", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_text):
        sp = sub.add_parser(name, help=help_text)
        sp.set_defaults(fn=fn)
        return sp

    add("whoami", lambda a: out(api("GET", "/v1/platform/overview")),
        "验证登录并查看平台总览")
    add("patrol", cmd_patrol, "每日巡检报告（待发货/待审退款/退货/评价/低库存）")

    # 平台治理
    add("overview", lambda a: out(api("GET", "/v1/platform/overview")),
        "平台总览指标")
    add("tenants", lambda a: out(api("GET", "/v1/platform/tenants")),
        "租户列表")
    sp = add("tenant-plan", lambda a: out(api(
        "PUT", f"/v1/platform/tenants/{a.tenant_id}/plan",
        json={"plan": a.plan})), "修改租户套餐")
    sp.add_argument("tenant_id")
    sp.add_argument("plan")
    sp = add("tenant-pause", lambda a: out(api(
        "POST", f"/v1/platform/tenants/{a.tenant_id}/pause",
        json={"reason": a.reason})), "暂停租户")
    sp.add_argument("tenant_id")
    sp.add_argument("--reason", default="paused by workbuddy")
    sp = add("tenant-resume", lambda a: out(api(
        "POST", f"/v1/platform/tenants/{a.tenant_id}/resume")), "恢复租户")
    sp.add_argument("tenant_id")
    add("users", lambda a: out(api("GET", "/v1/platform/users")), "用户列表")
    sp = add("user-disable", lambda a: out(api(
        "POST", f"/v1/platform/users/{a.user_id}/disable")), "禁用用户")
    sp.add_argument("user_id")
    sp = add("user-enable", lambda a: out(api(
        "POST", f"/v1/platform/users/{a.user_id}/enable")), "启用用户")
    sp.add_argument("user_id")
    sp = add("runs", lambda a: out(api("GET", "/v1/platform/runs",
                                       params={"limit": a.limit})),
             "跨租户运行审计")
    sp.add_argument("--limit", type=int, default=50)
    sp = add("incidents", lambda a: out(api("GET", "/v1/platform/incidents",
                                            params={"limit": a.limit})),
             "跨租户风控事件")
    sp.add_argument("--limit", type=int, default=50)
    add("gateway-status", lambda a: out(api("GET",
                                            "/v1/platform/gateway-status")),
        "模型网关状态")
    sp = add("model-policy", lambda a: out(api(
        "GET", "/v1/platform/model-policy",
        params={"tenant_id": a.tenant_id})), "查看租户模型策略")
    sp.add_argument("tenant_id")
    sp = add("model-policy-set", lambda a: out(api(
        "PUT", "/v1/platform/model-policy",
        params={"tenant_id": a.tenant_id},
        json={"allowed_models": a.models.split(",") if a.models else [],
              "monthly_token_quota": a.quota})), "设置租户模型策略")
    sp.add_argument("tenant_id")
    sp.add_argument("--models", default="", help="逗号分隔；空=不限制")
    sp.add_argument("--quota", type=int, default=0, help="月 token 配额；0=不限")

    # 商城运营：订单
    sp = add("orders", lambda a: out(api(
        "GET", "/v1/platform/orders",
        params={"status": a.status, "q": a.q})), "订单列表")
    sp.add_argument("--status", default="",
                    help="pending/paid/shipped/delivered/refunded/cancelled")
    sp.add_argument("--q", default="", help="订单号或买家邮箱模糊搜索")
    add("orders-csv", lambda a: out(api("GET",
                                        "/v1/platform/orders/export.csv")),
        "订单 CSV 导出（财务对账）")
    sp = add("ship", lambda a: out(api(
        "POST", f"/v1/platform/orders/{resolve_order_id(a.order)}/ship",
        json={"carrier": a.carrier, "tracking_no": a.tracking_no})),
        "订单发货（order 可用订单号 ORD-xxx 或 id）")
    sp.add_argument("order")
    sp.add_argument("carrier")
    sp.add_argument("tracking_no")
    sp = add("refund", lambda a: out(api(
        "POST", f"/v1/platform/orders/{resolve_order_id(a.order)}/refund",
        json={"amount_cents": a.amount} if a.amount else {})),
        "订单退款（默认全额）")
    sp.add_argument("order")
    sp.add_argument("--amount", type=int, default=0, help="部分退款金额（分）")
    sp = add("tracking", lambda a: out(api(
        "GET", f"/v1/platform/shipments/{a.shipment_id}/tracking")),
        "查询物流轨迹")
    sp.add_argument("shipment_id")

    # 售后：退款申请审批
    sp = add("refund-requests", lambda a: out(api(
        "GET", "/v1/platform/refund-requests", params={"status": a.status})),
        "退款申请列表")
    sp.add_argument("--status", default="pending")
    sp = add("refund-approve", lambda a: out(api(
        "POST", f"/v1/platform/refund-requests/{a.rr_id}/approve")),
        "通过退款申请（自动走 Stripe 退款并通知买家）")
    sp.add_argument("rr_id")
    sp = add("refund-reject", lambda a: out(api(
        "POST", f"/v1/platform/refund-requests/{a.rr_id}/reject")),
        "驳回退款申请")
    sp.add_argument("rr_id")

    # 售后：退货 RMA 流转 requested -> approved -> received -> refunded
    sp = add("returns", lambda a: out(api(
        "GET", "/v1/platform/returns", params={"status": a.status})),
        "退货单列表")
    sp.add_argument("--status", default="")
    sp = add("return-approve", lambda a: out(api(
        "POST", f"/v1/platform/returns/{a.return_id}/approve",
        json={"return_address": json.loads(a.address) if a.address else {},
              "refund_amount_cents": a.amount or None,
              "restock": not a.no_restock, "note": a.note})),
        "同意退货（可指定退货地址/退款金额）")
    sp.add_argument("return_id")
    sp.add_argument("--address", default="", help="JSON 格式退货地址")
    sp.add_argument("--amount", type=int, default=0, help="退款金额（分），默认全额")
    sp.add_argument("--no-restock", action="store_true", help="不回补库存")
    sp.add_argument("--note", default="")
    sp = add("return-reject", lambda a: out(api(
        "POST", f"/v1/platform/returns/{a.return_id}/reject",
        json={"note": a.note})), "拒绝退货")
    sp.add_argument("return_id")
    sp.add_argument("--note", default="")
    sp = add("return-receive", lambda a: out(api(
        "POST", f"/v1/platform/returns/{a.return_id}/receive")),
        "仓库确认收到退货（自动回补库存）")
    sp.add_argument("return_id")
    sp = add("return-refund", lambda a: out(api(
        "POST", f"/v1/platform/returns/{a.return_id}/refund")),
        "收货后退款，完成退货闭环")
    sp.add_argument("return_id")

    # 商品 / 分类
    add("products", lambda a: out(api("GET", "/v1/platform/products")),
        "商品列表（含低库存阈值）")
    sp = add("product-get", lambda a: out(api(
        "GET", f"/v1/platform/products/{a.product_id}")), "商品详情")
    sp.add_argument("product_id")
    sp = add("product-create", lambda a: out(_product_create(a)),
            "创建商品（单条）")
    sp.add_argument("name")
    sp.add_argument("--price", type=int, required=True, help="价格（分）")
    sp.add_argument("--desc", default="")
    sp.add_argument("--image", default="", help="商品图 URL")
    sp.add_argument("--currency", default="USD")
    sp.add_argument("--stock", type=int, default=0)
    sp.add_argument("--weight", type=int, default=0, help="重量（克）")
    sp.add_argument("--category", default="", help="分类 id")
    sp.add_argument("--zone", default="", help="运费分区 id")
    sp.add_argument("--provider", choices=["stripe", "waffo"],
                    default="waffo", help="stripe=实体商品 / waffo=数字商品")
    sp.add_argument("--waffo-id", default="", help="Waffo 商品 ID（waffo 渠道）")
    sp.add_argument("--options", default="",
                    help='JSON 数组，如 ["Color","Size"]')
    sp.add_argument("--names", default="",
                    help='多语言名称 JSON，如 \'{"ja":"…","fr":"…"}\'')
    sp.add_argument("--descriptions", default="",
                    help='多语言描述 JSON，如 \'{"ja":"…"}\'')
    sp.add_argument("--countries", default="",
                    help='目标国家 ISO 列表，如 \'["JP","FR"]\'；'
                         '按国家/语言匹配校验多语言文案覆盖，缺失时提示')
    sp.add_argument("--inactive", action="store_true", help="创建后不上架")
    sp = add("products-batch-create", lambda a: out(_products_batch_create(a)),
            "批量创建商品（每条可带 variants），逐条返回结果")
    sp.add_argument("--json", dest="payload", default="",
                    help='JSON，如 \'{"items": [{"data": {...}, "variants": [..]}]}\'')
    sp.add_argument("--file", default="", help="JSON 文件路径（与 --json 二选一）")
    sp = add("product-update", lambda a: out(_product_update(a)),
            "局部更新商品字段（先读后改，幂等）")
    sp.add_argument("product_id")
    sp.add_argument("--json", dest="patch", required=True,
                    help='JSON 补丁，如 \'{"stock": 10, "active": false}\'')
    add("categories", lambda a: out(api("GET", "/v1/platform/categories")),
        "分类列表")
    sp = add("category-create", lambda a: out(api(
        "POST", "/v1/platform/categories",
        json={"slug": a.slug, "name": a.name, "description": a.desc,
              "parent_id": a.parent, "sort_order": a.sort, "active": True})),
        "创建分类")
    sp.add_argument("slug")
    sp.add_argument("name")
    sp.add_argument("--desc", default="")
    sp.add_argument("--parent", default="")
    sp.add_argument("--sort", type=int, default=0)
    sp = add("variants", lambda a: out(api(
        "GET", f"/v1/platform/products/{a.product_id}/variants")),
        "商品规格（SKU）列表")
    sp.add_argument("product_id")
    sp = add("variant-create", lambda a: out(api(
        "POST", f"/v1/platform/products/{a.product_id}/variants",
        json={"sku": a.sku, "options": json.loads(a.options) if a.options else {},
              "price_cents": a.price, "stock": a.stock,
              "weight_g": a.weight, "image_url": a.image,
              "sort_order": a.sort, "active": not a.inactive})),
        "给商品添加规格（SKU）")
    sp.add_argument("product_id")
    sp.add_argument("sku")
    sp.add_argument("--options", default="",
                    help='JSON 对象，如 \'{"Color":"Black"}\'')
    sp.add_argument("--price", type=int, default=0, help="价格（分），0=继承主档")
    sp.add_argument("--stock", type=int, default=0)
    sp.add_argument("--weight", type=int, default=0, help="0=继承主档")
    sp.add_argument("--image", default="")
    sp.add_argument("--sort", type=int, default=0)
    sp.add_argument("--inactive", action="store_true")

    # 评价审核
    sp = add("reviews", lambda a: out(api(
        "GET", "/v1/platform/reviews", params={"status": a.status})),
        "评价列表")
    sp.add_argument("--status", default="pending")
    sp = add("review-moderate", lambda a: out(api(
        "POST", f"/v1/platform/reviews/{a.review_id}/moderate",
        json={"status": a.status, "reply": a.reply})),
        "审核评价：published / rejected / pending")
    sp.add_argument("review_id")
    sp.add_argument("status", choices=["published", "rejected", "pending"])
    sp.add_argument("--reply", default="")

    # 优惠券
    add("coupons", lambda a: out(api("GET", "/v1/platform/coupons")),
        "优惠券列表")
    sp = add("coupon-create", lambda a: out(api(
        "POST", "/v1/platform/coupons",
        json={"code": a.code, "kind": a.kind, "value": a.value,
              "min_subtotal_cents": a.min_subtotal, "max_uses": a.max_uses,
              "expires_at": a.expires or None, "active": True})),
        "创建优惠券")
    sp.add_argument("code")
    sp.add_argument("--kind", choices=["percent", "fixed"], default="percent")
    sp.add_argument("--value", type=int, required=True)
    sp.add_argument("--min-subtotal", type=int, default=0, help="门槛（分）")
    sp.add_argument("--max-uses", type=int, default=0, help="0=不限次")
    sp.add_argument("--expires", default="", help="ISO 时间")
    return p


# 上品多语言：目标国家（ISO 二字码）→ 建议语种。
# 公开商城按买家语言匹配 names/descriptions，缺失逐级回落英文主档；
# 多语国家（CH/BE/SG/CA 等）取主语言，可再覆盖其余主要语种。
COUNTRY_TO_LANG = {
    "US": "en", "GB": "en", "CA": "en", "AU": "en", "NZ": "en",
    "IE": "en", "SG": "en",
    "JP": "ja", "KR": "ko",
    "CN": "zh-CN", "TW": "zh-TW", "HK": "zh-TW",
    "DE": "de", "AT": "de", "CH": "de",
    "FR": "fr", "BE": "fr",
    "ES": "es", "MX": "es", "AR": "es", "CL": "es", "CO": "es",
    "PE": "es",
    "PT": "pt", "BR": "pt",
    "IT": "it", "NL": "nl", "RU": "ru", "PL": "pl", "SE": "sv",
    "TR": "tr",
    "SA": "ar", "AE": "ar", "EG": "ar",
    "TH": "th", "VN": "vi", "ID": "id", "IN": "hi",
}


def missing_lang_hint(countries, names, descriptions) -> str:
    """按目标国家核对多语言文案覆盖：返回缺失语种提示，空串表示已覆盖。

    国家传 ISO 二字码列表（大小写不敏感）；未收录国家不提示（英文回落兜底）。
    """
    if not countries:
        return ""
    wanted = sorted({COUNTRY_TO_LANG.get((c or "").strip().upper(), "")
                     for c in countries} - {""})
    if not wanted:
        return ""
    have = {**({} if not names else names),
            **({} if not descriptions else descriptions)}
    missing = [lng for lng in wanted if not have.get(lng)]
    if not missing:
        return ""
    return (f"目标国家对应语种 {missing} 缺少 names/descriptions 文案，"
            "将回落英文主档；请按国家/语言匹配补齐")


def _product_create(args) -> dict:
    """创建单个商品；option_names 传 JSON 数组，names/descriptions 传多语言文案。"""
    body = {
        "name": args.name,
        "description": args.desc,
        "image_url": args.image,
        "price_cents": args.price,
        "currency": args.currency or "USD",
        "stock": args.stock,
        "weight_g": args.weight,
        "option_names": json.loads(args.options) if args.options else [],
        "category_id": args.category,
        "zone_id": args.zone or None,
        "active": not args.inactive,
        "payment_provider": args.provider,
        "waffo_product_id": args.waffo_id,
        "names": json.loads(args.names) if args.names else {},
        "descriptions": json.loads(args.descriptions)
        if args.descriptions else {},
    }
    resp = api("POST", "/v1/platform/products", json=body)
    if isinstance(resp, dict):
        hint = missing_lang_hint(
            json.loads(args.countries) if args.countries else [],
            body["names"], body["descriptions"])
        if hint:
            resp.setdefault("lang_warnings", []).append(hint)
    return resp


def _products_batch_create(args) -> dict:
    """批量创建商品：--json 内联或 --file 指定 JSON 文件。
    格式：{"items": [{"data": {...}, "variants": [{"sku": ..., "options": {...}, "stock": ...}]}]}"""
    payload = args.payload
    if args.file:
        with open(args.file, encoding="utf-8") as f:
            payload = f.read()
    if not payload.strip():
        raise SystemExit(json.dumps(
            {"ok": False, "error": "need --json or --file"}))
    data = json.loads(payload)
    return api("POST", "/v1/platform/products/batch-create", json=data)


def _product_update(args) -> dict:
    """读-改-写：GET 单商品 -> 应用补丁 -> PUT 全量字段。"""
    patch = json.loads(args.patch)
    cur = api("GET", f"/v1/platform/products/{args.product_id}")
    payload = {k: cur.get(k) for k in (
        "name", "description", "price_cents", "currency", "stock",
        "weight_g", "option_names", "category_id", "zone_id", "active",
        "payment_provider", "waffo_product_id", "image_url",
        "names", "descriptions")}
    payload.update(patch)
    return api("PUT", f"/v1/platform/products/{args.product_id}", json=payload)


def main() -> None:
    args = build_parser().parse_args()
    try:
        args.fn(args)
    except SystemExit:
        raise
    except Exception as e:  # 兜底：Agent 也能拿到结构化错误
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
