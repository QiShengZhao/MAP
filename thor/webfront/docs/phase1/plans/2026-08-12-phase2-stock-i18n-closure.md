# 阶段 2：库存与多语管理闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 库存闭环（下单/退款回流 ERP 仓库 + 原子库存 + 调拨预留校验）、人工多语编辑、分类/店铺多语言、SEO SSR 多语言、shopfront 店铺页。

**Architecture:** shop_order 同一事务内同步扣减卖家 `erp_inventory` 并写 `erp_stock_movements`（复用 outbox 事件）；ERP 商品写路径经 `atomic_adjust_stock`；`ShopCategory`/`SellerShop` 增加 `names` JSON 列（alembic）；SSR SEO 页按 `?lang=` 本地化 + hreflang。

**Tech Stack:** Python/FastAPI/SQLAlchemy、alembic、React 18 + TanStack Query + Vite、pytest。

**Spec:** `docs/superpowers/specs/2026-08-12-erp-console-shop-integration-design.md` 阶段 2（2.1–2.7）。

**测试运行约定:** 全部后端测试从 `/Users/feifei/MAP/backend` 执行 `../.venv-test/bin/python -m pytest <target> -q`。

---

## 任务总览

| # | 任务 | 涉及文件 |
|---|---|---|
| 1 | 下单库存回流 ERP + 退款回补 + 调拨预留校验 | `services/shop_order/api.py`、`services/shop_erp/api.py` + 测试 |
| 2 | stock 直写改原子 | `services/shop_erp/api.py` + 测试 |
| 3 | 人工多语编辑后端 | `services/shop_erp/api.py` + 测试 |
| 4 | ERP 前端多语编辑 + 创建表单图片/多语 | `webfront/apps/erp/src/pages/ProductsPage.tsx`、`api.ts` |
| 5 | 分类多语言后端 | `backend/app/domain/models.py`、迁移、`services/shop_catalog/api.py`、`routes_platform.py`、`shop_erp/api.py` + 测试 |
| 6 | console 分类页多语言编辑器 | `webfront/apps/console/src/pages/CommerceCategoriesPage.tsx`、`packages/shared/types.ts` |
| 7 | 店铺多语言后端 | `backend/app/domain/models.py`、迁移、`shop_erp/api.py`、`shop_catalog/api.py` + 测试 |
| 8 | shopfront 店铺页 /shop/:slug | `webfront/apps/shopfront`（pages/App/i18n） |
| 9 | SEO SSR 多语言 + hreflang | `backend/app/api/routes_seo.py` + 测试 |
| 10 | ERP 店铺申请表单 store_names | `webfront/apps/erp/src/pages/WebsitePage.tsx`、`api.ts` |
| 11 | B4 文档定位 + 阶段 2 全量验证 | `docs/backend-api-gaps.md` |

---

## Task 1: 下单库存回流 ERP + 退款回补 + 调拨预留校验

**Files:**
- Modify: `services/shop_order/api.py`
- Modify: `services/shop_erp/api.py`（`stock_transfer` 约 1875 行）
- Test: `backend/tests/test_erp_shop_modules.py`（追加）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_erp_shop_modules.py` 末尾追加（先读该文件头部确认已有 helper 与 fixture 用法，复用其 `_register`/`_mk_product` 等）：

```python
async def test_order_syncs_seller_erp_inventory(client, db_session):
    """下单 → 卖家默认仓 erp_inventory 扣减 + order 流水；取消 → 回补。"""
    from app.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
    from app.domain.models import (Order, Product, ShippingZone, Tenant,
                                   PLATFORM_TENANT_SLUG)
    from sqlalchemy import select

    # 卖家 = 平台默认店铺（简化：同一租户既当卖家又跑 ERP 库存）
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    tid = pt.id
    wh = ErpWarehouse(tenant_id=tid, name="国内仓", code="CN1",
                      is_default=True)
    db_session.add(wh)
    await db_session.flush()
    zone = ShippingZone(tenant_id=tid, name="北美", countries=["US", "CA"],
                        base_fee_cents=500, addl_item_fee_cents=100)
    db_session.add(zone)
    await db_session.flush()
    p = Product(tenant_id=tid, name="回流杯", price_cents=1999, stock=10,
                zone_id=zone.id, waffo_product_id="PROD_sync", active=True,
                category_id="c1")
    db_session.add(p)
    await db_session.flush()
    db_session.add(ErpInventory(tenant_id=tid, warehouse_id=wh.id,
                                product_id=p.id, variant_id="", qty=10))
    await db_session.commit()

    # 买家下单
    cred = {"email": "buyer-sync@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": "buyer"})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    r = await client.post("/v1/shop/orders", headers={
        "Authorization": f"Bearer {tok}"}, json={
        "product_id": p.id, "qty": 2,
        "address": {"name": "John", "phone": "1", "country": "US",
                    "state": "CA", "city": "LA", "line1": "1 Main",
                    "zip": "90001"}})
    assert r.status_code == 200, r.text
    order_id = r.json()["order_id"]

    async with db_session.begin():
        inv = await db_session.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wh.id,
            ErpInventory.product_id == p.id))
        assert inv.qty == 8
        mov = await db_session.scalar(select(ErpStockMovement).where(
            ErpStockMovement.ref_id == order_id,
            ErpStockMovement.type == "order"))
        assert mov is not None and mov.qty == 2

    # 买家取消订单 → 回补
    r = await client.post(f"/v1/shop/orders/{order_id}/cancel", headers={
        "Authorization": f"Bearer {tok}"}, json={})
    assert r.status_code == 200, r.text
    async with db_session.begin():
        inv = await db_session.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wh.id,
            ErpInventory.product_id == p.id))
        assert inv.qty == 10
        mov = await db_session.scalar(select(ErpStockMovement).where(
            ErpStockMovement.ref_id == order_id,
            ErpStockMovement.type == "restock"))
        assert mov is not None and mov.qty == 2


