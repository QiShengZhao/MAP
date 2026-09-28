"""Account separation through real auth and split-domain HTTP routing."""
from sqlalchemy import select
from thor.domain.models import Tenant, TenantMember, User, PLATFORM_TENANT_SLUG
from test_support_desk import account


async def test_manager_cannot_operate_store(client, db_session):
    uid, tid, headers = await account(client, db_session, 'erp-manager', platform=True)
    session = await client.post('/v1/auth/erp-session', headers=headers, json={})
    assert session.status_code == 200, session.text
    assert session.json()['account_type'] == 'platform_manager'
    assert session.json()['tenants'] == []
    for path in ['/v1/erp/products', '/v1/erp/marketing/overview', '/v1/support/desk/tickets?scope=store']:
        r = await client.get(path, headers=headers)
        assert r.status_code == 403, (path, r.text)
    assert (await client.get('/v1/support/desk/tickets?scope=platform', headers=headers)).status_code == 200
    for path in ['/v1/platform/products', '/v1/platform/coupons', '/v1/platform/orders/unknown/ship']:
        r = await client.post(path, headers=headers, json={})
        assert r.status_code == 403, (path, r.text)


async def test_self_account_is_fixed_to_self_store(client, db_session):
    uid, personal_tid, headers = await account(client, db_session, 'erp-self')
    tenant = Tenant(name='Platform store', slug=PLATFORM_TENANT_SLUG,
                    commerce_kind='self_operated')
    db_session.add(tenant)
    await db_session.flush()
    db_session.add(TenantMember(user_id=uid, tenant_id=tenant.id, role='owner'))
    await db_session.commit()
    r = await client.post('/v1/auth/erp-session', headers=headers, json={})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['account_type'] == 'self_operated'
    assert data['tenant_id'] == tenant.id
    assert [t['id'] for t in data['tenants']] == [tenant.id]
    self_headers = {'Authorization': 'Bearer ' + data['access_token']}
    assert (await client.post('/v1/auth/erp-session', headers=self_headers, json={'tenant_id': personal_tid})).status_code == 403
    assert (await client.get('/v1/support/desk/tickets', headers=headers)).status_code == 403
    assert (await client.get('/v1/support/desk/tickets', headers=self_headers)).status_code == 200
    assert (await client.get('/v1/support/desk/tickets?scope=platform', headers=self_headers)).status_code == 403
    assert (await client.get('/v1/platform/shops', headers=self_headers)).status_code == 403


async def test_merchant_membership_revocation_is_live(client, db_session):
    uid, tid, headers = await account(client, db_session, 'erp-merchant')
    _, other_tid, _ = await account(client, db_session, 'erp-other')
    r = await client.post('/v1/auth/erp-session', headers=headers, json={})
    assert r.status_code == 200, r.text
    assert r.json()['account_type'] == 'merchant'
    assert (await client.post('/v1/auth/erp-session', headers=headers, json={'tenant_id': other_tid})).status_code == 403
    member = await db_session.scalar(select(TenantMember).where(TenantMember.user_id == uid, TenantMember.tenant_id == tid))
    await db_session.delete(member)
    await db_session.commit()
    assert (await client.get('/v1/support/desk/tickets', headers=headers)).status_code == 403


async def test_removed_platform_flag_cannot_restore_management_scope(client, db_session, redis):
    uid, tid, headers = await account(client, db_session, 'erp-demoted', platform=True)
    from thor.security.access_denial import deny_platform_admin, allow_platform_admin
    await deny_platform_admin(redis, uid)
    assert (await client.post('/v1/auth/erp-session', headers=headers, json={})).status_code == 403
    assert (await client.get('/v1/support/desk/tickets?scope=platform', headers=headers)).status_code == 403
    await allow_platform_admin(redis, uid)
    user = await db_session.get(User, uid)
    user.is_platform_admin = False
    await db_session.commit()
    assert (await client.get('/v1/support/desk/tickets?scope=platform', headers=headers)).status_code == 403


async def test_store_products_remain_isolated(client, db_session):
    self_user, self_tid, self_headers = await account(client, db_session, 'self-products')
    tenant = await db_session.get(Tenant, self_tid)
    tenant.slug = PLATFORM_TENANT_SLUG
    tenant.commerce_kind = 'self_operated'
    await db_session.commit()
    _, other_tid, other_headers = await account(client, db_session, 'merchant-products')
    product = await client.post('/v1/erp/products', headers=self_headers,
        json={'name': 'Self draft', 'active': False})
    assert product.status_code == 200, product.text
    product_id = product.json().get('product', product.json())['id']
    assert (await client.get(f'/v1/erp/products/{product_id}', headers=other_headers)).status_code == 404
    assert (await client.get(f'/v1/erp/products/{product_id}', headers=self_headers)).status_code == 200


async def test_identity_outage_fails_closed(client, db_session, monkeypatch):
    from fastapi import HTTPException
    from thor.platform.infra.service_client import platform_client
    _, _, headers = await account(client, db_session, 'identity-outage')
    async def unavailable(*args, **kwargs):
        raise HTTPException(503, 'identity unavailable')
    monkeypatch.setattr(platform_client, 'erp_identity', unavailable)
    assert (await client.get('/v1/erp/products', headers=headers)).status_code == 503
    assert (await client.get('/v1/support/desk/tickets', headers=headers)).status_code == 503


async def test_legacy_support_cannot_reactivate_other_store_for_self_account(client, db_session):
    from test_support_desk import seed
    buyer = await account(client, db_session, 'legacy-self-buyer')
    operator = await account(client, db_session, 'legacy-self-operator')
    ticket, _ = await seed(db_session, buyer, operator)
    self_tenant = Tenant(name='Self store', slug=PLATFORM_TENANT_SLUG,
                         commerce_kind='self_operated')
    db_session.add(self_tenant)
    await db_session.flush()
    db_session.add(TenantMember(user_id=operator[0], tenant_id=self_tenant.id, role='owner'))
    await db_session.commit()
    assert (await client.get(f'/v1/support/tickets/{ticket.id}', headers=operator[2])).status_code == 404
    assert (await client.get(f'/v1/support/tickets/{ticket.id}', headers=buyer[2])).status_code == 200


async def test_public_registration_cannot_claim_self_store_identity(client, db_session):
    response = await client.post('/v1/auth/register', json={
        'email': 'reserved-name@example.com', 'password': 'Str0ng!Passw0rd', 'tenant_name': 'Platform'})
    assert response.status_code == 201, response.text
    login = await client.post('/v1/auth/login', json={
        'email': 'reserved-name@example.com', 'password': 'Str0ng!Passw0rd'})
    headers = {'Authorization': 'Bearer ' + login.json()['access_token']}
    identity = await client.post('/v1/auth/erp-session', json={}, headers=headers)
    assert identity.json()['account_type'] == 'merchant'
    assert (await client.post('/v1/auth/tenants', headers=headers,
        json={'name': 'Self impersonation', 'slug': PLATFORM_TENANT_SLUG})).status_code == 422
