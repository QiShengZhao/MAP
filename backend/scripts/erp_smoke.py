"""ERP 全链路联调冒烟：真实 postgres/redis/minio + uvicorn。

链路:注册→登录→建分类→建商品(带规格维度)→加SKU→上传图片→库存入库→
补货建议→采购单→收货入库→刊登→造订单→打单批次→发货→统计。
"""
import asyncio
import random
import httpx

BASE = "http://127.0.0.1:8000"
rng = random.Random()
SUF = f"{rng.randint(1000, 9999)}"
EMAIL = f"erp_smoke_{SUF}@x.com"
PWD = "Str0ng!Passw0rd"
PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = ""):
    (PASS if cond else FAIL).append(name)
    print(f"{'✅' if cond else '❌'} {name} {detail}")


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=20) as c:
        # 1. 注册 + 登录
        r = await c.post("/v1/auth/register", json={"email": EMAIL, "password": PWD, "tenant_name": f"smoke{SUF}"})
        check("注册", r.status_code == 201, str(r.status_code))
        reg = r.json()
        tid = reg["tenant_id"]
        r = await c.post("/v1/auth/login", json={"email": EMAIL, "password": PWD})
        check("登录", r.status_code == 200)
        tok = r.json()["access_token"]
        H = {"Authorization": f"Bearer {tok}"}

        # 2. 建分类
        r = await c.post("/v1/platform/categories", headers=H, json={"slug": f"fast-{SUF}", "name": "紧固件"})
        if r.status_code != 200:
            r = await c.post("/v1/platform/categories", headers=H, json={"slug": f"fast-{SUF}2", "name": "紧固件2"})
        cat_id = r.json().get("category_id") or r.json().get("id", "")

        # 3. 新建商品(带规格维度)
        r = await c.post("/v1/erp/products", headers=H, json={
            "name": f"304 不锈钢 M6 螺丝 {SUF}", "price_cents": 850,
            "currency": "USD", "category_id": cat_id,
            "option_names": ["Color", "Size"],
            "purchase_price_cents": 220, "barcode": f"690{SUF}",
            "stock": 10, "safety_stock": 5})
        check("建商品", r.status_code == 200, str(r.status_code))
        pid = r.json()["id"]

        # 4. 加 SKU
        r = await c.post(f"/v1/erp/products/{pid}/variants", headers=H, json={
            "sku": f"M6-BLK-{SUF}", "options": {"Color": "Black", "Size": "M"},
            "price_cents": 900, "stock": 5, "safety_stock": 2})
        check("加SKU", r.status_code == 200)
        vid = r.json()["id"]

        # 5. 上传图片(真 MinIO)
        r = await c.post(f"/v1/erp/products/{pid}/images", headers=H,
                         files={"file": ("p.png", b"\x89PNG\r\n\x1a\nfake", "image/png")})
        check("上传图片→MinIO", r.status_code == 200, str(r.status_code))
        img_url = r.json()["url"]
        r = await c.get(img_url)
        check("图片回源读取", r.status_code == 200 and r.content.startswith(b"\x89PNG"))
        r = await c.post(f"/v1/erp/variants/{vid}/image", headers=H,
                         files={"file": ("v.png", b"\x89PNG\r\n\x1a\nfake", "image/png")})
        check("规格图上传", r.status_code == 200)

        # 6. 库存入库(默认仓自动创建)
        r = await c.post("/v1/erp/inventory/movement", headers=H, json={
            "product_id": pid, "qty": 20, "type": "in", "reason": "期初入库"})
        check("库存入库", r.status_code == 200)
        r = await c.get("/v1/erp/inventory", headers=H)
        row = next((i for i in r.json()["items"] if i["product_id"] == pid), None)
        check("多仓库存视图", row is not None and row["qty"] == 30, f"qty={row and row['qty']}")

        # 7. 补货建议(agent 无 key 降级规则)
        r = await c.get("/v1/erp/purchase/suggestions", headers=H)
        check("补货建议", r.status_code == 200 and "agent_note" in r.json())
        print(f"     🤖 {r.json()['agent_note'][:60]}...")

        # 8. 采购单 + 收货入库
        r = await c.post("/v1/erp/purchase/orders", headers=H, json={
            "items": [{"product_id": pid, "qty": 10}]})
        check("创建采购单", r.status_code == 200)
        po_id = r.json()["id"]
        r = await c.get(f"/v1/erp/purchase/orders/{po_id}", headers=H)
        check("采购单明细", r.status_code == 200 and len(r.json()["order"]["items"]) == 1)
        r = await c.post(f"/v1/erp/purchase/orders/{po_id}/receive", headers=H, json={})
        check("收货入库", r.status_code == 200 and r.json()["status"] == "received")
        r = await c.get(f"/v1/erp/products/{pid}", headers=H)
        check("收货后库存=40", r.json()["product"]["stock"] == 40, str(r.json()["product"]["stock"]))

        # 9. 刊登(agent 降级 → 商品名)
        r = await c.post("/v1/erp/listing/tasks", headers=H, json={
            "product_id": pid, "action": "publish", "lang": "en"})
        check("刊登上架", r.status_code == 200 and r.json()["status"] == "succeeded")
        check("刊登降级标题=商品名", r.json()["listing"]["title"] == f"304 不锈钢 M6 螺丝 {SUF}")

        # 10. 造 paid 订单(直接 SQL)并走打单发货
        import asyncpg
        conn = await asyncpg.connect("postgresql://agent_runtime:agent_runtime@localhost:15432/agent_platform")
        buyer_tid = tid  # 订单租户 = 商户租户（商品归属匹配，与单测一致）
        oid, order_no, uid, oi_id = (
            f"ord-{SUF}-001", f"SHOP-SMOKE-{SUF}",
            f"u-{SUF}", f"oi-{SUF}")
        await conn.execute(
            "INSERT INTO orders (id,tenant_id,user_id,order_no,status,is_test,currency,"
            "subtotal_cents,shipping_fee_cents,total_cents,address,guest_email,guest_token_hash,"
            "waffo_session_id,waffo_order_id,stripe_session_id,discount_cents,coupon_code,"
            "refunded_cents,tax_cents,duty_cents,tax_rate_bps,incoterm,created_at,updated_at) "
            "VALUES ($1,$2,$3,$4,'paid',false,'USD',1699,0,1699,"
            "'{\"name\":\"Buyer\",\"line1\":\"1 St\",\"city\":\"NY\",\"country\":\"US\"}',"
            "'','','','','',0,'',0,0,0,0,'DDP',now(),now())",
            oid, buyer_tid, uid, order_no)
        await conn.execute(
            "INSERT INTO order_items (id,tenant_id,order_id,product_id,product_name,unit_price_cents,qty,"
            "variant_id,variant_sku,variant_label) "
            "VALUES ($1,$2,$3,$4,'304 M6 螺丝',850,2,'','','')", oi_id, buyer_tid, oid, pid)
        await conn.close()
        print(f"     📦 造订单 {oid} (买家租户 {buyer_tid[:8]}…, 商品归属商户租户)")

        r = await c.get("/v1/erp/fulfillment/orders", headers=H)
        check("待打单列表命中跨租户订单", any(o["order_no"] == f"SHOP-SMOKE-{SUF}" for o in r.json()["orders"]))
        r = await c.post("/v1/erp/fulfillment/batches", headers=H, json={"order_ids": [oid], "carrier": "17TRACK"})
        check("创建打单批次", r.status_code == 200)
        batch_id = r.json()["id"]
        r = await c.get(f"/v1/erp/fulfillment/batches/{batch_id}", headers=H)
        check("批次面单详情", r.status_code == 200 and len(r.json()["orders"]) == 1)
        r = await c.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship", headers=H,
                         json={"tracking": {oid: f"LP{SUF}001"}})
        check("发货", r.status_code == 200 and r.json()["shipped"] == 1)
        r = await c.get(f"/v1/erp/products/{pid}", headers=H)
        check("发货后库存=38(扣2)", r.json()["product"]["stock"] == 38, str(r.json()["product"]["stock"]))

        # 11. 统计
        r = await c.get("/v1/erp/stats/overview", headers=H)
        check("统计总览", r.status_code == 200)
        r = await c.get("/v1/erp/stats/trend?days=7", headers=H)
        check("销售趋势", r.status_code == 200 and len(r.json()["trend"]) == 7)
        r = await c.post("/v1/erp/stats/ask", headers=H, json={"question": "哪个商品卖得最好？"})
        check("AI 问数(降级)", r.status_code == 200 and "answer" in r.json())

    print(f"\n========== SMOKE RESULT: {len(PASS)} passed, {len(FAIL)} failed ==========")
    if FAIL:
        print("FAILED:", FAIL)
        raise SystemExit(1)


asyncio.run(main())
