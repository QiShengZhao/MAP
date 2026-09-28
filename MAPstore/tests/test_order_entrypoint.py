"""The Order owner must import cleanly in its own image, without Thor code."""


def test_order_app_imports_with_platform_admin_routes():
    from MAPstore.services.shop_order.main import app

    paths = {route.path for route in app.routes}
    assert "/internal/platform-admin/{path:path}" in paths
    assert "/internal/orders/payment/stripe-webhook" in paths
