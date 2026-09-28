"""YunExpress client contract tests; every request uses an in-memory transport."""
import base64
import hashlib
import hmac
import json
from types import SimpleNamespace

import httpx
import pytest

from MAPstore.services.shop_erp.yunexpress_client import (
    CREATE_ORDER_PATH,
    YunExpressClient,
    YunExpressConfigurationError,
    YunExpressResponseError,
    build_signature,
    yunexpress_setting,
)

pytestmark = pytest.mark.asyncio


def _client(handler):
    transport = httpx.MockTransport(handler)
    return YunExpressClient(
        app_id="app-id", app_secret="app-secret", source_key="source-key",
        transport=transport, token_safety_seconds=0,
        wall_clock=lambda: 1_700_000_000, clock=lambda: 10.0)


def _valid_booking_payload():
    return {
        "service_product_code": "YUN-TEST",
        "currency": "USD",
        "receiver": {
            "name": "Jane", "phone": "+12025550123", "country": "US",
            "state": "CA", "city": "Los Angeles",
            "line1": "1 Main Street", "line2": "Unit 2", "zip": "90001",
        },
        "items": [{
            "product_name": "Widget", "qty": 2,
            "unit_price_cents": 500, "unit_weight_g": 200,
        }],
    }


async def test_from_settings_prefers_environment_and_supports_old_config(
        monkeypatch):
    old_config = SimpleNamespace()
    monkeypatch.setenv("YUNEXPRESS_APP_ID", "env-app-id")
    monkeypatch.setenv("YUNEXPRESS_APP_SECRET", "env-app-secret")
    monkeypatch.setenv("YUNEXPRESS_SOURCE_KEY", "env-source-key")
    monkeypatch.setenv("YUNEXPRESS_API_BASE", "https://openapi-sbx.yunexpress.cn")

    client = YunExpressClient.from_settings(old_config)
    try:
        assert client.app_id == "env-app-id"
        assert client.app_secret == "env-app-secret"
        assert client.source_key == "env-source-key"
        assert yunexpress_setting(old_config, "YUNEXPRESS_APP_ID") == "env-app-id"
    finally:
        await client.close()


def test_signature_matches_provider_canonical_string():
    expected = base64.b64encode(hmac.new(
        b"app-secret",
        b"body={\"x\":1}&date=1700000000000&method=POST&uri=/v1/test",
        hashlib.sha256,
    ).digest()).decode("ascii")
    assert build_signature(
        app_secret="app-secret", body='{"x":1}',
        timestamp_ms="1700000000000", method="post", uri="/v1/test",
    ) == expected


def test_get_signature_omits_empty_body_field():
    expected = base64.b64encode(hmac.new(
        b"app-secret",
        b"date=1700000000000&method=GET&uri=/v1/basic-data/countries/getlist",
        hashlib.sha256,
    ).digest()).decode("ascii")
    assert build_signature(
        app_secret="app-secret", body="", timestamp_ms="1700000000000",
        method="GET", uri="/v1/basic-data/countries/getlist") == expected


async def test_token_is_cached_and_read_only_calls_are_signed():
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/oauth2/token"):
            assert json.loads(request.content) == {
                "grantType": "client_credentials", "appId": "app-id",
                "appSecret": "app-secret", "sourceKey": "source-key",
            }
            return httpx.Response(200, json={"accessToken": "access-1", "expiresIn": 7200})
        assert request.headers["token"] == "access-1"
        assert request.headers["date"] == "1700000000000"
        assert request.headers["sign"] == build_signature(
            app_secret="app-secret", body="", timestamp_ms="1700000000000",
            method="GET", uri=request.url.raw_path.decode(),
        )
        return httpx.Response(200, json={"success": True, "data": []})

    client = _client(handler)
    try:
        assert await client.countries() == {"success": True, "data": []}
        assert await client.products() == {"success": True, "data": []}
    finally:
        await client.close()
    assert [request.url.path for request in calls] == [
        "/openapi/oauth2/token", "/v1/basic-data/countries/getlist",
        "/v1/basic-data/products/getlist",
    ]