async def test_transfer_rejects_reserved_stock(client, db_session):
    """调拨不能转移已售未发的库存（available = qty - locked_qty）。"""
    from app.domain.erp_models import ErpInventory, ErpWarehouse
    from app.domain.models import Product, Tenant, PLATFORM_TENANT_SLUG
    from sqlalchemy import select

    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    tid = pt.id
    w1 = ErpWarehouse(tenant_id=tid, name="源仓", code="SRC", is_default=True)
    w2 = ErpWarehouse(tenant_id=tid, name="目标仓", code="DST")
    db_session.add_all([w1, w2])
    await db_session.flush()
    p = Product(tenant_id=tid, name="预留杯", price_cents=999, stock=10,
                active=True, category_id="c1")
    db_session.add(p)
    await db_session.flush()
    db_session.add(ErpInventory(tenant_id=tid, warehouse_id=w1.id,
                                product_id=p.id, variant_id="", qty=10,
                                locked_qty=6))  # 已售未发 6 件
    await db_session.commit()

    cred = {"email": "erp-wh@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": "whop"})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    # 可调拨上限 4（10-6），调 5 → 409
    r = await client.post("/v1/erp/inventory/transfer", headers=h, json={
        "product_id": p.id, "qty": 5,
        "from_warehouse_id": w1.id, "to_warehouse_id": w2.id,
        "reason": "调拨测试"})
    assert r.status_code == 409
    # 调 4 → 成功
    r = await client.post("/v1/erp/inventory/transfer", headers=h, json={
        "product_id": p.id, "qty": 4,
        "from_warehouse_id": w1.id, "to_warehouse_id": w2.id,
        "reason": "调拨测试"})
    assert r.status_code == 200
```

注意：`POST /v1/shop/orders/{order_id}/cancel` 已确认存在（`services/shop_order/api.py:881`，pending_payment 可取消并调用 `_restock_order`）；waffo 渠道下单后订单为 pending_payment 状态，可直接取消。

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_erp_shop_modules.py -q`
Expected: 新增 2 个失败（无回流行为 / 无预留校验）

- [ ] **Step 3: shop_order 增加 ERP 同步 helper**

`services/shop_order/api.py` 文件末尾追加：

```python
async def _sync_order_stock_to_erp(db, seller_tid: str,
                                   rows: list[tuple[str, str, int]],
                                   order_id: str, rollback: bool = False
                                   ) -> None:
    """下单/回补时同步卖家 ERP 仓库库存与流水（同一事务）。

    - 仅当卖家已启用仓库（存在默认仓）时生效；无仓库跳过。
    - erp_inventory 行存在才扣减（防负库存）；流水无论有无仓库行都写，
      保证 ERP sales_30d / 在途口径即时反映真实销量。
    - type=order（下单扣减）/ restock（取消/退款回补）。
    """
    from app.domain.erp_models import (ErpInventory, ErpStockMovement,
                                       ErpWarehouse)
    from app.domain.models import uid
    from services.shop_erp.events import enqueue_event
    wid = await db.scalar(select(ErpWarehouse.id).where(
        ErpWarehouse.tenant_id == seller_tid,
        ErpWarehouse.is_default.is_(True),
        ErpWarehouse.active.is_(True)))
    if not wid:
        return
    mtype = "restock" if rollback else "order"
    reason = "订单取消/退款回补" if rollback else "商城订单"
    for pid, vid, n in rows:
        if not rollback:
            await db.execute(
                update(ErpInventory)
                .where(ErpInventory.tenant_id == seller_tid,
                       ErpInventory.warehouse_id == wid,
                       ErpInventory.product_id == pid,
                       ErpInventory.variant_id == vid,
                       (ErpInventory.qty - n) >= 0)
                .values(qty=ErpInventory.qty - n))
        else:
            await db.execute(
                update(ErpInventory)
                .where(ErpInventory.tenant_id == seller_tid,
                       ErpInventory.warehouse_id == wid,
                       ErpInventory.product_id == pid,
                       ErpInventory.variant_id == vid)
                .values(qty=ErpInventory.qty + n))
        mid = uid()
        db.add(ErpStockMovement(
            id=mid, tenant_id=seller_tid, type=mtype, qty=n,
            product_id=pid, variant_id=vid, warehouse_id=wid,
            reason=reason, ref_id=order_id))
        await enqueue_event(
            db, tenant_id=seller_tid, event_type="inventory.adjusted",
            idempotency_key=f"shop-order-stock:{mid}",
            aggregate_type="stock_movement", aggregate_id=mid,
            payload={"movement_id": mid, "type": mtype,
                     "product_id": pid, "variant_id": vid,
                     "warehouse_id": wid,
                     "delta": (-n if not rollback else n),
                     "new_qty": None, "ref_id": order_id})
```

- [ ] **Step 4: create_order 接入**

在 `create_order` 中 `order` 创建并 `await db.flush()`（拿到 order.id）之后调用：

```python
    await _sync_order_stock_to_erp(
        db, shop_id,
        [(pid, (vid or ""), n) for pid, vid, n in
         [(p.id, (v.id if v is not None else ""), q)
          for p, v, q in lines]],
        order.id)
```

（若 order 未 flush 即无 id，则在 `db.add(order)` 后补 `await db.flush()`；以实际代码为准调整位置，保证与订单同一事务。）

- [ ] **Step 5: _restock_order 接入**

`_restock_order`（约 770 行）在回补主档循环之后追加：

```python
    await _sync_order_stock_to_erp(
        db, order.seller_tenant_id or order.tenant_id,
        [(it.product_id, (it.variant_id or ""), it.qty) for it in items],
        order.id, rollback=True)
```

- [ ] **Step 6: shop_erp 调拨预留校验**

`services/shop_erp/api.py` `stock_transfer`（约 1875 行），在两次 `atomic_adjust_stock` 之前追加：

```python
    from app.domain.erp_models import ErpInventory
    avail = await db.scalar(select(ErpInventory.qty - ErpInventory.locked_qty).where(
        ErpInventory.tenant_id == tid,
        ErpInventory.warehouse_id == body.from_warehouse_id,
        ErpInventory.product_id == body.product_id,
        ErpInventory.variant_id == body.variant_id))
    if avail is not None and avail < body.qty:
        raise HTTPException(
            409, f"insufficient available stock (reserved {body.qty - avail}): "
                 f"{body.product_id}/{body.variant_id}")
```

