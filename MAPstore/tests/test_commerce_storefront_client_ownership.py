"""Commerce storefront DTO client lives with Commerce and has no Thor source dependency."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CALLERS = (
    "MAPstore/services/shop_catalog/api.py",
    "MAPstore/services/shop_catalog/storefront_api.py",
    "MAPstore/services/shop_catalog/internal_api.py",
    "MAPstore/services/shop_order/api.py",
)


def test_storefront_callers_and_image_use_commerce_owned_client():
    for relative in CALLERS:
        tree = ast.parse((ROOT / relative).read_text())
        imports = [node.module for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom)]
        assert "thor.platform.infra.erp_storefront_client" not in imports
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "thor/platform/infra/erp_storefront_client.py" not in dockerfile
    assert "COPY MAPstore/runtime /srv/backend/MAPstore/runtime" in dockerfile
