"""Public merchant discovery must preserve approval, privacy and tenant scope."""
from MAPstore.services.shop_catalog import api


async def test_directory_filters_pages_and_scopes_counts(monkeypatch):
    rows = [
        dict(id=str(i), tenant_id=f'tenant-{i}', store_slug=f'store-{i}',
             store_name=name, status=status, commission_rate_bps=1234,
             contact_email='internal@example.test')
        for i, (name, status) in enumerate([
            ('Zulu', 'active'), ('Alpha', 'active'), ('Closed', 'suspended'),
            ('Pending', 'pending'), ('Beta', 'active')])
    ]
    async def list_active(db):
        return rows
    scopes = []
    async def bind(db, tenant_id):
        scopes.append(tenant_id)
    class DB:
        async def scalar(self, statement):
            assert scopes[-1] in statement.compile().params.values()
            return 7
    monkeypatch.setattr(api.platform_client, 'list_active_seller_shops', list_active)
    monkeypatch.setattr(api, 'set_tenant_context', bind)
    db = DB()
    result = await api.list_shops(q='', page=2, page_size=1, lang='en', request=None, db=db)
    assert result['total'] == 3
    assert scopes == ['tenant-4']  # only the selected page is counted
    assert result['shops'][0]['store_name'] == 'Beta'
    assert result['shops'][0]['product_count'] == 7
    assert 'commission_rate_bps' not in result['shops'][0]
    assert 'contact_email' not in result['shops'][0]
    result = await api.list_shops(q=' STORE-0 ', page=1, page_size=24, lang='en', request=None, db=db)
    assert result['total'] == 1
    assert result['shops'][0]['store_name'] == 'Zulu'
    scopes.clear()
    result = await api.list_shops(q='', page=10, page_size=24, lang='en', request=None, db=db)
    assert result['shops'] == []
    assert scopes == []
    # Buyer-facing decoration must not mutate internal RPC/cache objects.
    assert all('product_count' not in row for row in rows)


async def test_detail_binds_tenant_before_count_and_hides_private_fields(monkeypatch):
    calls = []
    async def by_slug(slug, db):
        return dict(exists=True, id='shop', tenant_id='seller', store_slug=slug,
                    store_name='Store', status='active', commission_rate_bps=100,
                    contact_email='internal@example.test')
    async def bind(db, tenant_id):
        calls.append(tenant_id)
    class DB:
        async def scalar(self, statement):
            assert calls == ['seller']
            return 2
    monkeypatch.setattr(api.platform_client, 'seller_shop_by_slug', by_slug)
    monkeypatch.setattr(api, 'set_tenant_context', bind)
    result = await api.shop_detail('store', lang='en', request=None, db=DB())
    assert result['shop']['product_count'] == 2
    assert 'commission_rate_bps' not in result['shop']
    assert 'contact_email' not in result['shop']