- [ ] **Step 7: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_erp_shop_modules.py -q` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_shop_round5.py tests/test_shop_returns.py tests/test_settlement_report.py -q` — PASS（订单/退款链路回归）

- [ ] **Step 8: 提交**

```bash
git add services/shop_order/api.py services/shop_erp/api.py backend/tests/test_erp_shop_modules.py
git commit -m "feat(erp): 下单/退款同步卖家 ERP 仓库库存与流水；调拨不可转移已预留库存"
```

（WIP 注意：services/shop_erp/api.py 有用户 WIP（ops/health 约 4068 行）——用 `git add -p` 只暂存本任务 hunk。）

---

## Task 2: stock 直写改原子

**Files:**
- Modify: `services/shop_erp/api.py`（`create_product` 约 990 行、`update_product` 约 1150 行）
- Test: `backend/tests/test_erp_api.py`

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_erp_api.py` 末尾追加：

```python
async def test_erp_stock_writes_are_atomic(client):
    """创建/编辑带库存时走原子库存系统：建仓 + 流水。"""
    from app.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
    from sqlalchemy import select

    reg, h = await _register(client, "erp6@x.com", "erp6")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        wh = ErpWarehouse(tenant_id=tid, name="默认仓", code="DEF",
                          is_default=True)
        s.add(wh)
        await s.commit()
        wid = wh.id

    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "原子杯", "price_cents": 100,
                                "category_id": "c1", "stock": 7})
    assert r.status_code == 200
    pid = r.json()["id"]

    async with db_mod.SessionLocal() as s:
        inv = await s.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wid,
            ErpInventory.product_id == pid))
        assert inv is not None and inv.qty == 7
        mov = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.product_id == pid,
            ErpStockMovement.type == "in"))
        assert mov is not None and mov.qty == 7

    # 编辑 +3 → 流水 in/qty3，库存 10
    r = await client.put(f"/v1/erp/products/{pid}", headers=h,
                         json={"stock": 10})
    assert r.status_code == 200
    async with db_mod.SessionLocal() as s:
        inv = await s.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wid,
            ErpInventory.product_id == pid))
        assert inv.qty == 10
        mov = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.product_id == pid,
            ErpStockMovement.type == "adjust"))
        assert mov is not None and mov.qty == 3
```

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_erp_api.py::test_erp_stock_writes_are_atomic -v`
Expected: FAIL（创建直写 stock，无 ErpInventory 行）

- [ ] **Step 3: 实现原子写入**

在 `services/shop_erp/api.py` 增加 helper（放在 `_validate_listing_ready` 之后）：

```python
async def _default_warehouse_or_none(db, tid: str) -> str:
    """取租户默认仓；未启用仓库（无默认仓）返回空串。"""
    from app.domain.erp_models import ErpWarehouse
    return (await db.scalar(select(ErpWarehouse.id).where(
        ErpWarehouse.tenant_id == tid,
        ErpWarehouse.is_default.is_(True),
        ErpWarehouse.active.is_(True)))) or ""
```

（若文件已有 `_default_warehouse`（抛异常版本），复用其查询、新增这个 or_none 版本，避免命名冲突——先 grep 确认。）

**create_product**：`Product(...)` 构造中 `stock=body.stock` 改为 `stock=0`；`db.flush()` 之后、`_ensure_extra` 之前插入：

```python
    if body.stock > 0:
        wid = await _default_warehouse_or_none(db, tid)
        if wid:
            await atomic_adjust_stock(db, tid, wid, p.id, "",
                                      body.stock, "in",
                                      "商品创建初始库存", by=auth.user_id)
```

（无仓库时保持原直写行为：`stock=body.stock`。）

**update_product**：`setattr` 循环中剔除 `stock` 字段，改为：

```python
    patch = body.model_dump(exclude_unset=True)
    stock_new = patch.pop("stock", None)
    for field, value in patch.items():
        setattr(p, field, value)
    p.updated_at = _now()
    if stock_new is not None and stock_new != p.stock:
        wid = await _default_warehouse_or_none(db, tid)
        if wid:
            await atomic_adjust_stock(db, tid, wid, product_id, "",
                                      int(stock_new) - int(p.stock), "adjust",
                                      "编辑商品库存", by=auth.user_id)
        else:
            p.stock = stock_new
```

（注意：`atomic_adjust_stock` 会同步主档 stock，因此先 `pop` 不 setattr；有仓库时主档由原子函数维护，无仓库时直写兜底。）

- [ ] **Step 4: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_erp_api.py -q` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_erp_reliability.py tests/test_erp_shop_modules.py -q` — PASS

- [ ] **Step 5: 提交**

```bash
git add services/shop_erp/api.py backend/tests/test_erp_api.py
git commit -m "feat(erp): 商品创建/编辑库存走原子库存系统（建仓+流水），无仓库时保留直写兜底"
```

（WIP 用 `git add -p`。）

---

## Task 3: 人工多语编辑后端

**Files:**
- Modify: `services/shop_erp/api.py`（`ProductUpdate` 约 1140 行、`update_product`、`get_product` 约 1390 行）
- Test: `backend/tests/test_erp_api.py`

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_erp_api.py` 末尾追加：

```python
async def test_erp_product_manual_i18n_edit(client):
    """人工多语编辑：names/descriptions 合并写、可读回。"""
    reg, h = await _register(client, "erp7@x.com", "erp7")
    pid = await _make_product(client, db_mod, reg["tenant_id"], price=100)

    r = await client.put(f"/v1/erp/products/{pid}", headers=h, json={
        "names": {"ja": "茶碗", "ko": "찻잔"},
        "descriptions": {"ja": "日本の茶碗"}})
    assert r.status_code == 200

    r = await client.put(f"/v1/erp/products/{pid}", headers=h, json={
        "names": {"de": "Teetasse"}})
    assert r.status_code == 200

    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    d = r.json()["product"]
    assert d["names"] == {"ja": "茶碗", "ko": "찻잔", "de": "Teetasse"}
    assert d["descriptions"] == {"ja": "日本の茶碗"}
    # 单语字段不受影响
    assert d["name"] == "测试商品"