async def test_destination_product_lookup_normalizes_country_and_signs_query():
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(
                200, json={"accessToken": "access-1", "expiresIn": 7200})
        assert request.url.path == "/v1/basic-data/products/getlist"
        assert dict(request.url.params) == {"country_code": "US"}
        assert request.headers["sign"] == build_signature(
            app_secret="app-secret", body="", timestamp_ms="1700000000000",
            method="GET",
            uri="/v1/basic-data/products/getlist?country_code=US",
        )
        return httpx.Response(200, json={"success": True, "detail": []})

    client = _client(handler)
    try:
        assert await client.products_for_country(" us ") == {
            "success": True, "detail": []}
    finally:
        await client.close()

    assert [request.url.path for request in calls] == [
        "/openapi/oauth2/token", "/v1/basic-data/products/getlist",
    ]


@pytest.mark.parametrize("country", [None, "", "USA", "U1", "US?debug=1", True])
async def test_destination_product_lookup_rejects_invalid_country_before_io(country):
    calls = []

    def handler(request):
        calls.append(request)
        raise AssertionError("invalid country must not reach YunExpress")

    client = _client(handler)
    try:
        with pytest.raises(ValueError, match="country_code must be ISO alpha-2"):
            await client.products_for_country(country)
    finally:
        await client.close()

    assert calls == []


async def test_create_order_is_idempotent_by_caller_reference_and_requires_waybill():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        assert request.url.path == CREATE_ORDER_PATH
        body = json.loads(request.content)
        assert body["customer_order_number"] == "local-order-42"
        return httpx.Response(200, json={"success": True,
                                         "data": {"waybillNumber": "YT123"}})

    client = _client(handler)
    try:
        result = await client.create_order(
            "local-order-42", _valid_booking_payload())
    finally:
        await client.close()
    assert result == {
        "caller_reference": "local-order-42",
        "waybill_number": "YT123",
        "tracking_number": "YT123",
    }
    assert len(seen) == 2

    def no_waybill(request):
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        return httpx.Response(200, json={"success": True, "data": {}})

    client = _client(no_waybill)
    try:
        with pytest.raises(YunExpressResponseError, match="waybill"):
            await client.create_order(
                "local-order-42", _valid_booking_payload())
    finally:
        await client.close()


async def test_create_order_maps_erp_shape_to_documented_package_contract():
    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        body = json.loads(request.content)
        assert body["product_code"] == "YUN-TEST"
        assert "service_product_code" not in body and "items" not in body
        assert body["receiver"]["address_lines"] == ["1 Main Street", "Unit 2"]
        assert body["declaration_info"][0]["name_en"] == "Widget"
        assert body["declaration_info"][0]["quantity"] == 2
        assert body["declaration_info"][0]["unit_price"] == 5.0
        assert body["declaration_info"][0]["currency"] == "USD"
        assert body["declaration_info"][0]["unit_weight"] == 0.2
        assert body["packages"] == [{"weight": 0.4, "weight_unit": "KG"}]
        return httpx.Response(200, json={"success": True, "data": {"waybill_number": "YT99"}})

    client = _client(handler)
    try:
        result = await client.create_order(
            order_no="local-erp-1",
            payload={**_valid_booking_payload(),
                     "internal_only": "discard-me"},
        )
    finally:
        await client.close()
    assert result["waybill_number"] == "YT99"


@pytest.mark.parametrize("mutation,match", [
    (lambda p: (p["receiver"].pop("line1"),
                p["receiver"].pop("line2")), "address_lines"),
    (lambda p: p.update(items=[]), "declaration_info"),
    (lambda p: p.pop("currency"), "currency"),
    (lambda p: p["items"][0].pop("unit_price_cents"), "unit_price"),
    (lambda p: p["items"][0].pop("unit_weight_g"), "unit_weight"),
])
async def test_create_order_rejects_incomplete_authoritative_facts_before_io(
        mutation, match):
    calls = []

    def handler(request):
        calls.append(request)
        raise AssertionError("invalid payload must not reach YunExpress")

    payload = _valid_booking_payload()
    mutation(payload)
    client = _client(handler)
    try:
        with pytest.raises(ValueError, match=match):
            await client.create_order("local-order-42", payload)
    finally:
        await client.close()
    assert calls == []


