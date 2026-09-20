"""Export the aggregated FastAPI contract for Apifox.

The application imports all platform and commerce routers in ``thor.platform.main``.
This script intentionally uses FastAPI's runtime schema so the exported
contract stays aligned with request models, response models, parameters, and
security dependencies declared in the code.
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi.openapi.utils import get_openapi

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "docs" / "apifox" / "openapi.json"
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}


def load_app():
    # thor.platform.main mounts ``app/static`` using a relative path, so keep the
    # exporter runnable from the repository root as documented below.
    os.chdir(ROOT / "backend")
    sys.path.insert(0, str(ROOT / "backend"))
    sys.path.insert(1, str(ROOT))
    from thor.platform.main import app

    return app


def build_runtime_openapi(app) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build OpenAPI from runtime route order and report path collisions.

    Starlette matches the first registered route. FastAPI's default schema
    builder can still warn about a duplicate path/method and let the later
    route overwrite the operation in the document. For an import contract,
    keeping the first route makes the schema reflect actual request routing.
    """

    unique_routes = []
    seen: set[tuple[str, str]] = set()
    collisions: list[dict[str, Any]] = []
    for route in app.routes:
        path = getattr(route, "path", None)
        methods = {method.upper() for method in (getattr(route, "methods", None) or set())}
        keys = {(path, method) for method in methods} if path else set()
        duplicate_keys = keys & seen
        if duplicate_keys and duplicate_keys == keys:
            collisions.append({
                "path": path,
                "methods": sorted(methods),
                "endpoint": getattr(route, "name", None),
            })
            continue
        unique_routes.append(route)
        seen.update(keys)

    spec = get_openapi(
        title=app.title,
        version=app.version,
        openapi_version="3.0.3",
        description=app.description,
        routes=unique_routes,
    )
    return spec, collisions


def make_operation_ids_unique(spec: dict[str, Any]) -> int:
    """Make operation IDs unique without changing the source application."""

    seen: Counter[str] = Counter()
    changed = 0
    for path, path_item in spec.get("paths", {}).items():
        for method, operation in path_item.items():
            if method not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            original = operation.get("operationId")
            if not original:
                original = f"{method}_{path.strip('/').replace('/', '_').replace('{', '').replace('}', '') or 'root'}"
                operation["operationId"] = original
            seen[original] += 1
            if seen[original] > 1:
                operation["x-original-operationId"] = original
                operation["operationId"] = f"{original}_{seen[original]}"
                changed += 1
    return changed


def add_apifox_metadata(spec: dict[str, Any], collisions: list[dict[str, Any]]) -> None:
    spec["openapi"] = "3.0.3"
    spec["info"] = {
        **spec.get("info", {}),
        "title": "MAP Platform API",
        "description": (
            "由 FastAPI 总入口聚合的平台、Agent、商城、ERP、客服和内部 API。"
            "导入 Apifox 后可将 server 地址替换为测试或生产环境。"
        ),
    }
    spec["servers"] = [
        {
            "url": os.getenv("APIFOX_API_SERVER", "http://localhost:8000"),
            "description": "本地开发环境",
        },
    ]
    if collisions:
        spec["x-map-runtime-route-collisions"] = collisions

    # /healthz is intentionally untagged in the application because it is a
    # system endpoint. Giving it a tag makes it easier to find in Apifox.
    health = spec.get("paths", {}).get("/healthz", {}).get("get")
    if isinstance(health, dict) and not health.get("tags"):
        health["tags"] = ["system"]

    tags = {tag for operation in spec.get("paths", {}).values() for method, operation in operation.items()
            if method in HTTP_METHODS for tag in operation.get("tags", [])}
    descriptions = {
        "system": "系统健康检查",
        "auth": "认证、注册、登录与租户切换",
        "shop": "商城前台 API",
        "shop-erp": "商家后台与 ERP API",
        "support": "客服与工单 API",
        "internal": "服务间内部 API",
    }
    spec["tags"] = [
        {"name": name, **({"description": descriptions[name]} if name in descriptions else {})}
        for name in sorted(tags)
    ]


def main() -> None:
    app = load_app()
    spec, collisions = build_runtime_openapi(app)
    duplicate_count = make_operation_ids_unique(spec)
    add_apifox_metadata(spec, collisions)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    operation_count = sum(
        1
        for path_item in spec.get("paths", {}).values()
        for method in path_item
        if method in HTTP_METHODS
    )
    schema_count = len(spec.get("components", {}).get("schemas", {}))
    print(f"Wrote {OUTPUT}")
    print(f"HTTP operations: {operation_count}")
    print(f"Schemas: {schema_count}")
    print(f"Duplicate operation IDs normalized: {duplicate_count}")
    print(f"Duplicate runtime routes omitted: {len(collisions)}")


if __name__ == "__main__":
    main()
