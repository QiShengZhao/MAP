"""平台内容实体（banner/公告/CMS 页）测试。"""
import pytest
from sqlalchemy import select

from app.domain.models import User

pytestmark = pytest.mark.asyncio


async def _padm(client, db_session, email="content-adm@x.com"):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "content-adm"})
    u = await db_session.scalar(select(User).where(User.email == email))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_platform_content_crud_and_public(client, db_session):
    h = await _padm(client, db_session)

    r = await client.post("/v1/platform/content", headers=h, json={
        "content_type": "announcement", "handle": "global-shipping",
        "titles": {"en": "Free shipping over $50", "zh-CN": "满 50 美元免运费"},
        "bodies": {}, "sort_order": 1, "active": True})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]

    r = await client.post("/v1/platform/content", headers=h, json={
        "content_type": "banner", "handle": "spring", "image_url": "https://x/b.png",
        "link_url": "/collection/sale", "sort_order": 0, "active": True})
    assert r.status_code == 200

    r = await client.post("/v1/platform/content", headers=h, json={
        "content_type": "cms_page", "handle": "about-new",
        "titles": {"en": "New About", "zh-CN": "新关于页"},
        "bodies": {"en": "Paragraph one\n\nParagraph two",
                   "zh-CN": "第一段\n\n第二段"}, "active": True})
    assert r.status_code == 200

    # 列表 + 类型筛选
    r = await client.get("/v1/platform/content", headers=h)
    assert r.status_code == 200 and len(r.json()["items"]) == 3
    r = await client.get("/v1/platform/content?type=banner", headers=h)
    assert len(r.json()["items"]) == 1

    # 前台只读（带 lang 本地化）
    r = await client.get("/v1/shop/content?type=announcement&lang=zh-CN")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items[0]["title"] == "满 50 美元免运费"

    r = await client.get("/v1/shop/content?type=cms_page&lang=en")
    page = r.json()["items"][0]
    assert page["handle"] == "about-new"
    assert page["title"] == "New About"
    assert "Paragraph two" in page["body"]

    # 停用后前台不可见
    r = await client.put(f"/v1/platform/content/{cid}", headers=h,
                         json={"active": False})
    assert r.status_code == 200
    r = await client.get("/v1/shop/content?type=announcement")
    assert r.json()["items"] == []

    # 删除
    r = await client.delete(f"/v1/platform/content/{cid}", headers=h)
    assert r.status_code == 200
