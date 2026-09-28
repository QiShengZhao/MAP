"""Commerce public routes belong to the Commerce gateway, not Thor."""

from thor.platform import main as platform_main
from MAPstore.gateway.app import app as commerce_gateway


def test_commerce_public_paths_are_only_on_commerce_gateway():
    thor_paths = {route.path for route in platform_main.app.routes}
    commerce_paths = {route.path for route in commerce_gateway.routes}
    assert "/erp/{rest:path}" not in thor_paths
    assert "/v1/shop/{rest:path}" not in thor_paths
    assert "/v1/platform/products" not in thor_paths
    assert "/erp/{rest:path}" in commerce_paths
    assert "/v1/shop/{rest:path}" in commerce_paths
