"""上架商品的合规守卫：结构化证书、UN38.3 兜底、以及文案里的认证声明。"""


async def _admin(client, db_session):
    from test_shop import _make_admin

    return await _make_admin(client, db_session)


def _cert(type_="UN38.3", number="UN38-TEST-001", expires="2099-12-31",
          markets=("US", "EU")) -> dict:
    return {"type": type_, "number": number, "expires_at": expires,
            "markets": list(markets)}


async def test_compliance_required_product_needs_structured_certifications(
        client, db_session):
    from test_shop import _make_admin

    headers = await _make_admin(client, db_session)
    payload = {
        "name": "测试移动电源",
        "price_cents": 1999,
        "stock": 10,
        "payment_provider": "stripe",
        "category_id": "c1",
        "compliance_required": True,
        "battery": True,
        "active": True,
    }

    rejected = await client.post(
        "/v1/platform/products", headers=headers, json=payload)
    assert rejected.status_code == 400
    assert "UN38.3" in rejected.json()["detail"]

    payload["certifications"] = [
        {
            "type": "UN38.3",
            "number": "UN38-TEST-001",
            "expires_at": "2027-12-31",
            "markets": ["US", "EU"],
        }
    ]
    accepted = await client.post(
        "/v1/platform/products", headers=headers, json=payload)
    assert accepted.status_code == 200
    assert accepted.json()["certifications"][0]["type"] == "UN38.3"


async def test_marketing_claim_without_certificate_is_rejected(
        client, db_session):
    """描述写着 CE/FCC 认证但一张证书都没有 —— 这是虚假宣传，不该能上架。

    合规守卫原本只在 compliance_required=true 时生效，而没证书的商品只能保持
    false，于是虚假声明反而是唯一保存得下来的状态。
    """
    headers = await _admin(client, db_session)
    payload = {
        "name": "Portable Power Bank 10000mAh",
        "description": "Slim power bank with PD fast charging. CE/FCC certified.",
        "price_cents": 999, "stock": 10, "active": True,
        "category_id": "c1",
    }

    rejected = await client.post(
        "/v1/platform/products", headers=headers, json=payload)
    assert rejected.status_code == 400
    detail = rejected.json()["detail"]
    assert "CE" in detail and "FCC" in detail

    # 补上证书后同一份文案即可上架
    payload["certifications"] = [_cert("CE", "CE-001"), _cert("FCC", "FCC-001")]
    accepted = await client.post(
        "/v1/platform/products", headers=headers, json=payload)
    assert accepted.status_code == 200, accepted.text
    assert {c["type"] for c in accepted.json()["certifications"]} == {"CE", "FCC"}


async def test_partial_certificate_still_flags_the_missing_mark(
        client, db_session):
    headers = await _admin(client, db_session)
    r = await client.post("/v1/platform/products", headers=headers, json={
        "name": "Wall Charger", "description": "CE and FCC compliant charger.",
        "price_cents": 599, "stock": 5, "active": True,
        "category_id": "c1",
        "certifications": [_cert("CE", "CE-002")]})
    assert r.status_code == 400
    detail = r.json()["detail"]
    missing = detail.split("marks: ", 1)[1].split(";", 1)[0]
    assert missing == "FCC"      # 已持有的 CE 不该再被报缺


async def test_claim_guard_does_not_fire_on_ordinary_words(client, db_session):
    """CE 是两个字母，不能把 ICE / PIECE 这类普通词当成认证声明。"""
    headers = await _admin(client, db_session)
    r = await client.post("/v1/platform/products", headers=headers, json={
        "name": "Ice Cube Tray 12-Piece Set",
        "description": "Silicone ice cube trays, 12 pieces, dishwasher safe.",
        "price_cents": 799, "stock": 40, "active": True,
        "category_id": "c1"})
    assert r.status_code == 200, r.text


async def test_claim_guard_skips_unlisted_drafts(client, db_session):
    """下架草稿允许保留待核实的文案，上架时才卡住。"""
    headers = await _admin(client, db_session)
    draft = await client.post("/v1/platform/products", headers=headers, json={
        "name": "Draft Lamp", "description": "RoHS compliant desk lamp.",
        "price_cents": 1299, "stock": 3, "active": False})
    assert draft.status_code == 200

    listed = await client.put(
        f"/v1/platform/products/{draft.json()['id']}", headers=headers, json={
            "name": "Draft Lamp", "description": "RoHS compliant desk lamp.",
            "price_cents": 1299, "stock": 3, "active": True,
            "category_id": "c1"})
    assert listed.status_code == 400
    assert "ROHS" in listed.json()["detail"]


async def test_un38_3_certificate_type_is_normalized(client, db_session):
    """录入写成 `UN 38.3` / `un38-3` 也要认，否则电池商品照样卡死。"""
    headers = await _admin(client, db_session)
    r = await client.post("/v1/platform/products", headers=headers, json={
        "name": "Battery Pack", "description": "Rechargeable pack.",
        "price_cents": 1999, "stock": 8, "active": True,
        "category_id": "c1",
        "compliance_required": True, "battery": True,
        "certifications": [_cert("UN 38.3", "UN-TEST-9")]})
    assert r.status_code == 200, r.text


async def test_expired_certificate_blocks_listing(client, db_session):
    headers = await _admin(client, db_session)
    r = await client.post("/v1/platform/products", headers=headers, json={
        "name": "Old Cert Router", "description": "Wi-Fi router.",
        "price_cents": 4999, "stock": 4, "active": True,
        "category_id": "c1",
        "compliance_required": True,
        "certifications": [_cert("FCC", "FCC-OLD", expires="2020-01-01")]})
    assert r.status_code == 400
    assert "expired" in r.json()["detail"]


async def test_console_product_form_can_actually_enter_certificates(client):
    """合规字段没有录入界面，运营就只能把 compliance_required 留成 false。"""
    js = (await client.get("/js/platform.js")).text
    assert "function certificationsEditor(" in js
    form = js.split("function productDlg(", 1)[1].split("\n  /* 运费分区", 1)[0]
    for key in ("compliance_required:", "battery:", "certifications:"):
        assert key in form, key


async def test_console_product_form_does_not_wipe_untouched_fields(client):
    """PUT 是整体覆盖：表单不回传的字段会被 ProductIn 的默认值清空。"""
    js = (await client.get("/js/platform.js")).text
    form = js.split("function productDlg(", 1)[1].split("\n  /* 运费分区", 1)[0]
    for key in ("category_id:", "safety_stock:", "option_names:"):
        assert key in form, key


def test_audit_script_flags_translated_claims():
    """守卫只在保存时生效，历史商品要靠离线扫描——译文里的声明同样要抓到。"""
    from MAPstore.backend.domain.catalog_models import Product
    from scripts.audit_cert_claims import claims_without_certificate

    p = Product(name="Power Bank", description="Slim power bank.",
                descriptions={"zh-CN": "纤薄移动电源，CE/FCC 认证。",
                              "de": "Schlanke Powerbank."},
                certifications=[])
    found = claims_without_certificate(p)
    assert {lang: sorted(m) for lang, m in found.items()} == {
        "zh-CN": ["CE", "FCC"]}

    p.certifications = [{"type": "CE"}, {"type": "fcc"}]
    assert claims_without_certificate(p) == {}