async def test_order_label_cancel_and_track_have_strict_paths_and_normalized_output():
    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        if request.url.path.endswith("/order/info/get"):
            return httpx.Response(200, json={"data": {"waybill_number": "YT1"}})
        if request.url.path.endswith("/order/label/get"):
            return httpx.Response(200, json={"data": {"base64String": "JVBE"}})
        if request.url.path.endswith("/order/cancel"):
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"data": {"events": [
            {"status": "IN_TRANSIT", "event_time": "2026-01-01T00:00:00Z",
             "city": "Shenzhen", "message": "departed"},
        ]}})

    client = _client(handler)
    try:
        assert (await client.get_order_info("local-1"))["waybill_number"] == "YT1"
        assert (await client.get_label("YT1"))["label"] == "JVBE"
        assert (await client.cancel_order("local-1"))["cancelled"] is True
        assert (await client.track("YT1"))["events"][0]["status"] == "IN_TRANSIT"
    finally:
        await client.close()


async def test_domain_allowlist_and_errors_never_echo_secrets_or_request_data():
    with pytest.raises(YunExpressConfigurationError):
        YunExpressClient(app_id="a", app_secret="s", source_key="k",
                         base_url="https://attacker.example")

    secret = "super-secret-app-secret"

    def handler(request):
        return httpx.Response(401, json={"message": secret, "address": "PII"})

    client = _client(handler)
    try:
        with pytest.raises(YunExpressResponseError) as exc:
            await client.countries()
    finally:
        await client.close()
    assert secret not in str(exc.value)
    assert "PII" not in str(exc.value)


async def test_read_retry_refreshes_signature_after_token_and_backoff(monkeypatch):
    from MAPstore.backend.platform_services import yunexpress_client as module
    now = [1000.0]
    requests = []

    async def pause(delay):
        assert delay == 0.5
        now[0] += delay

    monkeypatch.setattr(module.asyncio, "sleep", pause)

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            now[0] += 10  # Slow OAuth must not consume the signature window.
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        requests.append(request)
        assert request.headers["date"] == str(int(now[0] * 1000))
        assert request.headers["sign"] == build_signature(
            app_secret="app-secret", body="", method="GET",
            timestamp_ms=request.headers["date"],
            uri="/v1/basic-data/products/getlist?country_code=US")
        return httpx.Response(503 if len(requests) == 1 else 200,
                              json={"success": True, "detail": []})

    client = _client(handler)
    client._wall_clock = lambda: now[0]
    try:
        assert (await client.products_for_country("US"))["success"] is True
    finally:
        await client.close()
    assert len(requests) == 2
    assert requests[0].headers["date"] != requests[1].headers["date"]


@pytest.mark.parametrize("method,status,expected", [
    ("GET", 503, 2), ("GET", 502, 2), ("GET", 504, 2),
    ("GET", 401, 1), ("GET", 403, 1), ("GET", 429, 1),
    ("POST", 503, 1),
])
async def test_retry_is_bounded_and_never_repeats_writes(monkeypatch, method, status, expected):
    from MAPstore.backend.platform_services import yunexpress_client as module
    calls = []

    async def pause(_):
        pass

    monkeypatch.setattr(module.asyncio, "sleep", pause)

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        calls.append(request)
        return httpx.Response(status, json={"secret": "do-not-expose"})

    client = _client(handler)
    try:
        with pytest.raises(YunExpressResponseError) as error:
            await client._request(method, "/v1/order/cancel")
        assert "do-not-expose" not in str(error.value)
    finally:
        await client.close()
    assert len(calls) == expected


@pytest.mark.parametrize("method,expected", [("GET", 2), ("POST", 1)])
async def test_ambiguous_transport_failure_only_retries_reads(monkeypatch, method, expected):
    from MAPstore.backend.platform_services import yunexpress_client as module
    calls = []

    async def pause(_):
        pass

    monkeypatch.setattr(module.asyncio, "sleep", pause)

    def handler(request):
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"accessToken": "t", "expiresIn": 3600})
        calls.append(request)
        raise httpx.ReadTimeout("private detail", request=request)

    client = _client(handler)
    try:
        with pytest.raises(module.YunExpressError) as error:
            await client._request(method, "/v1/order/cancel")
        assert "private detail" not in str(error.value)
    finally:
        await client.close()
    assert len(calls) == expected


