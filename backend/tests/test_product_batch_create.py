"""批量创建商品接口（/v1/platform/products/batch-create）测试。"""


async def _create(client, db_session, items):
    from test_shop import _make_admin

    headers = await _make_admin(client, db_session)
    return await client.post("/v1/platform/products/batch-create",
                             headers=headers, json={"items": items})


async def test_batch_create_products_with_variants(client, db_session):
    r = await _create(client, db_session, [
        {"data": {"name": "批量新商品 A", "price_cents": 1999,
                  "stock": 50, "weight_g": 200,
                  "payment_provider": "stripe", "category_id": "c1"}},
        {"data": {"name": "批量新商品 B", "price_cents": 999,
                  "stock": 0, "weight_g": 100,
                  "payment_provider": "stripe",
                  "option_names": ["Color"], "category_id": "c1"},
         "variants": [
             {"sku": "B-BK", "options": {"Color": "Black"},
              "price_cents": 999, "stock": 30},
             {"sku": "B-RD", "options": {"Color": "Red"},
              "price_cents": 1099, "stock": 20},
         ]},
    ])
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert len(results) == 2
    assert all(x["ok"] for x in results)

    # 有规格的商品主档 stock 置 0，库存下沉到规格层
    p_a = results[0]["product"]
    p_b = results[1]["product"]
    assert p_a["stock"] == 50
    assert p_b["stock"] == 0
    assert p_b["option_names"] == ["Color"]
    assert [v["sku"] for v in results[1]["variants"]] == ["B-BK", "B-RD"]
    assert results[1]["variants"][0]["stock"] == 30

    # 列表确认已落库
    lst = await client.get("/v1/platform/products",
                           headers=await _admin_headers(client, db_session))
    names = [p["name"] for p in lst.json()["products"]]
    assert "批量新商品 A" in names and "批量新商品 B" in names


async def test_batch_create_partial_failure(client, db_session):
    # 一条合法 + 一条缺 name（校验失败），失败项不影响成功项
    r = await _create(client, db_session, [
        {"data": {"name": "批量商品 OK", "price_cents": 100,
                  "category_id": "c1"}},
        {"data": {"price_cents": 200}},
    ])
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert results[0]["ok"] is True
    assert results[1]["ok"] is False
    assert "name" in results[1]["error"]

    lst = await client.get("/v1/platform/products",
                           headers=await _admin_headers(client, db_session))
    names = [p["name"] for p in lst.json()["products"]]
    assert "批量商品 OK" in names


async def test_batch_create_with_translations(client, db_session):
    # 上品时携带多语言文案，创建后管理端可读回，公开接口按语言匹配
    r = await _create(client, db_session, [
        {"data": {"name": "Wireless Charger", "price_cents": 1999,
                  "stock": 30, "payment_provider": "stripe",
                  "category_id": "c1",
                  "description": "Fast charging pad",
                  "names": {"ja": "ワイヤレス充電器",
                             "fr": "Chargeur sans fil"},
                  "descriptions": {"ja": "急速充電パッド"}}},
    ])
    assert r.status_code == 200, r.text
    result = r.json()["results"][0]
    assert result["ok"] is True
    assert result["product"]["names"]["ja"] == "ワイヤレス充電器"
    assert result["product"]["descriptions"]["ja"] == "急速充電パッド"

    # 公开商城接口按语言匹配，缺失语种回落英文
    pid = result["product"]["id"]
    ja = (await client.get(f"/v1/shop/products/{pid}?lang=ja")).json()
    assert ja["name"] == "ワイヤレス充電器"
    assert ja["description"] == "急速充電パッド"
    fr = (await client.get(f"/v1/shop/products/{pid}?lang=fr")).json()
    assert fr["name"] == "Chargeur sans fil"
    assert fr["description"] == "Fast charging pad"  # 描述无法语，回落英文主档


async def test_batch_create_duplicate_sku(client, db_session):
    r = await _create(client, db_session, [
        {"data": {"name": "重复SKU商品", "price_cents": 100,
                  "stock": 0, "option_names": ["Color"],
                  "category_id": "c1"},
         "variants": [
             {"sku": "DUP-SKU", "options": {"Color": "Black"}, "stock": 5},
         ]},
    ])
    assert r.json()["results"][0]["ok"] is True

    # 同一租户下 SKU 唯一：再次创建同 SKU 失败，且不残留半成品商品
    r2 = await _create(client, db_session, [
        {"data": {"name": "重复SKU商品2", "price_cents": 100,
                  "stock": 0, "option_names": ["Color"],
                  "category_id": "c1"},
         "variants": [
             {"sku": "DUP-SKU", "options": {"Color": "Red"}, "stock": 5},
         ]},
    ])
    results = r2.json()["results"]
    assert results[0]["ok"] is False
    assert "sku already exists" in results[0]["error"]

    lst = await client.get("/v1/platform/products",
                           headers=await _admin_headers(client, db_session))
    names = [p["name"] for p in lst.json()["products"]]
    assert "重复SKU商品2" not in names  # 失败项已回滚，未残留


async def _admin_headers(client, db_session):
    from test_shop import _make_admin

    return await _make_admin(client, db_session)