```

（`_make_product` helper 在文件头部已存在。）

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_erp_api.py::test_erp_product_manual_i18n_edit -v`
Expected: FAIL（ProductUpdate 无 names/descriptions 字段）

- [ ] **Step 3: ProductUpdate 增加字段 + 合并写**

`ProductUpdate`（约 1140 行）追加：

```python
    names: dict | None = None            # 多语言 {locale: 名}（合并写）
    descriptions: dict | None = None     # 多语言 {locale: 描述}（合并写）
```

`update_product` 的 setattr 循环前处理 names/descriptions 合并：

```python
    patch = body.model_dump(exclude_unset=True)
    names_patch = patch.pop("names", None)
    desc_patch = patch.pop("descriptions", None)
    if names_patch:
        merged_names = dict(p.names or {})
        merged_names.update(names_patch)
        p.names = merged_names
    if desc_patch:
        merged_desc = dict(p.descriptions or {})
        merged_desc.update(desc_patch)
        p.descriptions = merged_desc
```

（保留原有 `for field, value in patch.items(): setattr(p, field, value)` 循环——若 Task 2 已把该循环改为 `patch` 形式，直接在此基础上合并此逻辑。）

- [ ] **Step 4: get_product 返回 descriptions**

`get_product` 返回的 product dict（约 1398 行）中 `"names": p.names,` 之后追加：

```python
        "descriptions": p.descriptions,
```

- [ ] **Step 5: 运行测试确认通过**

Run: `../.venv-test/bin/python -m pytest tests/test_erp_api.py -q` — PASS

- [ ] **Step 6: 提交**

```bash
git add services/shop_erp/api.py backend/tests/test_erp_api.py
git commit -m "feat(erp): 商品编辑支持人工维护多语言（names/descriptions 合并写 + 读回）"
```

（WIP 用 `git add -p`。）

---

## Task 4: ERP 前端多语编辑 + 创建表单图片/多语

**Files:**
- Modify: `webfront/apps/erp/src/pages/ProductsPage.tsx`
- Modify: `webfront/apps/erp/src/api.ts`

- [ ] **Step 1: api.ts 类型补全**

`webfront/apps/erp/src/api.ts`：
1. `ErpProductDetail.product` 已是 `Record<string, unknown> & {...}`——无需改类型，但确认 `erpApi.updateProduct` 的 body 参数为 `Record<string, unknown>`（已是）。

- [ ] **Step 2: ProductsPage 编辑表单多语言**

`webfront/apps/erp/src/pages/ProductsPage.tsx`：

1. `editForm` state（31 行）追加 `names: Record<string, string>` 与 `descriptions: Record<string, string>`；打开编辑时从 `detail.product.names/descriptions` 填充。
2. 编辑表单（约 395-416 行）"描述"字段之后追加多语言折叠区：

```tsx
                  <details className="col-span-2 rounded-lg border border-border px-3 py-2">
                    <summary className="cursor-pointer text-xs text-dim">多语言标题/描述（22 语，仅填需要覆盖的）</summary>
                    <div className="mt-2 max-h-80 space-y-2 overflow-y-auto">
                      {LANGS.map(([code]) => (
                        <div key={code} className="grid grid-cols-2 gap-2">
                          <input className={inputCls} placeholder={`标题 (${code})`}
                            value={editForm.names[code] ?? ""}
                            onChange={(e) => setEditForm({ ...editForm, names: { ...editForm.names, [code]: e.target.value } })} />
                          <input className={inputCls} placeholder={`描述 (${code})`}
                            value={editForm.descriptions[code] ?? ""}
                            onChange={(e) => setEditForm({ ...editForm, descriptions: { ...editForm.descriptions, [code]: e.target.value } })} />
                        </div>
                      ))}
                    </div>
                  </details>
```

3. 定义 `const LANGS: Array<[string, string]> = [...]`（与阶段 1 Task 6 的 ListingPage 22 语清单一致——如页面无此常量则新增，放组件外）。
4. `saveProduct` mutation 的请求体追加（过滤空值）：

```ts
      names: Object.fromEntries(Object.entries(editForm.names).filter(([, v]) => v.trim())),
      descriptions: Object.fromEntries(Object.entries(editForm.descriptions).filter(([, v]) => v.trim())),
```

- [ ] **Step 3: 创建表单图片 + 多语言**

创建弹窗（约 342-374 行）：
1. `NewProduct`（7 行）与 `emptyNew`（9 行）追加 `image_url: string`、`names: Record<string, string>`、`descriptions: Record<string, string>`（emptyNew 中为空对象与 ""）。
2. "商品描述"之后追加：主图 URL 输入 + 同款多语言折叠区（结构与编辑表单一致，绑 `newForm.names/descriptions`）。
3. `create` mutation 请求体追加 `image_url: newForm.image_url`、过滤后的 `names`/`descriptions`。

- [ ] **Step 4: 类型检查 + 构建**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/erp/tsconfig.json --noEmit` — clean
Run: `npm run build:erp` — 成功

- [ ] **Step 5: 提交**

```bash
git add webfront/apps/erp/src/pages/ProductsPage.tsx webfront/apps/erp/src/api.ts
git commit -m "feat(erp): 商品创建/编辑支持多语言与主图 URL 输入"
```

（WIP 注意：`webfront/apps/erp/src/api.ts` 有用户 WIP——若修改冲突，用 `git add -p`；若 api.ts 无需改动则只提交 ProductsPage。）

---

## Task 5: 分类多语言后端

**Files:**
- Modify: `backend/app/domain/models.py`（`ShopCategory` 约 591 行）
- Create: `backend/alembic/versions/20260812_0078_category_shop_names.py`
- Modify: `services/shop_catalog/api.py`（`list_categories` 约 46 行）
- Modify: `backend/app/api/routes_platform.py`（`CategoryIn` 约 910 行、`_category_admin`）
- Modify: `services/shop_erp/api.py`（`list_categories` 约 263 行）
- Test: `backend/tests/test_shop_localization.py`（追加）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_shop_localization.py` 末尾追加：

