"""平台商品上架校验测试。"""
from sqlalchemy import select

from app.domain.models import User


async def _padm_headers(client, db_session):
    """注册用户 → 标记平台管理员 → 登录取 token（沿用 test_platform_admin_auth 模式）。"""
    cred = {"email": "plat-listing@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": "plat-listing"})
    user = await db_session.scalar(select(User).where(User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_platform_product_listing_validation(client, db_session):
    h = await _padm_headers(client, db_session)
    r = await client.post("/v1/platform/products", headers=h,
                          json={"name": "零元上架", "price_cents": 0,
                                "active": True})
    assert r.status_code == 422
    r = await client.post("/v1/platform/products", headers=h,
                          json={"name": "无分类上架", "price_cents": 100,
                                "active": True})
    assert r.status_code == 422
    r = await client.post("/v1/platform/products", headers=h,
                          json={"name": "合规上架", "price_cents": 100,
                                "category_id": "c1", "active": True})
    assert r.status_code == 200
