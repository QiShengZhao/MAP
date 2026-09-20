import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from services.shop_erp.storefront_publishing import MODULE_REGISTRY, validate_layout


MATRIX = json.loads((Path(__file__).parents[2] / "docs/storefront-module-support-matrix.json").read_text())


def test_matrix_matches_publish_registry_and_security_contract():
    assert MATRIX["schema_version"] == 1
    assert {entry["type"] for entry in MATRIX["modules"]} == set(MODULE_REGISTRY)
    for entry in MATRIX["modules"]:
        definition = MODULE_REGISTRY[entry["type"]]
        assert set(entry["publishable_contexts"]) == set(definition["contexts"])
        assert set(entry["fields"]) == set(definition["fields"])

    with pytest.raises(HTTPException):
        validate_layout(schema_version=2, template="product_grid", modules=[], context="merchant")
    with pytest.raises(HTTPException):
        validate_layout(schema_version=1, template="product_grid", modules=[{"id": "x", "type": "future", "config": {}}], context="merchant")
    with pytest.raises(HTTPException):
        validate_layout(schema_version=1, template="product_grid", modules=[{"id": "x", "type": "hero", "config": {"cta_url": "javascript:alert(1)"}}], context="merchant")
    with pytest.raises(HTTPException):
        validate_layout(schema_version=1, template="product_grid", modules=[{"id": "x", "type": "rich_text", "config": {"text": "<script>alert(1)</script>"}}], context="merchant")