```python
async def test_categories_localized(client, db_session):
    """分类多语言：/v1/shop/categories?lang= 返回本地化名称。"""
    from app.domain.models import ShopCategory, Tenant, PLATFORM_TENANT_SLUG
    from sqlalchemy import select

    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    c = ShopCategory(tenant_id=pt.id, slug="tea", name="茶具",
                     names={"en": "Tea Set", "ja": "茶器"})
    db_session.add(c)
    await db_session.commit()

    r = await client.get("/v1/shop/categories")
    assert r.status_code == 200
    assert r.json()["categories"][0]["name"] == "茶具"

    r = await client.get("/v1/shop/categories?lang=ja")
    assert r.json()["categories"][0]["name"] == "茶器"

    r = await client.get("/v1/shop/categories?lang=en")
    assert r.json()["categories"][0]["name"] == "Tea Set"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_shop_localization.py::test_categories_localized -v`
Expected: FAIL（模型无 names 列）

- [ ] **Step 3: 模型 + 迁移**

`ShopCategory`（models.py 591 行）在 `name` 之后追加：

```python
    # 多语言名称：names 存 {locale: 名}，缺省回退 name
    names: Mapped[dict] = mapped_column(JSON, default=dict)
```

新建迁移 `backend/alembic/versions/20260812_0078_category_shop_names.py`（参照 0077 迁移的 down_revision 链——先 `cd backend && ../.venv-test/bin/python -m alembic heads` 确认当前 head，把它设为 down_revision）：

```python
"""add multilingual names to shop_categories and seller_shops.

Revision ID: 0078
Revises: <当前 head>
"""
import sqlalchemy as sa
from alembic import op

revision = "0078"
down_revision = "<当前 head revision id>"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("shop_categories", sa.Column(
        "names", sa.JSON(), nullable=True))
    op.add_column("seller_shops", sa.Column(
        "names", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("seller_shops", "names")
    op.drop_column("shop_categories", "names")
```

（seller_shops.names 在本任务一并加列，供 Task 7 使用。）

- [ ] **Step 4: shop_catalog list_categories 支持 lang**

`services/shop_catalog/api.py` `list_categories`（约 46 行）：
1. 签名追加 `lang: str | None = Query(None)`，缓存键追加 `_resolve_lang(request, lang)`（需给函数加 `request: Request = None` 参数——参照 `list_products` 的写法）。
2. `node()` 改为本地化输出：

```python
        def node(c):
            return {"id": c.id, "slug": c.slug,
                    "name": _localized(getattr(c, "names", None), lng, c.name),
                    "description": c.description,
                    "product_count": counts.get(c.id, 0), "children": []}
```

并在 `_load` 开头 `lng = _resolve_lang(request, lang)`。

- [ ] **Step 5: 平台分类 API 支持 names**

`routes_platform.py`：
1. `CategoryIn`（910 行）追加 `names: dict | None = None`。
2. `_category_admin`（919 行）返回追加 `"names": getattr(c, "names", None) or {}`。
3. `create_category` / `update_category` 中 `names` 字段随 `model_dump(exclude_none=True)` 透传（检查现有 handler 是 `setattr` 还是构造——按现状接入，确保 names 落库）。

- [ ] **Step 6: shop_erp list_categories 返回 names**

`services/shop_erp/api.py` `list_categories`（约 263 行）返回项追加 `"names": getattr(c, "names", None) or {}`。

- [ ] **Step 7: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_shop_localization.py -q` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_platform_api.py tests/test_erp_api.py -q` — PASS

- [ ] **Step 8: 提交**

```bash
git add backend/app/domain/models.py backend/alembic/versions/20260812_0078_category_shop_names.py services/shop_catalog/api.py backend/app/api/routes_platform.py services/shop_erp/api.py backend/tests/test_shop_localization.py
git commit -m "feat(i18n): 分类多语言（ShopCategory.names + 迁移 + 目录/平台/ERP 三端读写入）
```

---

## Task 6: console 分类页多语言编辑器

**Files:**
- Modify: `webfront/packages/shared/src/types.ts`（`AdminCategory` 补 `names`）
- Modify: `webfront/apps/console/src/pages/CommerceCategoriesPage.tsx`

- [ ] **Step 1: 类型补全**

`packages/shared/src/types.ts` `AdminCategory` 追加：

```ts
  names: Record<string, string>;
```

- [ ] **Step 2: 恢复多语言编辑器**

`CommerceCategoriesPage.tsx`（阶段 1 已移除 names 编辑器）：
1. form state（`name`/`slug`/`parentId` 所在 state）追加 `names: Record<string, string>`。
2. `openEdit` 填充 `names: { ...(c.names ?? {}) }`。
3. 保存 body 追加：

```ts
        names: Object.fromEntries(Object.entries(names).filter(([, v]) => v)),
```

4. "多语言名称（22 语）"`<details>` 编辑器恢复（22 语网格，绑 names state，代码同阶段 1 Task 12 原版）。
5. `reset` 清空 names。

- [ ] **Step 3: 类型检查 + 构建**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/console/tsconfig.json --noEmit` — clean
Run: `npm run build:console` — 成功

- [ ] **Step 4: 提交**

```bash
git add webfront/packages/shared/src/types.ts webfront/apps/console/src/pages/CommerceCategoriesPage.tsx
git commit -m "feat(console): 分类管理恢复多语言名称编辑（后端已支持 names）"
```

---

## Task 7: 店铺多语言后端

**Files:**
- Modify: `services/shop_erp/api.py`（`ShopApplyIn` 约 5844 行、`erp_shop_apply`、`erp_shop_profile` 约 5806 行）
- Modify: `services/shop_catalog/api.py`（`shop_detail` 约 344 行）
- Modify: `backend/app/infra/service_client.py`（`seller_shop_by_slug` 返回 names）
- Test: `backend/tests/test_shop_localization.py`（追加）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_shop_localization.py` 末尾追加：

