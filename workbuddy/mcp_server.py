"""MAP 平台管理 MCP Server（stdio）：让 WorkBuddy 以原生工具方式代替管理员。

能力分两层：
1. 管理操作：订单/售后/商品/评价/租户/用户治理（代替管理员）
2. 全项目视角：业务分析 + 基础设施诊断 + 代码库结构 + 综合报告，
   用于以运营者视角给研发同学输出有数据支撑的优化建议

WorkBuddy 通过 ~/.workbuddy/mcp.json 以 stdio 方式拉起本服务：
    uv run --with fastmcp --with httpx python mcp_server.py

凭证复用同目录 .env：
    WB_BASE_URL / WB_EMAIL / WB_PASSWORD / WB_TOKEN（平台 API）
    WB_SSH_HOST / WB_SSH_PASS（服务器只读诊断，可选）
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import wb_admin  # noqa: E402  （导入即加载 .env 凭证）
from fastmcp import FastMCP  # noqa: E402

mcp = FastMCP(
    "map-platform-admin",
    instructions=(
        "MAP 平台管理员工具集：你是平台管理员，可管理商城订单/售后/商品、"
        "租户与用户。高危操作（大额退款、禁用用户、暂停租户）执行前需向用户确认。"
        "建议每天先调用 patrol 获取待办清单。"),
)


def _safe(fn, *args, **kwargs) -> str:
    """统一包装：捕获 SystemExit/异常，转成结构化 JSON 文本。"""
    try:
        result = fn(*args, **kwargs)
        return json.dumps(result, ensure_ascii=False)
    except SystemExit as e:
        return str(e) if isinstance(e.code, str) else json.dumps(
            {"ok": False, "error": str(e.code)}, ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)


# 拦截 wb_admin 内部的 SystemExit（登录失败/HTTP 错误），
# 转为错误 dict 返回，避免杀掉常驻的 MCP 进程
_orig_api = wb_admin.api


def _api_safe(method, path, **kw):
    try:
        return _orig_api(method, path, **kw)
    except SystemExit as e:
        if isinstance(e.code, str):
            try:
                return json.loads(e.code)
            except json.JSONDecodeError:
                return {"ok": False, "error": e.code}
        return {"ok": False, "error": str(e.code)}


wb_admin.api = _api_safe


def _api(method: str, path: str, **kw):
    return _safe(wb_admin.api, method, path, **kw)


# 上品多语言：目标国家 → 语种映射（见 wb_admin.COUNTRY_TO_LANG）
country_langs = wb_admin.COUNTRY_TO_LANG


def _attach_warning(resp: str, warning: str) -> str:
    """把多语言覆盖提示附加到工具返回 JSON 的 lang_warnings 字段。"""
    if not warning:
        return resp
    try:
        obj = json.loads(resp)
    except (ValueError, TypeError):
        return resp
    if isinstance(obj, dict):
        obj.setdefault("lang_warnings", [])
        if warning not in obj["lang_warnings"]:
            obj["lang_warnings"].append(warning)
        return json.dumps(obj, ensure_ascii=False)
    return resp


# ---------- 巡检与总览 ----------
@mcp.tool()
def patrol() -> str:
    """每日巡检：返回平台总览 + 待发货订单 + 待审退款 + 待处理退货 +
    待审评价 + 低库存商品。管理员日常工作从这里开始。"""
    ov = wb_admin.api("GET", "/v1/platform/overview")
    paid = wb_admin.api("GET", "/v1/platform/orders", params={"status": "paid"})
    rrs = wb_admin.api("GET", "/v1/platform/refund-requests",
                       params={"status": "pending"})
    rets = wb_admin.api("GET", "/v1/platform/returns",
                        params={"status": "requested"})
    reviews = wb_admin.api("GET", "/v1/platform/reviews",
                           params={"status": "pending"})
    products = wb_admin.api("GET", "/v1/platform/products")
    threshold = products.get("low_stock_threshold", 5)
    result = {
        "overview": ov,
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
        "pending_reviews": [{"id": r["id"],
                             "product_name": r["product_name"],
                             "rating": r["rating"]}
                            for r in reviews.get("reviews", [])],
        "low_stock": [{"id": p["id"], "name": p["name"], "stock": p["stock"]}
                      for p in products.get("products", [])
                      if p.get("active") and p.get("stock", 0) <= threshold]}
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def overview() -> str:
    """平台总览指标：租户数、用户数、运行数、GMV、订单、库存预警等。"""
    return _api("GET", "/v1/platform/overview")


# ---------- 订单与发货 ----------
@mcp.tool()
def orders(status: str = "", q: str = "") -> str:
    """订单列表。status 可选：pending/paid/shipped/delivered/refunded/
    cancelled；q 支持订单号或买家邮箱模糊搜索。"""
    return _api("GET", "/v1/platform/orders", params={"status": status, "q": q})


@mcp.tool()
def ship(order: str, carrier: str, tracking_no: str) -> str:
    """订单发货。order 可用订单号 ORD-xxx 或订单 id；
    仅 paid 状态可发货，发货后自动通知买家。"""
    try:
        oid = wb_admin.resolve_order_id(order)
    except SystemExit as e:
        return str(e.code) if isinstance(e.code, str) else str(e.code)
    return _api("POST", f"/v1/platform/orders/{oid}/ship",
                json={"carrier": carrier, "tracking_no": tracking_no})


@mcp.tool()
def refund(order: str, amount_cents: int = 0) -> str:
    """订单退款（Stripe 通道）。amount_cents=0 表示全额退款；
    全额退且未发货时自动回补库存。高危：大额退款前请先与用户确认。"""
    try:
        oid = wb_admin.resolve_order_id(order)
    except SystemExit as e:
        return str(e.code) if isinstance(e.code, str) else str(e.code)
    body = {"amount_cents": amount_cents} if amount_cents else {}
    return _api("POST", f"/v1/platform/orders/{oid}/refund", json=body)


@mcp.tool()
def tracking(shipment_id: str) -> str:
    """查询物流轨迹（17TRACK）。"""
    return _api("GET", f"/v1/platform/shipments/{shipment_id}/tracking")


@mcp.tool()
def orders_export_csv() -> str:
    """导出全平台订单 CSV（财务对账），返回 csv 文本。"""
    return _api("GET", "/v1/platform/orders/export.csv")


# ---------- 退款申请审批 ----------
@mcp.tool()
def refund_requests(status: str = "pending") -> str:
    """退款申请列表（买家发起的售后退款），默认只看待审批。"""
    return _api("GET", "/v1/platform/refund-requests",
                params={"status": status})


@mcp.tool()
def refund_approve(rr_id: str) -> str:
    """通过退款申请：按申请金额走 Stripe 退款并邮件通知买家。
    高危：金额超过 10000 分（100 美元）请先与用户确认。"""
    return _api("POST", f"/v1/platform/refund-requests/{rr_id}/approve")


@mcp.tool()
def refund_reject(rr_id: str) -> str:
    """驳回退款申请并通知买家。"""
    return _api("POST", f"/v1/platform/refund-requests/{rr_id}/reject")


# ---------- 退货 RMA ----------
@mcp.tool()
def returns(status: str = "") -> str:
    """退货单列表。状态流转：requested -> approved -> received -> refunded。"""
    return _api("GET", "/v1/platform/returns", params={"status": status})


@mcp.tool()
def return_approve(return_id: str, address_json: str = "",
                   amount_cents: int = 0, restock: bool = True,
                   note: str = "") -> str:
    """同意退货申请。address_json 为 JSON 格式退货地址（可选）；
    amount_cents=0 按全额；restock 表示收货后是否回补库存。"""
    body = {"return_address": json.loads(address_json) if address_json else {},
            "refund_amount_cents": amount_cents or None,
            "restock": restock, "note": note}
    return _api("POST", f"/v1/platform/returns/{return_id}/approve", json=body)


@mcp.tool()
def return_reject(return_id: str, note: str = "") -> str:
    """拒绝退货申请。"""
    return _api("POST", f"/v1/platform/returns/{return_id}/reject",
                json={"note": note})


@mcp.tool()
def return_receive(return_id: str) -> str:
    """仓库确认收到退货（自动回补库存）。必须在退款前执行。"""
    return _api("POST", f"/v1/platform/returns/{return_id}/receive")


@mcp.tool()
def return_refund(return_id: str) -> str:
    """收货确认后执行退款，完成退货闭环。"""
    return _api("POST", f"/v1/platform/returns/{return_id}/refund")


# ---------- 商品与分类 ----------
@mcp.tool()
def products() -> str:
    """商品列表（含低库存阈值）。"""
    return _api("GET", "/v1/platform/products")


@mcp.tool()
def product_get(product_id: str) -> str:
    """单个商品详情。"""
    return _api("GET", f"/v1/platform/products/{product_id}")


@mcp.tool()
def country_lang(countries_json: str = "") -> str:
    """国家/语言匹配表：目标国家 → 多语言文案应使用的语种。
    不带参数返回全部映射；传国家 ISO 二字码列表
    （如 '["JP","FR","DE"]'）返回对应建议语种，未收录国家建议用英文。
    上品时按此生成 names/descriptions。"""
    if countries_json:
        codes = [str(c).strip().upper() for c in json.loads(countries_json)]
        return json.dumps({c: country_langs.get(c, "en") for c in codes},
                          ensure_ascii=False)
    return json.dumps(country_langs, ensure_ascii=False)


@mcp.tool()
def product_create(name: str, price_cents: int, stock: int = 0,
                   description: str = "", image_url: str = "",
                   currency: str = "USD", weight_g: int = 0,
                   category_id: str = "", zone_id: str = "",
                   option_names_json: str = "",
                   payment_provider: str = "stripe",
                   waffo_product_id: str = "", active: bool = True,
                   names_json: str = "", descriptions_json: str = "",
                   countries_json: str = "") -> str:
    """创建单个商品（上品）。
    option_names_json 为规格维度 JSON 数组（如 '["Color","Size"]'），
    有规格的商品请再调 variant_create 添加 SKU；
    names_json / descriptions_json 为多语言文案，形如
    '{"ja": "无线充电器", "fr": "Chargeur sans fil"}'，缺失语种自动回落英文；
    countries_json 为目标国家 ISO 二字码列表（如 '["JP","FR"]'）：
    上品按国家/语言匹配——JP→ja、FR→fr、DE→de，工具会校验
    names/descriptions 是否覆盖目标国家语种，缺失时在返回附 lang_warnings；
    完整映射用 country_lang 工具查询；
    payment_provider：stripe=实体商品 / waffo=数字商品。"""
    body = {
        "name": name, "price_cents": price_cents, "stock": stock,
        "description": description, "image_url": image_url,
        "currency": currency or "USD", "weight_g": weight_g,
        "category_id": category_id, "zone_id": zone_id or None,
        "option_names": json.loads(option_names_json)
        if option_names_json else [],
        "payment_provider": payment_provider,
        "waffo_product_id": waffo_product_id, "active": active,
        "names": json.loads(names_json) if names_json else {},
        "descriptions": json.loads(descriptions_json)
        if descriptions_json else {},
    }
    resp = _api("POST", "/v1/platform/products", json=body)
    return _attach_warning(resp, wb_admin.missing_lang_hint(
        json.loads(countries_json) if countries_json else [],
        body["names"], body["descriptions"]))


@mcp.tool()
def products_batch_create(items_json: str) -> str:
    """批量创建商品（一次最多 100 条，逐条返回结果，失败项不影响其他项）。
    items_json 形如：
    {"items": [{"data": {"name": "A", "price_cents": 1999,
      "stock": 50, "weight_g": 200, "category_id": "...",
      "payment_provider": "stripe",
      "countries": ["JP", "FR"],
      "names": {"ja": "…", "fr": "…"},
      "descriptions": {"ja": "…", "fr": "…"}},
      "variants": [{"sku": "A-BK", "options": {"Color": "Black"},
        "price_cents": 1999, "stock": 30}]}]}
    data 里的 names/descriptions 为多语言文案（缺失语种自动回落英文）；
    data.countries 为目标国家 ISO 列表，按国家/语言匹配校验覆盖
    （JP→ja、FR→fr，完整映射用 country_lang 查询），
    缺失语种在对应结果附 lang_warnings；有规格的商品主档 stock 自动置 0，
    库存下沉到规格层；sku 租户内唯一，重复会整条失败并回滚。"""
    data = json.loads(items_json)
    resp = _api("POST", "/v1/platform/products/batch-create", json=data)
    warnings = []
    for item in data.get("items", []):
        d = item.get("data") or {}
        hint = wb_admin.missing_lang_hint(
            d.get("countries") or [], d.get("names") or {},
            d.get("descriptions") or {})
        if hint:
            warnings.append(f"{d.get('name', '?')}: {hint}")
    return _attach_warning(resp, "；".join(warnings))


@mcp.tool()
def product_update(product_id: str, patch_json: str) -> str:
    """局部更新商品字段（读-改-写，幂等）。patch_json 形如
    '{"stock": 50}' 或 '{"active": false, "price_cents": 1999}'；
    也可传 names/descriptions 更新多语言文案。"""
    patch = json.loads(patch_json)
    cur = wb_admin.api("GET", f"/v1/platform/products/{product_id}")
    payload = {k: cur.get(k) for k in (
        "name", "description", "price_cents", "currency", "stock",
        "weight_g", "option_names", "category_id", "zone_id", "active",
        "payment_provider", "waffo_product_id", "image_url",
        "names", "descriptions")}
    payload.update(patch)
    return _api("PUT", f"/v1/platform/products/{product_id}", json=payload)


@mcp.tool()
def variants(product_id: str) -> str:
    """商品规格（SKU）列表。"""
    return _api("GET", f"/v1/platform/products/{product_id}/variants")


@mcp.tool()
def variant_create(product_id: str, sku: str, options_json: str = "",
                   price_cents: int = 0, stock: int = 0,
                   weight_g: int = 0, image_url: str = "",
                   sort_order: int = 0, active: bool = True) -> str:
    """给商品添加规格（SKU）。options_json 为 JSON 对象，如
    '{"Color": "Black", "Size": "M"}'；price_cents/weight_g 为 0 时
    继承商品主档；sku 租户内唯一（重复会 409）。"""
    body = {
        "sku": sku,
        "options": json.loads(options_json) if options_json else {},
        "price_cents": price_cents, "stock": stock,
        "weight_g": weight_g, "image_url": image_url,
        "sort_order": sort_order, "active": active,
    }
    return _api("POST", f"/v1/platform/products/{product_id}/variants",
                json=body)


@mcp.tool()
def categories() -> str:
    """商品分类列表。"""
    return _api("GET", "/v1/platform/categories")


@mcp.tool()
def category_create(slug: str, name: str, description: str = "",
                    parent_id: str = "", sort_order: int = 0) -> str:
    """创建商品分类（slug 全局唯一，只支持两级）。"""
    return _api("POST", "/v1/platform/categories",
                json={"slug": slug, "name": name, "description": description,
                      "parent_id": parent_id, "sort_order": sort_order,
                      "active": True})


# ---------- 评价审核 ----------
@mcp.tool()
def reviews(status: str = "pending") -> str:
    """商品评价列表，默认只看待审核。"""
    return _api("GET", "/v1/platform/reviews", params={"status": status})


@mcp.tool()
def review_moderate(review_id: str, status: str, reply: str = "") -> str:
    """审核评价。status：published 发布 / rejected 拒绝 / pending 挂起；
    reply 为商家回复（可选）。"""
    return _api("POST", f"/v1/platform/reviews/{review_id}/moderate",
                json={"status": status, "reply": reply})


# ---------- 优惠券 ----------
@mcp.tool()
def coupons() -> str:
    """优惠券列表。"""
    return _api("GET", "/v1/platform/coupons")


@mcp.tool()
def coupon_create(code: str, kind: str = "percent", value: int = 0,
                  min_subtotal_cents: int = 0, max_uses: int = 0,
                  expires_at: str = "") -> str:
    """创建优惠券。kind：percent（1-100）或 fixed（分）；
    max_uses=0 不限次；expires_at 为 ISO 时间可省略。"""
    return _api("POST", "/v1/platform/coupons",
                json={"code": code, "kind": kind, "value": value,
                      "min_subtotal_cents": min_subtotal_cents,
                      "max_uses": max_uses,
                      "expires_at": expires_at or None, "active": True})


# ---------- 平台治理 ----------
@mcp.tool()
def tenants() -> str:
    """租户列表（全平台）。"""
    return _api("GET", "/v1/platform/tenants")


@mcp.tool()
def tenant_pause(tenant_id: str, reason: str = "paused by workbuddy") -> str:
    """暂停租户。高危：执行前必须向用户复述对象与理由并确认。"""
    return _api("POST", f"/v1/platform/tenants/{tenant_id}/pause",
                json={"reason": reason})


@mcp.tool()
def tenant_resume(tenant_id: str) -> str:
    """恢复已暂停的租户。"""
    return _api("POST", f"/v1/platform/tenants/{tenant_id}/resume")


@mcp.tool()
def tenant_plan(tenant_id: str, plan: str) -> str:
    """修改租户套餐。"""
    return _api("PUT", f"/v1/platform/tenants/{tenant_id}/plan",
                json={"plan": plan})


@mcp.tool()
def users() -> str:
    """全平台用户列表。"""
    return _api("GET", "/v1/platform/users")


@mcp.tool()
def user_disable(user_id: str) -> str:
    """禁用用户（登录与 API 全拒绝）。高危：执行前必须与用户确认。"""
    return _api("POST", f"/v1/platform/users/{user_id}/disable")


@mcp.tool()
def user_enable(user_id: str) -> str:
    """启用已禁用的用户。"""
    return _api("POST", f"/v1/platform/users/{user_id}/enable")


@mcp.tool()
def runs(limit: int = 50) -> str:
    """跨租户运行审计记录。"""
    return _api("GET", "/v1/platform/runs", params={"limit": limit})


@mcp.tool()
def incidents(limit: int = 50) -> str:
    """跨租户风控事件列表。"""
    return _api("GET", "/v1/platform/incidents", params={"limit": limit})


@mcp.tool()
def model_policy(tenant_id: str) -> str:
    """查看租户模型策略（可用模型白名单与月度 token 配额）。"""
    return _api("GET", "/v1/platform/model-policy",
                params={"tenant_id": tenant_id})


@mcp.tool()
def gateway_status() -> str:
    """模型网关（new-api）状态。"""
    return _api("GET", "/v1/platform/gateway-status")


# ========== 全项目视角：运营分析 / 基础设施 / 代码库 ==========

def _ssh(cmd: str, timeout: int = 60) -> dict:
    """只读 SSH 诊断（sshpass）；未配置凭证时返回结构化错误。"""
    pw = os.environ.get("WB_SSH_PASS", "")
    host = os.environ.get("WB_SSH_HOST", "root@45.207.195.102")
    sshpass = os.environ.get("WB_SSHPASS_BIN", "/opt/homebrew/bin/sshpass")
    if not pw:
        return {"ok": False, "error": "WB_SSH_PASS not configured in .env"}
    try:
        r = subprocess.run(
            [sshpass, "-p", pw, "ssh", "-o", "StrictHostKeyChecking=no",
             "-o", "ConnectTimeout=10", host, cmd],
            capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"ssh timeout after {timeout}s"}
    except FileNotFoundError:
        return {"ok": False, "error": f"sshpass not found: {sshpass}"}
    return {"ok": r.returncode == 0, "stdout": r.stdout,
            "stderr": (r.stderr or "")[-500:]}


@mcp.tool()
def business_report() -> str:
    """业务深度分析（运营视角）：订单状态分布、GMV 趋势、退款率、
    退货率、评价分布、低库存占比、优惠券使用情况。
    用于评估商城健康度并向研发提出体验/性能优化建议。"""
    try:
        ov = wb_admin.api("GET", "/v1/platform/overview")
        orders = wb_admin.api("GET", "/v1/platform/orders").get("orders", [])
        rrs = wb_admin.api("GET", "/v1/platform/refund-requests",
                           params={"status": ""}).get("refund_requests", [])
        rets = wb_admin.api("GET", "/v1/platform/returns",
                            params={"status": ""}).get("returns", [])
        reviews = wb_admin.api("GET", "/v1/platform/reviews",
                               params={"status": ""}).get("reviews", [])
        prods = wb_admin.api("GET", "/v1/platform/products")
        coupons = wb_admin.api("GET", "/v1/platform/coupons").get("coupons", [])
        try:
            inv = wb_admin.api("GET", "/v1/platform/inventory")
        except Exception:
            inv = {"items": [], "sku_count": 0, "low_stock_count": 0}
    except SystemExit as e:
        return str(e.code) if isinstance(e.code, str) else str(e.code)

    status_dist: dict = {}
    gmv_by_day: dict = {}
    paid_statuses = {"paid", "shipped", "delivered"}
    for o in orders:
        if o.get("is_test"):
            continue
        status_dist[o["status"]] = status_dist.get(o["status"], 0) + 1
        day = (o.get("created_at") or "")[:10]
        # GMV 只计已支付履约态，排除 cancelled / unpaid 测试单污染
        if day and o.get("status") in paid_statuses:
            c, g = gmv_by_day.get(day, (0, 0))
            gmv_by_day[day] = (c + 1, g + int(o.get("total_cents") or 0))
    paid_cnt = sum(v for k, v in status_dist.items()
                   if k in paid_statuses)
    refund_cnt = status_dist.get("refunded", 0)
    products_list = prods.get("products", [])
    threshold = prods.get("low_stock_threshold", 5)
    rating_dist: dict = {}
    for r in reviews:
        rating_dist[str(r["rating"])] = rating_dist.get(str(r["rating"]), 0) + 1
    sku_items = [i for i in (inv.get("items") or []) if i.get("level") == "sku"]
    result = {
        "overview": ov,
        "order_status_distribution": status_dist,
        "refund_rate": round(refund_cnt / paid_cnt, 3) if paid_cnt else 0,
        "return_requests_total": len(rets),
        "refund_requests_total": len(rrs),
        "review_count": len(reviews),
        "rating_distribution": rating_dist,
        "avg_rating": (round(sum(int(k) * v for k, v in rating_dist.items())
                             / len(reviews), 2) if reviews else None),
        "product_total": len(products_list),
        "low_stock_count": sum(1 for p in products_list
                               if p.get("active")
                               and p.get("stock", 0) <= threshold),
        "sku_total": inv.get("sku_count", len(sku_items)),
        "sku_low_stock_count": inv.get("low_stock_count", 0),
        "sku_inventory_sample": [
            {"sku": i.get("sku"), "stock": i.get("stock"),
             "price_cents": i.get("price_cents"),
             "low_stock": i.get("low_stock")}
            for i in sku_items[:20]
        ],
        "inactive_products": sum(1 for p in products_list
                                 if not p.get("active")),
        "coupons": [{"code": c["code"], "used": c["used_count"],
                     "max_uses": c["max_uses"], "active": c["active"]}
                    for c in coupons],
        "orders_by_day_recent": {d: {"orders": c, "gmv_cents": g}
                                 for d, (c, g) in
                                 sorted(gmv_by_day.items())[-14:]},
    }
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def infra_health() -> str:
    """服务器基础设施诊断（只读）：容器运行状态与退出异常、磁盘、
    内存、负载、API 本地响应耗时。需要 .env 配置 WB_SSH_PASS。"""
    checks = {
        "containers": "docker ps -a --format '{{.Names}}|{{.Status}}'",
        "disk": "df -h / | tail -1",
        "memory": "free -m | head -2",
        "load": "uptime",
        "api_latency": ("curl -s -o /dev/null -w '%{time_total}' "
                        "http://localhost:8000/docs"),
    }
    out: dict = {}
    for name, cmd in checks.items():
        r = _ssh(cmd, timeout=30)
        if not r["ok"]:
            out = r
            break
        out[name] = r["stdout"].strip()
    if out.get("ok") is False:
        return json.dumps(out, ensure_ascii=False)
    # 结构化异常容器：Exited 非 0 视为异常退出
    exited = [line for line in out.get("containers", "").splitlines()
              if "Exited" in line]
    abnormal = [l for l in exited if not re.search(r"Exited \(0\)", l)]
    out["exited_containers"] = exited
    out["abnormal_exits"] = abnormal
    out["ok"] = True
    return json.dumps(out, ensure_ascii=False)


@mcp.tool()
def app_errors(hours: int = 24, limit: int = 20) -> str:
    """最近 N 小时 api/worker 容器日志中的 ERROR/CRITICAL 统计与样本。
    用于发现线上稳定性问题并给研发提 bug 优化建议。"""
    cmd = (
        f"docker logs map-api-1 --since {hours}h 2>&1 | "
        f"grep -E 'ERROR|CRITICAL|Traceback' | tail -n {limit}; "
        f"echo '===COUNT==='; "
        f"docker logs map-api-1 --since {hours}h 2>&1 | "
        f"grep -cE 'ERROR|CRITICAL'; "
        f"docker logs map-worker-1 --since {hours}h 2>&1 | "
        f"grep -cE 'ERROR|CRITICAL'; true")
    r = _ssh(cmd, timeout=60)
    if not r["ok"]:
        return json.dumps(r, ensure_ascii=False)
    parts = r["stdout"].split("===COUNT===")
    samples = parts[0].strip() if parts else ""
    counts = (parts[1].strip().splitlines() if len(parts) > 1 else [])
    return json.dumps({
        "ok": True, "window_hours": hours,
        "api_error_count": int(counts[0]) if counts and counts[0].isdigit()
        else None,
        "worker_error_count": int(counts[1]) if len(counts) > 1
        and counts[1].isdigit() else None,
        "samples": samples[-3000:]}, ensure_ascii=False)


_DB_STATS_SCRIPT = """
import asyncio, json
async def main():
    from sqlalchemy import text
    from app.infra import db as db_mod
    tables = ["users", "tenants", "tenant_members", "orders", "order_items",
              "products", "product_variants", "shop_categories", "runs",
              "usage_records", "tracking_events", "product_reviews",
              "return_requests", "refund_requests", "shop_coupons",
              "risk_incidents", "billing_accounts", "agent_memory"]
    out = {}
    async with db_mod.session_factory() as db:
        for t in tables:
            try:
                out[t] = (await db.execute(
                    text(f"select count(*) from {t}"))).scalar()
            except Exception as e:
                out[t] = f"err:{type(e).__name__}"
    print(json.dumps(out))