async def test_track_reads_provider_nested_events_and_prefers_utc_time():
    def handler(request):
        if request.url.path.endswith('/oauth2/token'):
            return httpx.Response(200, json={'accessToken': 'access-1', 'expiresIn': 7200})
        return httpx.Response(200, json={'success': True, 'result': [{
            'order_number': 'YT1', 'track_Info': {'track_events': [{
                'track_node_code': 'ORDER_CREATION',
                'process_time': '2026-09-08T11:20:40Z',
                'process_utc_time': '2026-09-08T03:20:40Z',
                'process_content': 'Shipment information received',
                'process_location': '',
            }]}}]})
    async with _client(handler) as client:
        result = await client.track('YT1')
    assert result['events'] == [{
        'status': 'ORDER_CREATION', 'occurred_at': '2026-09-08T03:20:40Z',
        'description': 'Shipment information received', 'location': None,
    }]


async def test_http_failure_preserves_only_machine_code():
    response = httpx.Response(400, json={
        'success': False, 'code': '02039006', 'msg': 'private recipient'})
    with pytest.raises(YunExpressResponseError) as error:
        YunExpressClient._decode_response(response, '/v1/order/info/get')
    assert error.value.provider_code == '02039006'
    assert 'private' not in str(error.value)


async def test_label_uses_documented_get_and_reads_pdf_without_api_credentials():
    def api(request):
        if request.url.path.endswith('/oauth2/token'):
            return httpx.Response(200, json={'accessToken': 'secret-token', 'expiresIn': 3600})
        assert request.method == 'GET'
        assert dict(request.url.params) == {'order_number': 'YT1'}
        return httpx.Response(200, json={'success': True, 'result': {
            'label_string': '', 'label_type': 'PDF',
            'url': 'https://lbu-ctms-oss-uat.oss-cn-shenzhen.aliyuncs.com/label.pdf'}})
    def storage(request):
        for key in ('token', 'sign', 'authorization', 'date'):
            assert key not in request.headers
        return httpx.Response(200, content=b'%PDF-1.4\nlabel')
    client = _client(api)
    client._asset_transport = httpx.MockTransport(storage)
    try:
        result = await client.label('YT1')
        assert base64.b64decode(result['label']) == b'%PDF-1.4\nlabel'
    finally:
        await client.close()


@pytest.mark.parametrize('url', [
    'http://lbu-ctms-oss-uat.oss-cn-shenzhen.aliyuncs.com/x',
    'https://127.0.0.1/x', 'https://attacker.example/label.pdf',
    'https://user:secret@lbu-ctms-oss-uat.oss-cn-shenzhen.aliyuncs.com/x',
    'https://lbu-ctms-oss-uat.oss-cn-shenzhen.aliyuncs.com:8080/x',
])
async def test_label_storage_rejects_untrusted_urls_before_io(url):
    client = _client(lambda _: (_ for _ in ()).throw(AssertionError('no network')))
    try:
        with pytest.raises(YunExpressResponseError, match='not allowed'):
            await client._download_label(url)
    finally:
        await client.close()


@pytest.mark.parametrize('status,content', [
    (302, b''), (200, b'<html>not a label</html>'),
    (200, b'%PDF-'+b'x'*(4*1024*1024)),
])
async def test_label_storage_rejects_redirects_non_pdf_and_oversize(status, content):
    client = _client(lambda _: httpx.Response(200))
    client._asset_transport = httpx.MockTransport(lambda _: httpx.Response(
        status, content=content, headers={'Location': 'https://attacker.example'}))
    try:
        with pytest.raises(YunExpressResponseError):
            await client._download_label('https://lbu-ctms-oss-uat.oss-cn-shenzhen.aliyuncs.com/x')
    finally:
        await client.close()