```python
async def test_shop_localized(client, db_session):
    """店铺多语言：入驻带 store_names，前台 /v1/shop/shops/{slug}?lang= 本地化。"""
    from app.domain.models import SellerShop, Tenant, PLATFORM_TENANT_SLUG
    from sqlalchemy import select

    reg = await client.post("/v1/auth/register", json={
        "email": "shop-i18n@x.com", "password": "Str0ng!Passw0rd",
        "tenant_name": "shop-i18n"})
    tid = reg.json()["tenant_id"]
    tok = (await client.post("/v1/auth/login", json={
        "email": "shop-i18n@x.com",
        "password": "Str0ng!Passw0rd"})).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    r = await client.post("/v1/erp/shop-apply", headers=h, json={
        "store_name": "青花茶舍", "store_slug": "qinghua-tea",
        "store_names": {"en": "Qinghua Tea House", "ja": "青花茶房"},
        "description": "茶器专营", "contact_email": "a@b.com"})
    assert r.status_code == 200, r.text

    # 审核通过（平台管理员）
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    ah_cred = {"email": "shop-i18n-admin@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**ah_cred, "tenant_name": "adm"})
    u = await db_session.scalar(select(User).where(
        User.email == ah_cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    ah = {"Authorization": "Bearer " + (await client.post(
        "/v1/auth/login", json=ah_cred)).json()["access_token"]}
    r = await client.post(f"/v1/platform/shops/{tid}/approve", headers=ah, json={})
    assert r.status_code == 200, r.text

    r = await client.get("/v1/shop/shops/qinghua-tea")
    assert r.json()["shop"]["store_name"] == "青花茶舍"
    r = await client.get("/v1/shop/shops/qinghua-tea?lang=en")
    assert r.json()["shop"]["store_name"] == "Qinghua Tea House"
    r = await client.get("/v1/shop/shops/qinghua-tea?lang=ja")
    assert r.json()["shop"]["store_name"] == "青花茶房"
```

（注意：`/v1/platform/shops/{tid}/approve` 的权限/参数以 routes_platform.py 现状为准——若 approve 需要 body 或不同路径，按现状调整；`User` 需 import。）

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_shop_localization.py::test_shop_localized -v`
Expected: FAIL（ShopApplyIn 无 store_names）

- [ ] **Step 3: shop-apply 支持 store_names**

`ShopApplyIn`（5844 行）追加：

```python
    store_names: dict = Field(default_factory=dict)   # 多语言店铺名 {locale: 名}
```

`erp_shop_apply` 中（店铺行创建/更新处）追加：

```python
    shop.names = body.store_names
```

（模型列已在 Task 5 迁移加好。）

- [ ] **Step 4: shop-profile 返回 names**

`erp_shop_profile` 的 shop dict（约 5831 行）追加：

```python
                 "store_names": shop.names or {},
```

- [ ] **Step 5: 前台 shop_detail 本地化**

`services/shop_catalog/api.py` `shop_detail`（约 344 行）：
1. 签名追加 `lang: str | None = Query(None)`。
2. 返回前本地化：

```python
    lng = _resolve_lang(request, lang)
    data["store_name"] = _localized(data.get("store_names"), lng,
                                    data.get("store_name", ""))
    data["description"] = data.get("description", "")
