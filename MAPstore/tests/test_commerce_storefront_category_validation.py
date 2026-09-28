"""Storefront collection validation reads its own Catalog database."""
import ast
import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_catalog.storefront_api import (
    _validate_collection_bindings,
)


ROOT = Path(__file__).resolve().parents[2]


def test_catalog_storefront_binding_does_not_import_catalog_rpc_client():
    tree = ast.parse((ROOT / "MAPstore/services/shop_catalog/storefront_api.py")
                     .read_text())
    imported = [(node.module, tuple(alias.name for alias in node.names))
                for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert not any(module == "thor.platform.infra.service_client"
                   and "catalog_client" in names
                   for module, names in imported)


def test_storefront_rejects_unknown_collection_category_from_local_catalog():
    class Result:
        def all(self):
            return ["category-owned"]

    class Session:
        async def scalars(self, statement):
            self.statement = statement
            return Result()

    session = Session()
    auth = AuthContext(user_id="user-1", tenant_id="tenant-1", role="owner")
    modules = [{"type": "collection", "config": {
        "category_id": "category-foreign"}}]
    with pytest.raises(HTTPException) as error:
        asyncio.run(_validate_collection_bindings(auth, modules, session))
    assert error.value.status_code == 422
    assert error.value.detail["code"] == "cross_tenant_binding"
    assert error.value.detail["ids"] == ["category-foreign"]
