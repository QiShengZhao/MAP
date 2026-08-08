"""ERP 演示数据播种：让每个页面打开即有真实内容。

覆盖：分类 / 供应商 / 商品(含规格SKU) / 多仓库存 / 近30日销量流水 /
在途采购单 / 各渠道刊登状态 / 打单发货订单。
顺带验证批量上下架端点。

运行：backend 已起(http://localhost:8000) 且 alembic 已 upgrade head
  python scripts/erp_seed_demo.py
幂等：检测到已播种则跳过。
"""
import asyncio
import json
import random
import uuid
from datetime import datetime, timedelta

import asyncpg
import httpx

BASE = "http://127.0.0.1:8000"
DB = "postgresql://agent_runtime:agent_runtime@localhost:15432/agent_platform"
EMAIL = "demo@map.shop"
PWD = "Demo@123456"
TENANT = "Demo Shop 演示商户"
SEED_SUPPLIER = "义乌小商品城"  # 幂等标记

rng = random.Random(20260808)
uid = lambda: str(uuid.uuid4())


CATS = [
    ("fasteners", "紧固件"), ("hardware", "五金工具"),
    ("electronics", "电子元器件"), ("packaging", "包装材料"),
    ("home", "家居日用"), ("outdoor", "户外运动"),
]
SUPPLIERS = [
    ("义乌小商品城", "CN", "Net30", 5),
    ("深圳华强北电子", "CN", "Net60", 4),
    ("永康五金", "CN", "预付", 4),
    ("东莞包装", "CN", "Net30", 3),
    ("宁波家居", "CN", "Net60", 4),
    ("广州户外", "CN", "Net30", 5),
]
# name, cat, supplier, price_cents, currency, stock, safety, variants, inactive
PRODUCTS = [
    ("304不锈钢M6螺丝(100颗)", "fasteners", "义乌小商品城", 850, "USD", 3, 5, True, False),
    ("304不锈钢M8螺母(200颗)", "fasteners", "义乌小商品城", 1200, "USD", 4, 8, False, False),
    ("内六角圆柱头螺钉M5", "fasteners", "永康五金", 650, "USD", 2, 10, False, False),
    ("不锈钢平垫圈M6", "fasteners", "义乌小商品城", 300, "USD", 6, 10, False, True),
    ("膨胀螺栓M10(50套)", "fasteners", "永康五金", 1500, "USD", 12, 8, False, False),
    ("铝合金抽芯铆钉", "fasteners", "义乌小商品城", 450, "USD", 20, 12, False, False),
    ("棘轮扳手套装(24件)", "hardware", "永康五金", 2800, "USD", 9, 6, False, False),
    ("数显游标卡尺0-150mm", "hardware", "永康五金", 1900, "EUR", 15, 10, False, False),
    ("充电式电钻18V", "hardware", "永康五金", 6500, "USD", 5, 5, False, True),
    ("角磨机100mm", "hardware", "永康五金", 4200, "USD", 18, 11, False, False),
    ("卷尺5m", "hardware", "义乌小商品城", 350, "USD", 60, 10, False, False),
    ("羊角锤(16oz)", "hardware", "永康五金", 1100, "USD", 45, 8, False, False),
    ("ESP32开发板", "electronics", "深圳华强北电子", 380, "USD", 1, 3, False, False),
    ("Arduino Nano V3", "electronics", "深圳华强北电子", 520, "USD", 14, 9, False, False),
    ("AMS1117-3.3稳压模块", "electronics", "深圳华强北电子", 120, "USD", 22, 13, False, False),
    ("Type-C母座16P", "electronics", "深圳华强北电子", 90, "USD", 80, 15, False, True),
    ("覆铜板FR4 10x10cm", "electronics", "深圳华强北电子", 260, "USD", 100, 20, False, False),
    ("贴片电阻0603 100颗", "electronics", "深圳华强北电子", 75, "USD", 40, 8, False, False),
    ("瓦楞纸箱 30x20x15", "packaging", "东莞包装", 180, "USD", 4, 10, False, False),
    ("气泡膜50cm宽", "packaging", "东莞包装", 320, "USD", 16, 10, False, False),
    ("封箱胶带透明 48mm", "packaging", "东莞包装", 95, "USD", 70, 14, False, False),
    ("珍珠棉护角", "packaging", "东莞包装", 140, "USD", 55, 11, False, False),
    ("硅胶折叠沥水篮", "home", "宁波家居", 690, "USD", 5, 5, False, False),
    ("不锈钢保温杯500ml", "home", "宁波家居", 1280, "EUR", 20, 12, False, False),
    ("北欧风陶瓷餐盘(4只)", "home", "宁波家居", 1580, "USD", 75, 15, False, False),
    ("可降解垃圾袋(100只)", "home", "宁波家居", 210, "USD", 120, 25, False, False),
    ("碳纤维登山杖(2支)", "outdoor", "广州户外", 2200, "USD", 6, 10, False, False),
    ("超轻帐篷2人", "outdoor", "广州户外", 5800, "USD", 9, 6, False, False),
    ("速干冲锋衣", "outdoor", "广州户外", 4200, "EUR", 22, 13, True, False),
    ("便携折叠椅", "outdoor", "广州户外", 980, "USD", 65, 12, False, False),
]