```

（`shop_detail` 需加 `request: Request = None` 参数以复用 `_resolve_lang`；`store_names` 是否在 `seller_shop_by_slug` 返回——需在 service_client.py 确认并补上：读 `backend/app/infra/service_client.py` 的 `seller_shop_by_slug`（约 136 行），在返回 dict 中补 `"store_names": shop.names or {}`。）

- [ ] **Step 6: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_shop_localization.py -q` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_shop_sellers.py tests/test_platform_api.py -q` — PASS（注意 test_shop_sellers 有 1 个基线失败（Kafka），忽略之）

- [ ] **Step 7: 提交**

```bash
git add services/shop_erp/api.py services/shop_catalog/api.py backend/app/infra/service_client.py backend/tests/test_shop_localization.py
git commit -m "feat(i18n): 店铺多语言（入驻 store_names + profile/前台按 lang 本地化）"
```

---

## Task 8: shopfront 店铺页 /shop/:slug

**Files:**
- Modify: `webfront/apps/shopfront/src/App.tsx`（路由）
- Create: `webfront/apps/shopfront/src/pages/ShopPage.tsx`
- Modify: `webfront/apps/shopfront/src/api/client.ts`（`getShop`）
- Modify: `webfront/apps/shopfront/src/i18n/*.ts`（键：shop.*）

- [ ] **Step 1: client 增加 getShop**

`api/client.ts` 增加：

```ts
  getShop: (slug: string) =>
    req<any>(`/v1/shop/shops/${encodeURIComponent(slug)}`).then((r) => ({
      id: r?.shop?.id ?? "",
      store_name: r?.shop?.store_name ?? "",
      store_logo: r?.shop?.store_logo ?? "",
      description: r?.shop?.description ?? "",
      product_count: r?.shop?.product_count ?? 0,
    })),
```

（响应形状以后端 `/v1/shop/shops/{slug}` 实际返回为准，读完再定。）

- [ ] **Step 2: ShopPage 组件**

创建 `webfront/apps/shopfront/src/pages/ShopPage.tsx`：

```tsx
import { useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useProducts } from "@/api/hooks";
import { useSeo } from "@/seo/useSeo";
import { Container, ProductCard, Spinner, EmptyState } from "@/components/ui";

export function ShopPage() {
  const { slug = "" } = useParams();
  const { t } = useI18n();
  const shopQ = useQuery({
    queryKey: ["shop", slug],
    queryFn: () => shopApi.getShop(slug),
    retry: false,
  });
  const { data: products, isLoading } = useProducts({ shop: slug, page_size: 60 });
  const shop = shopQ.data;

  useSeo({
    title: shop?.store_name ? `${shop.store_name} · ${t("seo.title")}` : undefined,
    description: shop?.description || undefined,
    type: "website",
  });

  if (shopQ.isLoading) {
    return <Container><div className="flex justify-center py-20"><Spinner /></div></Container>;
  }
  if (shopQ.isError || !shop) {
    return (
      <Container>
        <div className="py-20 text-center">
          <p className="text-lg text-dim">{t("shop.notFound")}</p>
        </div>
      </Container>
    );
  }
  return (
    <Container>
      <header className="flex flex-col items-center gap-3 py-10 text-center">
        {shop.store_logo && (
          <img src={shop.store_logo} alt={shop.store_name}
            className="h-16 w-16 rounded-2xl object-cover" />
        )}
        <h1 className="text-3xl font-semibold">{shop.store_name}</h1>
        {shop.description && <p className="max-w-xl text-sm text-dim">{shop.description}</p>}
        <span className="rounded-full bg-surface px-3 py-1 text-xs text-dim">
          {t("shop.productCount", { n: String(shop.product_count) })}
        </span>
      </header>
      <section className="grid grid-cols-2 gap-4 pb-16 sm:grid-cols-3 lg:grid-cols-4">
        {(products?.items ?? []).map((p) => <ProductCard key={p.id} p={p} />)}
      </section>
      {isLoading && <div className="flex justify-center py-10"><Spinner /></div>}
      {!isLoading && (products?.items ?? []).length === 0 && (
        <EmptyState title={t("shop.empty")} hint="" />
      )}
    </Container>
  );
}
```

（`Container`/`Spinner`/`EmptyState`/`ProductCard` 的 import 路径与 props 以 `components/ui.tsx` 与 `pages/shop.tsx` 现有用法为准——先读这两个文件再定稿；`useSeo` title 若重复拼接站点名则改为仅 `shop.store_name`。）

- [ ] **Step 3: 路由注册**

`App.tsx`：
1. 懒加载：`const ShopPage = lazy(() => import("@/pages/ShopPage").then((m) => ({ default: m.ShopPage })));`
2. 路由（与现有路由并列）：

```tsx
        <Route path="/shop/:slug" element={<ShopPage />} />
```

- [ ] **Step 4: i18n 键**

`en.ts` 与 `zh-CN.ts` 追加（其余语种回退 en）：

```ts
  "shop.notFound": "Shop not found",
  "shop.productCount": "{n} products in store",
  "shop.empty": "No products yet",
```
zh-CN：
```ts
  "shop.notFound": "店铺不存在",
  "shop.productCount": "在售 {n} 件商品",
  "shop.empty": "店铺暂无商品",
```

- [ ] **Step 5: 类型检查 + 构建 + 产物**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/shopfront/tsconfig.json --noEmit` — clean
Run: `npm run build:shopfront` — 成功
Run: `git add backend/app/static/store/ && git commit -m "build(shopfront): 店铺页构建产物"`

- [ ] **Step 6: 提交**

```bash
git add webfront/apps/shopfront/src/
git commit -m "feat(shopfront): 商家店铺页 /shop/:slug（多语言店名/简介 + 商品网格）"
```

---

## Task 9: SEO SSR 多语言 + hreflang

**Files:**
- Modify: `backend/app/api/routes_seo.py`
- Test: `backend/tests/test_seo.py`（追加）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_seo.py` 末尾追加（先读该文件确认现有 SSR 页测试写法与 fixture）：

```python
async def test_seo_product_page_localized(client, db_session):
    """商品 SSR 页按 ?lang= 输出本地化标题；含 hreflang。"""
    from app.domain.models import Product, Tenant, PLATFORM_TENANT_SLUG
    from sqlalchemy import select

    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    p = Product(tenant_id=pt.id, name="茶碗", price_cents=1999, stock=5,
                active=True, category_id="c1",
                names={"ja": "茶碗", "en": "Tea Bowl"})
    db_session.add(p)
    await db_session.commit()

    r = await client.get(f"/product/{p.id}")
    assert r.status_code == 200
    assert "茶碗" in r.text

    r = await client.get(f"/product/{p.id}?lang=ja")
    assert "茶碗" in r.text
    assert 'hreflang="x-default"' in r.text
    assert 'hreflang="ja"' in r.text

    r = await client.get(f"/product/{p.id}?lang=en")
    assert "Tea Bowl" in r.text
```

- [ ] **Step 2: 运行测试确认失败**

Run: `../.venv-test/bin/python -m pytest tests/test_seo.py::test_seo_product_page_localized -v`
Expected: FAIL（无 lang 参数/hreflang）

- [ ] **Step 3: _local_name/_local_desc 支持 lang**

`routes_seo.py` 修改：

```python
def _local_name(p: Product, lang: str = "") -> str:
    """商品显示名：多语言 names 优先（按 lang 归一命中），回退 name。"""
    if lang:
        from services.shop_catalog.api import _localized
        return _localized(getattr(p, "names", None), lang, p.name or "Product")
    names = p.names or {}
    return names.get("en") or names.get("zh") or p.name or "Product"


def _local_desc(p: Product, lang: str = "") -> str:
    if lang:
        from services.shop_catalog.api import _localized
        return _localized(getattr(p, "descriptions", None), lang,
                          p.description or "")
    descriptions = p.descriptions or {}
    return descriptions.get("en") or descriptions.get("zh") or p.description or ""
```

- [ ] **Step 4: product_seo_page 支持 lang**

`product_seo_page` 签名追加 `lang: str | None = Query(None)`；`name = _local_name(p)` 改为 `_local_name(p, lang)`、`desc = _local_desc(p)` 改为 `_local_desc(p, lang)`；`cat_name = cat.name if cat else ""` 改为本地化（用 `_localized(cat.names, lang, cat.name)`，import `_localized`）；hreflang 注入：在 `_ld_scripts` 前构造并在 HTML 的 `<head>` 中输出（找到页面 HTML 模板的 `<head>` 位置，在 canonical link 附近插入）：

```python
    # hreflang 交替链接（22 语 + x-default）
    href_langs = [f'<link rel="alternate" hreflang="{code}" '
                  f'href="{page_url}&lang={code}" />'
                  for code in _HREFLANG_LOCALES]
    hreflang_html = ('<link rel="alternate" hreflang="x-default" '
                     f'href="{page_url}" />' + "".join(href_langs))
```

文件顶部定义 `_HREFLANG_LOCALES = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"]`，并把 `hreflang_html` 拼进 `<head>` 输出。以该页实际 HTML 构造方式为准（读 product_seo_page 后半段，找 `<head>`/canonical 输出处插入）。

- [ ] **Step 5: category / shop / guides 页支持 lang**

- `category_seo_page`（约 802 行）：签名加 `lang`，`_local_name` 调用传 lang，分类名本地化，hreflang 同上（category 页 URL 为 `/category/{slug}`）。
- `shop_seo_page`（约 607 行）：签名加 `lang`，店名/描述本地化（`SellerShop.names`），hreflang 同上。
- `guides` 页（约 880 行）：签名加 `lang`，分类名本地化（最小改动）。

（每页只需「本地化 + hreflang 头插入」两处，不必动正文结构。若页面无 `<head>` 构造（拼接整个 HTML），找到其 `<title>` 行，把 hreflang 插在 title 前。）

- [ ] **Step 6: 运行测试确认通过 + 回归**

Run: `../.venv-test/bin/python -m pytest tests/test_seo.py -q` — PASS
Run: `../.venv-test/bin/python -m pytest tests/test_ga_shopfront.py -q` — PASS

- [ ] **Step 7: 提交**

```bash
git add backend/app/api/routes_seo.py backend/tests/test_seo.py
git commit -m "feat(seo): SSR 页按 lang 本地化标题/描述 + hreflang 交替链接"
```

---

## Task 10: ERP 店铺申请表单 store_names

**Files:**
- Modify: `webfront/apps/erp/src/api.ts`（`shopApply` body 类型）
- Modify: `webfront/apps/erp/src/pages/WebsitePage.tsx`（applyForm）

- [ ] **Step 1: api.ts body 类型**

`erpApi.shopApply`（约 376 行）body 类型追加：

```ts
    shopApply: (body: { store_name: string; store_slug?: string; store_logo?: string; description?: string; contact_email?: string; store_names?: Record<string, string> }) =>
```

- [ ] **Step 2: WebsitePage 表单**

`WebsitePage.tsx`：
1. `applyForm` state（53 行）追加 `store_names: Record<string, string>`（空对象初始）。
2. 店铺简介字段（100 行）之后追加多语言折叠区（22 语清单同 ListingPage，或复用页面已有的 LOCALES——用规范 22 语）：

```tsx
          <details className="col-span-2 rounded-lg border border-border px-3 py-2">
            <summary className="cursor-pointer text-xs text-dim">多语言店铺名（22 语，仅填需要覆盖的）</summary>
            <div className="mt-2 grid max-h-64 grid-cols-2 gap-2 overflow-y-auto">
              {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
                <label key={l} className="block text-[11px] text-dim">{l}
                  <input className={inputCls} value={applyForm.store_names[l] ?? ""}
                    onChange={(e) => setApplyForm({ ...applyForm, store_names: { ...applyForm.store_names, [l]: e.target.value } })} />
                </label>
              ))}
            </div>
          </details>
```

3. `submitApply` mutation body 透传 `store_names`（过滤空值）。

- [ ] **Step 3: 类型检查 + 构建**

Run: `cd /Users/feifei/MAP/webfront && npx tsc -p apps/erp/tsconfig.json --noEmit` — clean
Run: `npm run build:erp` — 成功

- [ ] **Step 4: 提交**

```bash
git add webfront/apps/erp/src/api.ts webfront/apps/erp/src/pages/WebsitePage.tsx
git commit -m "feat(erp): 店铺入驻表单支持多语言店名（store_names）"
```

（WIP：api.ts 有用户 WIP，用 `git add -p`。）

---

## Task 11: B4 文档定位 + 阶段 2 验证

**Files:**
- Modify: `docs/backend-api-gaps.md`（追加定位说明）

- [ ] **Step 1: 文档记录 WebsiteI18n 定位**

`docs/backend-api-gaps.md` 末尾追加一节：

```markdown
## ErpWebsiteI18n 定位（2026-08-12）

`/v1/erp/website/i18n/*` 的多语言翻译落 `ErpWebsiteI18n` 表，消费方为
商家独立渠道站点（amazon/temu 等渠道站的站点/页面文案），语种码已统一为
规范码（zh-Hant → zh-TW）。平台前台（/store/）的内容多语言由平台 CMS 实体
（阶段 3 PlatformContent）承载，不消费 ErpWebsiteI18n。
```

- [ ] **Step 2: 提交**

```bash
git add docs/backend-api-gaps.md
git commit -m "docs: ErpWebsiteI18n 消费定位说明（渠道站文案，非平台前台）"
```

- [ ] **Step 3: 后端全量回归**

Run: `cd /Users/feifei/MAP/backend && ../.venv-test/bin/python -m pytest tests -q 2>&1 | tail -3`
Expected: 仅 `tests/test_shop_sellers.py::test_shop_apply_approve_suspend_resume` 失败（基线存在，Kafka 不可用）

- [ ] **Step 4: 前端三端构建 + 产物**

Run: `cd /Users/feifei/MAP/webfront && npm run build:shopfront && npm run build:erp && npm run build:console` — 全成功
Run: `cd /Users/feifei/MAP && git add backend/app/static/store/ && git commit -m "build(shopfront): 阶段 2 构建产物"`（如有产物变化）

---

## 阶段 2 验收标准（对应 spec）

1. 下单后卖家 ERP 库存报表/在途/补货建议即时反映销量；退款/取消回补 ✓（Task 1）
2. 调拨不可转移已预留库存 ✓（Task 1）
3. ERP 商品编辑表单可人工修改任语种标题/描述；创建表单可传图片与多语 ✓（Task 3/4）
4. 分类/店铺名在前台按语言本地化 ✓（Task 5/6/7）
5. `/shop/:slug` 店铺页可访问且多语 ✓（Task 8）
6. SEO 页面标题/描述随语言，输出 hreflang ✓（Task 9）
7. WebsiteI18n 定位文档化 ✓（Task 11）