asyncio.run(main())
"""


@mcp.tool()
def db_stats() -> str:
    """核心数据表行数统计（在服务器 api 容器内只读查询）：
    用户/租户/订单/商品/运行/埋点/风控等，用于评估数据规模与增长。"""
    cmd = "docker exec -i map-api-1 python << 'WBDBEOF'\n" \
          + _DB_STATS_SCRIPT + "\nWBDBEOF"
    r = _ssh(cmd, timeout=90)
    if not r["ok"]:
        return json.dumps(r, ensure_ascii=False)
    for line in r["stdout"].splitlines():
        line = line.strip()
        if line.startswith("{"):
            return json.dumps({"ok": True,
                               "tables": json.loads(line)},
                              ensure_ascii=False)
    return json.dumps({"ok": False, "error": "no stats output",
                       "raw": r["stdout"][-1000:]}, ensure_ascii=False)


@mcp.tool()
def repo_structure() -> str:
    """本地代码库结构扫描：各路由文件的 API 端点数、数据模型数、
    数据库迁移数、测试文件数、前端应用。用于结合运营数据定位
    需要研发关注的模块。"""
    root = Path(__file__).resolve().parents[1]
    api_dir = root / "app" / "api"
    endpoints: dict = {}
    if api_dir.exists():
        for f in sorted(api_dir.glob("routes_*.py")):
            n = len(re.findall(r"@router\.(?:get|post|put|delete|patch)",
                               f.read_text(encoding="utf-8")))
            endpoints[f.name] = n
    models_text = (root / "app" / "domain" / "models.py").read_text(
        encoding="utf-8") if (root / "app" / "domain" /
                              "models.py").exists() else ""
    migrations = len(list((root / "alembic" / "versions").glob("*.py"))) \
        if (root / "alembic" / "versions").exists() else 0
    tests = len(list((root / "tests").glob("test_*.py"))) \
        if (root / "tests").exists() else 0
    frontend_apps = [p.name for p in (root / "frontend" / "apps").iterdir()
                     if p.is_dir()] if (root / "frontend" /
                                        "apps").exists() else []
    return json.dumps({
        "ok": True,
        "api_endpoints_by_file": endpoints,
        "api_endpoint_total": sum(endpoints.values()),
        "data_models": len(re.findall(r"^class \w+\(Base\)",
                                      models_text, re.M)),
        "alembic_migrations": migrations,
        "test_files": tests,
        "frontend_apps": frontend_apps,
    }, ensure_ascii=False)


# ---------- 前端诊断（运营视角 → 研发优化建议） ----------

_FRONTEND_EXTS = {".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".vue"}
_STATIC_PAGES = ["shopfront", "site", "admin", "desktop",
                 "pricing", "privacy", "terms"]


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _count_lines(p: Path) -> int:
    try:
        return len(p.read_text(encoding="utf-8",
                               errors="ignore").splitlines())
    except OSError:
        return 0


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _analyze_frontend_app(app_dir: Path) -> dict:
    """单个前端 app 的页面/组件/路由/代码行数分析。"""
    if not app_dir.exists():
        return {"exists": False}
    src = app_dir / "src"
    files = [f for f in src.rglob("*")
             if f.is_file() and f.suffix in _FRONTEND_EXTS] \
        if src.exists() else []
    loc_by_ext: dict = {}
    loc_total = 0
    top: list = []
    for f in files:
        n = _count_lines(f)
        loc_total += n
        loc_by_ext[f.suffix] = loc_by_ext.get(f.suffix, 0) + n
        top.append((n, str(f.relative_to(app_dir))))
    top.sort(key=lambda x: -x[0])
    pages_dir, comp_dir = src / "pages", src / "components"
    app_text = _read_text(src / "App.tsx")
    pkg = {}
    try:
        pkg = json.loads(_read_text(app_dir / "package.json") or "{}")
    except json.JSONDecodeError:
        pass
    return {
        "exists": True,
        "pages": len(list(pages_dir.glob("*.tsx"))) if pages_dir.exists()
        else 0,
        "components": len(list(comp_dir.glob("*.tsx")))
        if comp_dir.exists() else 0,
        "routes": len(re.findall(r"path=[\"'][^\"']+[\"']", app_text)),
        "source_files": len(files),
        "loc_total": loc_total,
        "loc_by_ext": loc_by_ext,
        "largest_files": [{"file": p, "lines": n} for n, p in top[:5]],
        "deps": len(pkg.get("dependencies", {})),
        "dev_deps": len(pkg.get("devDependencies", {})),
    }


@mcp.tool()
def frontend_structure() -> str:
    """前端代码结构分析：client/console 两个 app 的页面数、组件数、
    路由数、代码行数分布与最大文件 Top5，以及 shared 包规模。
    用于评估前端模块复杂度与拆分/重构需求。"""
    root = _repo_root()
    apps_dir = root / "frontend" / "apps"
    result: dict = {"ok": True, "apps": {}}
    for name in ("client", "console"):
        result["apps"][name] = _analyze_frontend_app(apps_dir / name)
    shared_src = root / "frontend" / "packages" / "shared" / "src"
    if shared_src.exists():
        shared_files = [f for f in shared_src.rglob("*")
                        if f.is_file() and f.suffix in (".ts", ".tsx")]
        result["shared"] = {
            "files": len(shared_files),
            "loc_total": sum(_count_lines(f) for f in shared_files),
        }
    else:
        result["shared"] = {"files": 0, "loc_total": 0}
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def static_assets() -> str:
    """静态资源分析：app/static 下 JS/CSS 文件大小、总量、大文件清单；
    检查指纹化状态（哈希副本仅在 Docker 构建期生成，本地无哈希副本属正常，
    通过 scripts/fingerprint_static.sh 在 CI 镜像构建时执行）。"""
    static_dir = _repo_root() / "app" / "static"
    if not static_dir.exists():
        return json.dumps({"ok": False,
                           "error": "app/static not found"},
                          ensure_ascii=False)
    assets = []
    for f in static_dir.rglob("*"):
        if f.is_file() and f.suffix in (".js", ".css"):
            assets.append((f.stat().st_size, str(f.relative_to(static_dir))))
    hashed = [p for _, p in assets
              if re.search(r"\.[0-9a-f]{8}\.[a-z]+$", p)]
    total = sum(s for s, _ in assets)
    large = [{"file": p, "kb": round(s / 1024, 1)}
             for s, p in sorted(assets, reverse=True) if s > 100 * 1024]
    return json.dumps({
        "ok": True,
        "file_count": len(assets),
        "total_kb": round(total / 1024, 1),
        "hashed_files": len(hashed),
        "unhashed_files": len(assets) - len(hashed),
        "fingerprint_note": "仓库保留原始文件名，哈希副本由 Docker 构建期 "
                            "scripts/fingerprint_static.sh 生成；本地无哈希"
                            "副本属正常，若服务器上也无哈希副本才是问题",
        "large_files_over_100kb": large[:10],
    }, ensure_ascii=False)


@mcp.tool()
def deps_health() -> str:
    """前端依赖健康度：各 workspace（client/console/shared/root）的
    dependencies/devDependencies 数量、lockfile 状态、node 版本要求；
    并启发式检测 app 中声明但 src 内无 import 的冗余依赖。"""
    root = _repo_root() / "frontend"
    if not root.exists():
        return json.dumps({"ok": False, "error": "frontend/ not found"},
                          ensure_ascii=False)
    workspaces: dict = {}
    for pkg_path in [root / "package.json",
                     root / "packages" / "shared" / "package.json",
                     root / "apps" / "client" / "package.json",
                     root / "apps" / "console" / "package.json"]:
        try:
            pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        name = str(pkg_path.relative_to(root))
        deps = pkg.get("dependencies", {})
        entry: dict = {
            "deps": len(deps),
            "dev_deps": len(pkg.get("devDependencies", {})),
            "dep_names": sorted(deps),
        }
        # 冗余检测：仅对 app 生效（shared 是库，被上游 import）
        src_dir = pkg_path.parent / "src"
        if deps and src_dir.exists():
            src_text = "\n".join(
                _read_text(f) for f in src_dir.rglob("*")
                if f.is_file() and f.suffix in (".ts", ".tsx"))
            entry["unused_suspects"] = sorted(
                d for d in deps
                if d not in src_text
                and d.replace("-", "") not in src_text.replace("-", ""))
        workspaces[name] = entry
    lock = root / "package-lock.json"
    locked_pkgs = 0
    if lock.exists():
        try:
            locked_pkgs = len(json.loads(
                lock.read_text(encoding="utf-8")).get("packages", {}))
        except (OSError, json.JSONDecodeError):
            pass
    engines = {}
    try:
        engines = json.loads((root / "package.json").read_text(
            encoding="utf-8")).get("engines", {})
    except (OSError, json.JSONDecodeError):
        pass
    return json.dumps({
        "ok": True,
        "workspaces": workspaces,
        "lockfile_exists": lock.exists(),
        "locked_packages": locked_pkgs,
        "engines": engines,
        "note": "未联网校验版本新旧；unused_suspects 为启发式结果，"
                "css 类依赖（tailwind 等）可能误报，需人工确认",
    }, ensure_ascii=False)


@mcp.tool()
def ui_consistency() -> str:
    """界面一致性检查：静态页面（shopfront/site/admin/desktop 等）的
    国际化覆盖度（t() 使用 key 与 zh-CN 字典比对缺失项）、viewport/
    响应式断点使用情况、语种文件数量。"""
    static_dir = _repo_root() / "app" / "static"
    if not static_dir.exists():
        return json.dumps({"ok": False,
                           "error": "app/static not found"},
                          ensure_ascii=False)
    pages: dict = {}
    all_used_keys: set = set()
    breakpoints: dict = {}
    # 只认点分格式 key（如 nav.home）；排除 setTxt('elemId', ...) 之类
    # 的元素 ID 参数（camelCase）造成的误报
    _key_re = r"t\(['\"]([\w]+(?:\.[\w]+)+)['\"]"
    for name in _STATIC_PAGES:
        html = static_dir / name / "index.html"
        if not html.exists():
            continue
        text = _read_text(html)
        keys = set(re.findall(_key_re, text))
        all_used_keys |= keys
        bps = re.findall(r"@media\s*\(max-width:\s*(\d+)px", text)
        for b in bps:
            breakpoints[b] = breakpoints.get(b, 0) + 1
        pages[name] = {
            "viewport_meta": bool(re.search(
                r'<meta[^>]+name=["\']viewport', text)),
            "i18n_key_usages": len(keys),
            "media_queries": len(bps),
        }
    # CSS 中的断点
    for css in (static_dir / "css").glob("*.css"):
        for b in re.findall(r"@media\s*\(max-width:\s*(\d+)px",
                            _read_text(css)):
            breakpoints[b] = breakpoints.get(b, 0) + 1
    # 基线字典：内置 EN（i18n.js）+ zh-CN locale 的 key 并集
    i18n_js = _read_text(static_dir / "js" / "i18n.js")
    zh = _read_text(static_dir / "js" / "locales" / "zh-CN.js")
    _dict_re = r"['\"]([\w]+(?:\.[\w]+)+)['\"]\s*:"
    dict_keys = set(re.findall(_dict_re, i18n_js)) \
        | set(re.findall(_dict_re, zh))
    locales = sorted(f.stem for f in
                     (static_dir / "js" / "locales").glob("*.js")) \
        if (static_dir / "js" / "locales").exists() else []
    missing = sorted(all_used_keys - dict_keys) if dict_keys else []
    return json.dumps({
        "ok": True,
        "pages": pages,
        "locales_available": locales,
        "locale_count": len(locales),
        "i18n_dict_keys": len(dict_keys),
        "i18n_used_keys": len(all_used_keys),
        "i18n_missing_keys": missing[:30],
        "i18n_missing_total": len(missing),
        "breakpoints_px": breakpoints,
        "breakpoint_variety": len(breakpoints),
    }, ensure_ascii=False)


@mcp.tool()
def build_artifacts() -> str:
    """构建产物检查：frontend/apps/*/dist 是否存在及各资源体积
    （>500KB 视为 chunk 过大需拆分）；dist 不存在时提示未构建，
    并附线上实际产物（app/static js/css）的体积统计。"""
    root = _repo_root()
    dists: dict = {}
    for app in ("client", "console"):
        dist = root / "frontend" / "apps" / app / "dist"
        if not dist.exists():
            dists[app] = {"built": False}
            continue
        assets = [(f.stat().st_size, str(f.relative_to(dist)))
                  for f in dist.rglob("*") if f.is_file()
                  and f.suffix in (".js", ".css", ".html")]
        oversized = [{"file": p, "kb": round(s / 1024, 1)}
                     for s, p in assets if s > 500 * 1024]
        dists[app] = {
            "built": True,
            "asset_count": len(assets),
            "total_kb": round(sum(s for s, _ in assets) / 1024, 1),
            "largest": [{"file": p, "kb": round(s / 1024, 1)}
                        for s, p in sorted(assets, reverse=True)[:5]],
            "oversized_over_500kb": oversized,
        }
    # 线上实际产物体积（app/static）
    static_dir = root / "app" / "static"
    served: list = []
    if static_dir.exists():
        for f in static_dir.rglob("*"):
            if f.is_file() and f.suffix in (".js", ".css"):
                served.append((f.stat().st_size,
                               str(f.relative_to(static_dir))))
    return json.dumps({
        "ok": True,
        "dists": dists,
        "served_from_static": {
            "file_count": len(served),
            "total_kb": round(sum(s for s, _ in served) / 1024, 1),
            "largest": [{"file": p, "kb": round(s / 1024, 1)}
                        for s, p in sorted(served, reverse=True)[:5]],
        },
        "note": "dist 未构建时无法评估 chunk 拆分，可先在 frontend/ "
                "执行 npm run build 再运行本工具",
    }, ensure_ascii=False)


@mcp.tool()
def frontend_report() -> str:
    """前端界面优化综合诊断（运营视角 → 研发建议输入）：
    一次聚合代码结构、静态资源、依赖健康、界面一致性、构建产物五面。
    已纳入 optimization_report 的 frontend section。"""
    report: dict = {"ok": True}
    for name, fn in (("structure", frontend_structure),
                     ("static_assets", static_assets),
                     ("deps", deps_health),
                     ("ui_consistency", ui_consistency),
                     ("build_artifacts", build_artifacts)):
        try:
            report[name] = json.loads(fn())
        except Exception as e:  # noqa: BLE001
            report[name] = {"ok": False, "error": str(e)}
    return json.dumps(report, ensure_ascii=False)


@mcp.tool()
def optimization_report() -> str:
    """全项目综合报告（运营者视角 → 研发建议的输入材料）：
    一次性聚合平台总览、业务分析、基础设施诊断、错误日志、
    数据规模、代码库结构。基于该报告可输出具体的项目优化建议。"""
    report: dict = {}
    try:
        report["overview"] = wb_admin.api("GET", "/v1/platform/overview")
        report["incidents_recent"] = wb_admin.api(
            "GET", "/v1/platform/incidents", params={"limit": 20})
    except SystemExit as e:
        report["api_error"] = str(e.code)
    for name, fn in (("business", business_report),
                     ("infra", infra_health),
                     ("errors", lambda: app_errors(24, 10)),
                     ("db", db_stats),
                     ("repo", repo_structure),
                     ("frontend", frontend_report)):
        try:
            report[name] = json.loads(fn())
        except Exception as e:  # noqa: BLE001
            report[name] = {"ok": False, "error": str(e)}
    return json.dumps(report, ensure_ascii=False)


# ---------- GitHub issue 闭环（诊断发现 → 提 issue 给研发） ----------

_GH_REPO = os.environ.get("WB_GITHUB_REPO", "QiShengZhao/MAP")


def _gh(args: list, timeout: int = 60) -> dict:
    """调用本机 gh CLI（已登录 QiShengZhao 账号）。"""
    try:
        r = subprocess.run(["gh", *args], capture_output=True,
                           text=True, timeout=timeout)
    except FileNotFoundError:
        return {"ok": False,
                "error": "gh CLI 未安装（brew install gh && gh auth login）"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"gh 命令超时({timeout}s)"}
    if r.returncode != 0:
        return {"ok": False,
                "error": (r.stderr or r.stdout).strip()[-500:]}
    return {"ok": True, "stdout": r.stdout}


def _issue_quality_check(body: str) -> dict:
    """评估 issue 正文是否“详细且建设性”。建设性 = 有建议小节且含
    具体可执行动作（编号/列表/参考案例）；详细 = 长度足够且有现象/定位。
    验证方式作为建议项，不作为硬阻断。"""
    b = body.strip()
    length = len(b)
    sec_finding = any(k in b for k in ("发现", "现象", "问题", "现状",
                                       "运营发现"))
    sec_location = any(k in b for k in ("定位", "位置", "复现", "路径",
                                        "文件"))
    sec_suggestion = any(k in b for k in ("建议", "改进", "优化", "方案",
                                          "修改"))
    sec_verify = any(k in b for k in ("验证", "验收", "确认"))
    numbered = len(re.findall(r"(?:^|\n)\s*\d+[.、)]", b))
    bullets = len(re.findall(r"(?:^|\n)\s*[-*]\s+\S", b))
    actionable = numbered + bullets
    ref_example = any(k in b for k in ("参考", "例如", "比如", "示例",
                                       "类似"))
    missing = []
    if length < 120:
        missing.append("正文过短（<120字）：请补充现象描述与数据证据")
    if not sec_suggestion:
        missing.append("缺『建议/优化/方案』小节：issue 必须给出建设性修改建议")
    elif actionable == 0 and not ref_example:
        missing.append("建议需具体可执行：用编号步骤或要点列表，可附参考案例")
    if not sec_verify:
        missing.append("建议补『验证方式』，便于研发确认修复生效（非阻断）")
    constructive = sec_suggestion and (actionable >= 1 or ref_example)
    detailed = length >= 120
    return {
        "pass": constructive and detailed,
        "length": length,
        "sections": {"finding": sec_finding, "location": sec_location,
                     "suggestion": sec_suggestion, "verify": sec_verify},
        "actionable_items": actionable,
        "has_reference_example": ref_example,
        "missing": missing,
    }


@mcp.tool()
def build_issue_body(finding: str, suggestions: str,
                     location: str = "", priority: str = "",
                     verification: str = "", evidence: str = "") -> str:
    """按标准模板生成详细、建设性的 issue 正文（Markdown），可直接传给
    github_file_issue。suggestions 必填：多条建议用换行分隔，自动编号；
    每条应是具体可执行的动作（改哪里/怎么改/参考什么）。"""
    if not finding.strip():
        return json.dumps({"ok": False,
                           "error": "finding（运营发现/现象）不能为空"},
                          ensure_ascii=False)
    items = [s.strip(" -、\t.") for s in suggestions.splitlines()
             if s.strip()]
    if not items:
        return json.dumps({"ok": False,
                           "error": "suggestions 不能为空：issue 必须给出"
                                    "建设性修改建议（每条具体可执行）"},
                          ensure_ascii=False)
    head = "[" + priority.strip() + "] " if priority.strip() else ""
    lines = ["## 运营发现", finding.strip(), ""]
    if evidence.strip():
        lines += ["**数据证据：**", evidence.strip(), ""]
    if location.strip():
        lines += ["## 问题定位", location.strip(), ""]
    lines.append("## 给研发的建议"
                 + (f"（{priority.strip()}）" if priority.strip() else ""))
    lines += [f"{i}. {it}" for i, it in enumerate(items, 1)]
    lines.append("")
    if verification.strip():
        lines += ["## 验证方式", verification.strip(), ""]
    lines += ["---",
              "> 由 WorkBuddy 通过 MCP 诊断工具自动生成"]
    body = "\n".join(lines)
    q = _issue_quality_check(body)
    return json.dumps({"ok": True, "body": body,
                       "title_hint": head + finding.strip().split("\n")[0][:50],
                       "quality": q}, ensure_ascii=False)


@mcp.tool()
def github_list_issues(state: str = "open", limit: int = 30) -> str:
    """列出项目仓库已有 issue（提新 issue 前必查，避免重复提交）。
    state 可选 open/closed/all。"""
    r = _gh(["issue", "list", "--repo", _GH_REPO, "--state", state,
             "--limit", str(limit), "--json",
             "number,title,labels,state,url"])
    if not r["ok"]:
        return json.dumps(r, ensure_ascii=False)
    try:
        issues = json.loads(r["stdout"])
    except json.JSONDecodeError:
        return json.dumps({"ok": False, "error": "解析失败",
                           "raw": r["stdout"][:300]}, ensure_ascii=False)
    return json.dumps({
        "ok": True, "repo": _GH_REPO, "count": len(issues),
        "issues": [{"number": i["number"], "title": i["title"],
                    "state": i["state"], "url": i["url"],
                    "labels": [l["name"] for l in i.get("labels", [])]}
                   for i in issues]}, ensure_ascii=False)


@mcp.tool()
def github_file_issue(title: str, body: str, labels: str = "",
                      dry_run: bool = True, force: bool = False) -> str:
    """将诊断发现提为 GitHub issue（给研发的优化建议反馈闭环）。
    body 必须“详细且建设性”：含现象/定位 + 具体可执行的修改建议（推荐用
    build_issue_body 生成）。内置质量检查：dry_run 时返回 quality 评估；
    真实提交时若未达标会拒绝（除非 force=true）。默认 dry_run=True 仅预览，
    用户确认后再传 dry_run=False。labels 逗号分隔，仓库不存在的标签会失败。"""
    if not title.strip() or not body.strip():
        return json.dumps({"ok": False, "error": "title/body 不能为空"},
                          ensure_ascii=False)
    quality = _issue_quality_check(body)
    if dry_run:
        return json.dumps({
            "ok": True, "dry_run": True,
            "would_create": {"repo": _GH_REPO, "title": title,
                             "labels": labels,
                             "body_preview": body[:1200]},
            "quality": quality,
            "note": ("预览模式；确认 quality.pass=true 后以 dry_run=false 提交"
                     if quality["pass"] else
                     "正文未达标，请先按 missing 补全（或用 build_issue_body）"),
        }, ensure_ascii=False)
    if not quality["pass"] and not force:
        return json.dumps({
            "ok": False, "quality": quality,
            "error": "issue 缺详细/建设性建议，未提交。请补全后重试；"
                     "如确需原样提交传 force=true",
            "hint": "可调用 build_issue_body 自动生成达标正文",
        }, ensure_ascii=False)
    args = ["issue", "create", "--repo", _GH_REPO,
            "--title", title, "--body", body]
    if labels.strip():
        args += ["--label", labels.strip()]
    r = _gh(args)
    if not r["ok"]:
        return json.dumps(r, ensure_ascii=False)
    return json.dumps({"ok": True, "dry_run": False, "repo": _GH_REPO,
                       "issue_url": r["stdout"].strip(),
                       "quality": quality},
                      ensure_ascii=False)


# ---------- 前端视觉诊断（截图 + 页面质量审计） ----------

_PAGE_PATHS = {
    "shopfront": "/shopfront/",
    "site": "/site/",
    "admin": "/admin/",
    "desktop": "/desktop/",
    "pricing": "/pricing/",
    "privacy": "/privacy/",
    "terms": "/terms/",
}
_VIEWPORTS = {
    "desktop": {"width": 1440, "height": 900},
    "mobile": {"width": 390, "height": 844, "is_mobile": True,
               "has_touch": True},
}
_SHOT_DIR = Path(__file__).resolve().parent / "screenshots"


def _pw_run(pages_spec: list) -> dict:
    """用 Playwright(无头 Chromium) 逐个截图并采集页面指标。
    pages_spec: [(name, url, viewport_key, full_page), ...]"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"ok": False,
                "error": "playwright 未安装（uv run --with playwright）"}
    _SHOT_DIR.mkdir(exist_ok=True)
    shots: dict = {}
    try:
        with sync_playwright() as pw:
            # 优先系统 Chrome（免下载浏览器）；失败回退内置 Chromium
            try:
                browser = pw.chromium.launch(headless=True,
                                             channel="chrome")
            except Exception:  # noqa: BLE001
                browser = pw.chromium.launch(headless=True)
            for name, url, vp_key, full_page in pages_spec:
                vp = dict(_VIEWPORTS[vp_key])
                is_mobile = vp.pop("is_mobile", False)
                has_touch = vp.pop("has_touch", False)
                ctx = browser.new_context(
                    viewport=vp, is_mobile=is_mobile,
                    has_touch=has_touch,
                    device_scale_factor=2 if is_mobile else 1)
                page = ctx.new_page()
                console_errs: list = []
                page.on("console", lambda m, _e=console_errs:
                        _e.append(m.text[:200])
                        if m.type in ("error", "warning") else None)
                try:
                    resp = page.goto(url, wait_until="load", timeout=45000)
                    page.wait_for_timeout(1500)  # 等懒加载/字体
                    timing = page.evaluate(
                        "() => {const t=performance.timing;"
                        "return {ttfb_ms: t.responseStart-t.requestStart,"
                        " dom_ms: t.domContentLoadedEventEnd-t.navigationStart,"
                        " load_ms: t.loadEventEnd-t.navigationStart}}")
                    metrics = page.evaluate("""() => {
                        const imgs=[...document.images];
                        const mk=t=>t.trim().toLowerCase();
                        const ctas=[...document.querySelectorAll(
                            'a,button')].map(e=>mk(e.innerText||''))
                            .filter(s=>['buy','add to cart','shop now',
                            'checkout','立即','购买','加入','注册','免费',
                            'buy now','get started','sign up']
                            .some(k=>s.includes(k)));
                        return {
                          title: document.title,
                          h1: [...document.querySelectorAll('h1')]
                              .map(e=>mk(e.innerText)).slice(0,3),
                          images_total: imgs.length,
                          images_no_alt: imgs.filter(i=>!i.alt).length,
                          images_lazy: imgs.filter(i=>
                              i.loading==='lazy').length,
                          images_no_size: imgs.filter(i=>
                              !(i.getAttribute('width')||i.style.width))
                              .length,
                          buttons: [...document.querySelectorAll('button')]
                              .length,
                          cta_texts: [...new Set(ctas)].slice(0,8),
                          viewport_meta: !!document.querySelector(
                              'meta[name=viewport]'),
                          lang_attr: document.documentElement.lang||'',
                          text_len: document.body.innerText.length};
                    }""")
                    path = _SHOT_DIR / f"{name}_{vp_key}.png"
                    page.screenshot(path=str(path), full_page=full_page)
                    shots[name + "_" + vp_key] = {
                        "url": url, "status": resp.status if resp else None,
                        "screenshot": str(path),
                        "timing": timing, "metrics": metrics,
                        "console_issues": console_errs[:10],
                    }
                except Exception as e:  # noqa: BLE001
                    shots[name + "_" + vp_key] = {
                        "url": url, "error": str(e)[:300]}
                finally:
                    ctx.close()
            browser.close()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"浏览器启动失败: {e}"}
    return {"ok": True, "shots": shots}


def _resolve_page_url(page: str, url: str) -> tuple:
    base = wb_admin.BASE_URL.rstrip("/")
    if url:
        return page or "custom", url
    if page not in _PAGE_PATHS:
        raise KeyError(f"未知页面 {page}，可选: "
                       + ", ".join(_PAGE_PATHS) + "；或传 url")
    return page, base + _PAGE_PATHS[page]


@mcp.tool()
def page_screenshot(page: str = "shopfront", url: str = "",
                    viewport: str = "desktop", full_page: bool = True) -> str:
    """对线上页面截图（无头 Chromium），返回截图本地路径供视觉分析。
    page 可选 shopfront/site/admin/desktop/pricing/privacy/terms，
    或传任意 url。viewport: desktop(1440x900)/mobile(390x844)。
    拿到 screenshot 路径后应读取图片做视觉分析（外贸电商标准）。"""
    try:
        name, target = _resolve_page_url(page, url)
    except KeyError as e:
        return json.dumps({"ok": False, "error": str(e)},
                          ensure_ascii=False)
    if viewport not in _VIEWPORTS:
        return json.dumps({"ok": False,
                           "error": "viewport 只能 desktop/mobile"},
                          ensure_ascii=False)
    r = _pw_run([(name, target, viewport, full_page)])
    return json.dumps(r, ensure_ascii=False)


@mcp.tool()
def frontend_visual_audit(page: str = "shopfront", url: str = "") -> str:
    """前端视觉审计：对同一页面同时截桌面版+移动版全页图，并采集
    可量化质量指标（TTFB/加载耗时、无 alt 图片数、懒加载覆盖、
    CLS 风险图、CTA 文案、console 报错）。返回截图路径+指标，
    据此可按 SKILL.md 外贸前端标准输出视觉优化建议。"""
    try:
        name, target = _resolve_page_url(page, url)
    except KeyError as e:
        return json.dumps({"ok": False, "error": str(e)},
                          ensure_ascii=False)
    r = _pw_run([(name, target, "desktop", True),
                 (name, target, "mobile", True)])
    if r.get("ok"):
        r["audit_note"] = (
            "请读取两张截图做视觉对比（桌面/移动）；重点检查：首屏 Hero "
            "与 CTA、信任背书、移动端适配、图片质量、文案本地化")
    return json.dumps(r, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