# 刊登状态分布（按 PRODUCTS 下标）
PUBLISHED = [0, 5, 7, 9, 11, 13, 16, 19, 22, 25]
DRAFT = [1, 4, 10, 14, 18, 21]
ERROR = [2, 15]
# 在途采购单（商品下标 → 数量/状态/已收）
PO_PLAN = {0: (50, "issued", 0), 8: (40, "issued", 0), 12: (60, "partial", 20)}
# 打单发货（商品下标 → 订单）
FULFILL = [6, 11]
# 演示物流承运商（支持多家；code 唯一，供打单订单级分派）
CARRIERS = [
    ("SF_INTL", "顺丰国际", "express", "sf", "https://www.sf-international.com/track?tracking={tracking}"),
    ("YUNTU", "云途物流", "line", "yuntu", "https://www.yuntu.com/track?tracking={tracking}"),
    ("DHL", "DHL", "express", "dhl", "https://www.dhl.com/track?tracking={tracking}"),
    ("FOURPX", "4PX", "line", "4px", "https://www.4px.com/track?tracking={tracking}"),
    ("YANWEN", "燕文物流", "line", "yanwen", "https://www.yanwen.com.cn/track?tracking={tracking}"),
]


async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=30) as c:
        # ---- 注册 / 登录 ----
        r = await c.post("/v1/auth/register",
                          json={"email": EMAIL, "password": PWD, "tenant_name": TENANT})
        if r.status_code == 201:
            tid = r.json()["tenant_id"]
        elif r.status_code == 409:
            # 已存在：从 tenant_members 取租户
            conn = await asyncpg.connect(DB)
            uid_ = await conn.fetchval("SELECT id FROM users WHERE email=$1 LIMIT 1", EMAIL)
            tid = await conn.fetchval("SELECT tenant_id FROM tenant_members WHERE user_id=$1 LIMIT 1", uid_)
            await conn.close()
            if not tid:
                print("找不到演示租户"); raise SystemExit(1)
        else:
            print("注册异常", r.status_code, r.text)
            raise SystemExit(1)
        tok = (await c.post("/v1/auth/login", json={"email": EMAIL, "password": PWD})).json()["access_token"]
        H = {"Authorization": f"Bearer {tok}"}

        # ---- 幂等检测 ----
        rs = await c.get("/v1/erp/suppliers", params={"keyword": SEED_SUPPLIER}, headers=H)
        if rs.status_code == 200 and rs.json().get("suppliers"):
            print("✅ 演示数据已存在，跳过（重置请清空该租户 erp/shop 数据）")
            print(f"   登录账号：{EMAIL} / {PWD}")
            return
        print(f"🌱 开始播种 租户 {tid}")

        # ---- 分类（直写 shop_categories，避免 platform admin 限制；ON CONFLICT 幂等） ----
        conn = await asyncpg.connect(DB)
        cat_ids = {}
        for slug, name in CATS:
            await conn.execute(
                "INSERT INTO shop_categories "
                "(id,tenant_id,slug,name,description,parent_id,sort_order,active,created_at,updated_at) "
                "VALUES ($1,$2,$3,$4,'','',0,true,now(),now()) "
                "ON CONFLICT (tenant_id,slug) DO NOTHING",
                uid(), tid, slug, name)
            cat_ids[slug] = await conn.fetchval(
                "SELECT id FROM shop_categories WHERE tenant_id=$1 AND slug=$2", tid, slug)
        await conn.close()
        print(f"   分类 {len(cat_ids)} 个")

        # ---- 物流承运商（直写 erp_carriers，支持多家；ON CONFLICT 幂等） ----
        conn2 = await asyncpg.connect(DB)
        carrier_id = {}
        for code, name, ctype, api_type, url in CARRIERS:
            await conn2.execute(
                "INSERT INTO erp_carriers "
                "(id,tenant_id,code,name,type,api_type,tracking_url,is_active,sort_order,config,created_at,updated_at) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7,true,0,'',now(),now()) "
                "ON CONFLICT (tenant_id,code) DO NOTHING",
                uid(), tid, code, name, ctype, api_type, url)
            carrier_id[code] = await conn2.fetchval(
                "SELECT id FROM erp_carriers WHERE tenant_id=$1 AND code=$2", tid, code)
        await conn2.close()
        print(f"   物流承运商 {len(carrier_id)} 家")

        # ---- 供应商 ----
        for name, country, terms, rating in SUPPLIERS:
            await c.post("/v1/erp/suppliers", headers=H,
                         json={"name": name, "country": country,
                               "payment_terms": terms, "rating": rating})
        sup_list = (await c.get("/v1/erp/suppliers", params={"page_size": 100}, headers=H)).json()
        sup_ids = {s["name"]: s["id"] for s in sup_list["suppliers"]}
        print(f"   供应商 {len(sup_ids)} 个")

        # ---- 仓库（默认仓由首次入库自动创建；再建一个海外仓） ----
        await c.post("/v1/erp/warehouses", headers=H,
                     json={"name": "海外仓-US", "code": "US-WH", "region": "US", "is_default": False})

        # ---- 商品 + 库存 + 规格 ----
        pid_by_idx = {}
        for i, (name, cat, sup, price, cur, stock, safety, variants, inactive) in enumerate(PRODUCTS):
            body = {
                "name": name, "price_cents": price, "currency": cur,
                "category_id": cat_ids[cat], "stock": 0, "safety_stock": safety,
                "barcode": f"69{rng.randint(100000000, 999999999)}",
                "purchase_price_cents": int(price * 0.6),
                "supplier_id": sup_ids[sup],
            }
            rr = await c.post("/v1/erp/products", headers=H, json=body)
            if rr.status_code != 200:
                print("   建商品失败", name, rr.status_code, rr.text[:120])
                continue
            pid = rr.json()["id"]
            pid_by_idx[i] = pid
            # 主仓入库（库存落到主档 + erp_inventory）
            await c.post("/v1/erp/inventory/movement", headers=H,
                         json={"product_id": pid, "qty": stock, "type": "in", "reason": "期初入库"})
            # 部分商品入海外仓，制造多仓
            if i in (9, 11, 16, 19, 25, 27):
                await c.post("/v1/erp/inventory/movement", headers=H,
                             json={"product_id": pid, "warehouse_id": None, "qty": max(5, stock // 5),
                                   "type": "in", "reason": "海外仓补货"})
            if variants:
                await c.post(f"/v1/erp/products/{pid}/variants", headers=H,
                             json={"sku": f"SKU-{i:02d}-A", "options": {"规格": "标准款"},
                                   "price_cents": price, "stock": max(1, stock), "safety_stock": max(1, safety // 2)})
            if inactive:
                await c.post("/v1/erp/products/batch", headers=H,
                             json={"action": "deactivate", "ids": [pid]})
        print(f"   商品 {len(pid_by_idx)} 个（含 {sum(1 for p in PRODUCTS if p[7])} 个带规格）")

        # ---- 直写指标相关表 ----
        conn = await asyncpg.connect(DB)
        try:
            wh_default = await conn.fetchval(
                "SELECT id FROM erp_warehouses WHERE tenant_id=$1 AND code='DEFAULT' LIMIT 1", tid)
            us_wh = await conn.fetchval(
                "SELECT id FROM erp_warehouses WHERE tenant_id=$1 AND code='US-WH' LIMIT 1", tid)

            # 近30日销量流水（out / fulfill_out）
            now = datetime.utcnow()
            sales_rows = 0
            for i, pid in pid_by_idx.items():
                if rng.random() < 0.6:
                    qty = rng.randint(3, 45)
                    days_ago = rng.randint(0, 25)
                    ts = now - timedelta(days=days_ago, hours=rng.randint(0, 23))
                    await conn.execute(
                        "INSERT INTO erp_stock_movements "
                        "(id,tenant_id,type,qty,product_id,variant_id,warehouse_id,reason,created_at) "
                        "VALUES ($1,$2,$3,$4,$5,'',$6,'近30日销售出库',$7)",
                        uid(), tid, rng.choice(["out", "fulfill_out"]), qty, pid,
                        wh_default or "", ts)
                    sales_rows += 1
            print(f"   销量流水 {sales_rows} 条")

            # 在途采购单：先经 API 建草稿，再改状态
            for i, (qty, status, recv) in PO_PLAN.items():
                pid = pid_by_idx.get(i)
                if not pid:
                    continue
                sup_name = PRODUCTS[i][2]
                rr = await c.post("/v1/erp/purchase/orders", headers=H,
                                  json={"supplier_id": sup_ids[sup_name],
                                        "items": [{"product_id": pid, "qty": qty}]})
                if rr.status_code == 200:
                    po_id = rr.json()["id"]
                    await conn.execute(
                        "UPDATE erp_purchase_orders SET status=$1 WHERE id=$2", status, po_id)
                    if recv:
                        await conn.execute(
                            "UPDATE erp_purchase_items SET received_qty=$1 "
                            "WHERE purchase_order_id=$2", recv, po_id)
            print(f"   在途采购单 {len(PO_PLAN)} 张")

            # 刊登状态：channel_listing + listing_task
            for i, pid in pid_by_idx.items():
                if i in PUBLISHED:
                    st = "published"
                elif i in DRAFT:
                    st = "draft"
                elif i in ERROR:
                    st = "error"
                else:
                    continue
                await conn.execute(
                    "INSERT INTO erp_channel_listings "
                    "(id,tenant_id,product_id,channel,status,external_id,last_synced_at,last_error,metadata_json,created_at,updated_at) "
                    "VALUES ($1,$2,$3,'self',$4,$5,now(),$6,'{}',now(),now())",
                    uid(), tid, pid, st, f"ext-{pid[:8]}",
                    "AI 生成失败" if st == "error" else "")
                if st == "published":
                    await conn.execute(
                        "INSERT INTO erp_listing_tasks "
                        "(id,tenant_id,product_id,target_channel,action,status,attempts,max_attempts,result_json,completed_at,created_at,updated_at) "
                        "VALUES ($1,$2,$3,'self','publish','succeeded',1,3,"
                        "$4,now(),now(),now())",
                        uid(), tid, pid,
                        json.dumps({"en": {"title": PRODUCTS[i][0],
                                           "bullets": ["跨境热销", "工厂直供", "支持小批量"]}}))
            print(f"   刊登状态：已上架 {len(PUBLISHED)} / 草稿 {len(DRAFT)} / 错误 {len(ERROR)}")

            # ---- 演示订单：跨近30天，驱动 Dashboard 销量/GMV/趋势/爆款 ----
            order_cnt = 0
            for ok in range(45):
                n_items = rng.randint(1, 3)
                idxs = rng.sample(range(len(PRODUCTS)), n_items)
                ots = now - timedelta(days=rng.randint(0, 29), hours=rng.randint(0, 23))
                oid = f"demo-ord-{ok:03d}-{uid()[:8]}"
                cur = "USD"
                line = []
                subtotal = 0
                for i in idxs:
                    qty = rng.randint(1, 4)
                    price = PRODUCTS[i][3]
                    cur = PRODUCTS[i][4]
                    line.append((i, qty, price))
                    subtotal += qty * price
                status = rng.choices(["delivered", "shipped", "paid"], weights=[5, 3, 2])[0]
                await conn.execute(
                    "INSERT INTO orders (id,tenant_id,user_id,order_no,status,is_test,currency,"
                    "subtotal_cents,shipping_fee_cents,total_cents,address,guest_email,guest_token_hash,"
                    "waffo_session_id,waffo_order_id,stripe_session_id,discount_cents,coupon_code,"
                    "refunded_cents,tax_cents,duty_cents,tax_rate_bps,incoterm,created_at,updated_at) "
                    "VALUES ($1,$2,$3,$4,$5,false,$6,$7,0,$7,"
                    "'{\"name\":\"Buyer\",\"line1\":\"1 St\",\"city\":\"NY\",\"country\":\"US\"}',"
                    "'','','','','',0,'',0,0,0,0,'DDP',$8,$8)",
                    oid, tid, f"u-demo-{ok}", f"SHOP-DEMO-{ok:03d}", status, cur, subtotal, ots)
                for (i, qty, price) in line:
                    await conn.execute(
                        "INSERT INTO order_items (id,tenant_id,order_id,product_id,product_name,"
                        "unit_price_cents,qty,variant_id,variant_sku,variant_label) "
                        "VALUES ($1,$2,$3,$4,$5,$6,$7,'','','')",
                        f"oi-{ok}-{i}-{uid()[:6]}", tid, oid, pid_by_idx[i], PRODUCTS[i][0], price, qty)
                    # 同步销量流水：让商品页 sales_30d 与 Dashboard 销量口径一致
                    await conn.execute(
                        "INSERT INTO erp_stock_movements "
                        "(id,tenant_id,type,qty,product_id,variant_id,warehouse_id,reason,created_at) "
                        "VALUES ($1,$2,'fulfill_out',$3,$4,'',$5,'演示订单出库',$6)",
                        uid(), tid, qty, pid_by_idx[i], wh_default or "", ots)
                order_cnt += 1
                # 部分近期订单顺手生成打单批次，丰富履约页
                if ok < 6 and status in ("paid", "shipped"):
                    await c.post("/v1/erp/fulfillment/batches", headers=H,
                                 json={"order_ids": [oid], "carrier": carrier_id.get("YUNTU", "")})
            print(f"   演示订单 {order_cnt} 笔")

            # 打单发货：造 paid 订单 + 同一批次订单级分派不同物流商（演示多家）
            fulfill_items = []
            for k, i in enumerate(FULFILL):
                pid = pid_by_idx.get(i)
                if not pid:
                    continue
                oid = f"demo-ord-{k}-{uid()[:8]}"
                await conn.execute(
                    "INSERT INTO orders (id,tenant_id,user_id,order_no,status,is_test,currency,"
                    "subtotal_cents,shipping_fee_cents,total_cents,address,guest_email,guest_token_hash,"
                    "waffo_session_id,waffo_order_id,stripe_session_id,discount_cents,coupon_code,"
                    "refunded_cents,tax_cents,duty_cents,tax_rate_bps,incoterm,created_at,updated_at) "
                    "VALUES ($1,$2,$3,$4,'paid',false,'USD',1699,0,1699,"
                    "'{\"name\":\"Buyer\",\"line1\":\"1 St\",\"city\":\"NY\",\"country\":\"US\"}',"
                    "'','','','','',0,'',0,0,0,0,'DDP',now(),now())",
                    oid, tid, f"u-demo-{k}", f"SHOP-DEMO-{k}")
                await conn.execute(
                    "INSERT INTO order_items (id,tenant_id,order_id,product_id,product_name,"
                    "unit_price_cents,qty,variant_id,variant_sku,variant_label) "
                    "VALUES ($1,$2,$3,$4,$5,850,2,'','','')",
                    f"oi-demo-{k}-{uid()[:8]}", tid, oid, pid, PRODUCTS[i][0])
                fulfill_items.append({
                    "order_id": oid,
                    "carrier": carrier_id.get("SF_INTL" if k == 0 else "YUNTU", ""),
                })
            # 同一批次内订单级分派不同物流商
            if fulfill_items:
                rr = await c.post("/v1/erp/fulfillment/batches", headers=H,
                                  json={"items": fulfill_items})
                if rr.status_code == 200:
                    bid = rr.json()["id"]
                    await c.post(f"/v1/erp/fulfillment/batches/{bid}/ship", headers=H,
                                 json={"tracking": {it["order_id"]: f"LPDEMO{n}001"
                                                    for n, it in enumerate(fulfill_items)}})
            print(f"   打单订单 {len(fulfill_items)} 笔（同批次分派多家物流商）")
        finally:
            await conn.close()

        # 清统计缓存（Redis），确保 Dashboard 立即反映新订单数据
        try:
            import redis as _redis
            rc = _redis.Redis.from_url("redis://localhost:6379/0")
            cleared = 0
            for key in rc.scan_iter(match="erp:stats:*"):
                rc.delete(key)
                cleared += 1
            rc.close()
            print(f"   统计缓存清理 {cleared} 个 key")
        except Exception as e:
            print(f"   ⚠ 统计缓存清理跳过：{e}")

        print(f"\n✅ 演示数据播种完成")
        print(f"   登录账号：{EMAIL} / {PWD}")
        print(f"   前端地址：http://localhost:5175/")


asyncio.run(main())
