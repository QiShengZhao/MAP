from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from MAPstore.backend.platform_services.yunexpress_client import YunExpressResponseError
from MAPstore.services.shop_erp.sandbox_fulfillment import require_sandbox_booking
from MAPstore.services.shop_erp import yunexpress_integration as integration


@pytest.mark.parametrize('is_test,config,base,accepted', [
    (True, '{"sandbox_only":true}', 'https://openapi-sbx.yunexpress.cn', True),
    (False, '{"sandbox_only":true}', 'https://openapi-sbx.yunexpress.cn', False),
    (True, '{}', 'https://openapi-sbx.yunexpress.cn', False),
    (True, '{"sandbox_only":"true"}', 'https://openapi-sbx.yunexpress.cn', False),
    (True, '{"sandbox_only":true}', 'https://openapi.yunexpress.cn', False),
])
def test_test_orders_cannot_cross_into_live_carriers(monkeypatch, is_test, config, base, accepted):
    monkeypatch.setenv('YUNEXPRESS_API_BASE', base)
    carrier = SimpleNamespace(api_type='yunexpress', config=config)
    if accepted:
        require_sandbox_booking({'is_test': is_test}, carrier)
    else:
        with pytest.raises(HTTPException):
            require_sandbox_booking({'is_test': is_test}, carrier)


@pytest.mark.asyncio
@pytest.mark.parametrize('status,code,not_found', [
    (400, '02039006', True), (200, '02039006', True),
    (400, 'other', False), (401, '02039006', False), (503, '', False),
])
async def test_only_confirmed_not_found_allows_initial_create(monkeypatch, status, code, not_found):
    class Client:
        async def order_info(self, reference):
            raise YunExpressResponseError('provider error', status_code=status, provider_code=code)
        async def close(self):
            pass
    async def client():
        return Client()
    monkeypatch.setattr(integration, '_new_client', client)
    if not_found:
        assert await integration.recover_yunexpress_waybill('order-1') == ''
    else:
        with pytest.raises(YunExpressResponseError):
            await integration.recover_yunexpress_waybill('order-1')


@pytest.mark.asyncio
async def test_explicit_sandbox_batch_stays_out_of_physical_handover(db_session, monkeypatch):
    from contextlib import asynccontextmanager
    from MAPstore.backend.domain.erp_models import ErpCarrier
    from MAPstore.runtime.auth import AuthContext
    from MAPstore.services.shop_erp import api

    monkeypatch.setenv('YUNEXPRESS_API_BASE', 'https://openapi-sbx.yunexpress.cn')
    carrier = ErpCarrier(tenant_id='sandbox-seller', code='sandbox', name='Sandbox',
                         api_type='yunexpress', config='{"sandbox_only":true}')
    db_session.add(carrier)
    await db_session.commit()
    order = {'id': 'sandbox-order', 'order_no': 'SHOP-SANDBOX', 'is_test': True,
             'status': 'paid', 'items': [{'id':'sandbox-item', 'product_id':'sandbox-product', 'qty':1}]}

    async def tenant_orders(*args, **kwargs):
        return [order]
    async def detail(order_id, tenant_id, **kwargs):
        assert tenant_id == 'sandbox-seller'
        return order
    @asynccontextmanager
    async def session(*args):
        yield db_session
    async def product(**kwargs):
        return {'id':'sandbox-product', 'tenant_id':'sandbox-seller', 'sale_policy':{'kind':'physical'}}
    monkeypatch.setattr(api.catalog_client, 'product', product)
    monkeypatch.setattr(api.erp_order_client, 'tenant_orders', tenant_orders)
    monkeypatch.setattr(api.erp_order_client, 'order_detail', detail)
    monkeypatch.setattr(api, 'session_for', session)
    auth = AuthContext(user_id='sandbox-operator', tenant_id='sandbox-seller', role='admin')
    body = dict(order_ids=[order['id']], carrier=carrier.id)
    with pytest.raises(HTTPException, match='orders not shippable'):
        await api.create_fulfillment_batch(api.BatchCreate(**body), auth, db_session)
    result = await api.create_fulfillment_batch(api.BatchCreate(**body, sandbox=True), auth, db_session)
    assert result['order_count'] == 1
    with pytest.raises(HTTPException, match='physical stock handover'):
        await api.ship_batch(result['id'], api.ShipIn(), auth, db_session)
