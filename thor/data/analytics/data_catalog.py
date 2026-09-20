"""3I5 数据资产目录聚合器。

目录是只读的聚合视图，不重新定义 Metric/Dataset/Lineage 的事实源。上游可以
传入 ORM 行、字典或任何实现 ``Mapping`` 的 registry 记录，聚合逻辑只负责
统一公开字段和检索，避免对并行落地的 Registry 产生硬耦合。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class CatalogAsset:
    asset_id: str
    name: str
    asset_type: str  # table / metric / dataset / model (future placeholder)
    description: str = ""
    owner: str = ""
    source: str = ""
    status: str = "active"
    version: int | None = None
    dimensions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    quality_score: float | None = None
    quality_status: str | None = None
    lineage: tuple[dict[str, Any], ...] = ()

    def public(self) -> dict[str, Any]:
        data = asdict(self)
        data["dimensions"] = list(self.dimensions)
        data["dependencies"] = list(self.dependencies)
        data["lineage"] = list(self.lineage)
        return data


def _get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(key, default)
    return getattr(row, key, default)


def _asset(row: Any, asset_type: str, *, source: str, quality: Mapping[str, Any] | None = None,
           lineage: Iterable[Mapping[str, Any]] = ()) -> CatalogAsset:
    name = str(_get(row, "name", _get(row, "table_name", _get(row, "dataset_key", ""))))
    asset_id = str(_get(row, "id", _get(row, "asset_id", name)))
    deps = _get(row, "depends_on_tables", _get(row, "dependencies", ())) or ()
    dims = _get(row, "dimensions", ()) or ()
    q = quality or {}
    return CatalogAsset(
        asset_id=asset_id, name=name, asset_type=asset_type,
        description=str(_get(row, "description", _get(row, "business_definition", "")) or ""),
        owner=str(_get(row, "owner", "") or ""), source=source,
        status=str(_get(row, "status", "active") or "active"),
        version=_get(row, "current_version", _get(row, "version")),
        dimensions=tuple(str(x) for x in dims), dependencies=tuple(str(x) for x in deps),
        quality_score=float(q["score"]) if q.get("score") is not None else None,
        quality_status=str(q["status"]) if q.get("status") else None,
        lineage=tuple(dict(x) for x in lineage),
    )


class DataCatalog:
    def __init__(self, *, metrics: Iterable[Any] = (), datasets: Iterable[Any] = (),
                 tables: Iterable[Any] = (), lineage: Iterable[Any] = (),
                 quality: Iterable[Any] = ()) -> None:
        quality_by_name: dict[str, Mapping[str, Any]] = {}
        for result in quality:
            table = str(_get(result, "table", ""))
            quality_by_name[table] = {
                "score": _get(result, "score"), "status": _get(result, "status")}
        edges_by_node: dict[str, list[dict[str, Any]]] = {}
        for edge in lineage:
            item = {"src_type": _get(edge, "src_type", ""), "src_id": _get(edge, "src_id", ""),
                    "dst_type": _get(edge, "dst_type", ""), "dst_id": _get(edge, "dst_id", ""),
                    "edge_type": _get(edge, "edge_type", "")}
            edges_by_node.setdefault(str(item["src_id"]), []).append(item)
            edges_by_node.setdefault(str(item["dst_id"]), []).append(item)
        self.assets: list[CatalogAsset] = []
        for row in tables:
            name = str(_get(row, "name", _get(row, "table_name", "")))
            self.assets.append(_asset(row, "table", source="doris", quality=quality_by_name.get(name),
                                      lineage=edges_by_node.get(name, ())))
        for row in metrics:
            name = str(_get(row, "name", ""))
            asset_id = str(_get(row, "id", _get(row, "asset_id", name)))
            self.assets.append(_asset(row, "metric", source="metric_registry",
                                      quality=quality_by_name.get(name),
                                      lineage=edges_by_node.get(asset_id, edges_by_node.get(name, ()))))
        for row in datasets:
            name = str(_get(row, "name", _get(row, "dataset_key", "")))
            asset_id = str(_get(row, "id", _get(row, "asset_id", name)))
            self.assets.append(_asset(row, "dataset", source="dataset_registry",
                                      quality=quality_by_name.get(name),
                                      lineage=edges_by_node.get(asset_id, edges_by_node.get(name, ()))))

    def search(self, query: str = "", *, asset_type: str | None = None,
               status: str | None = None, limit: int = 100) -> list[CatalogAsset]:
        needle = query.strip().lower()
        rows = [a for a in self.assets if
                (not asset_type or a.asset_type == asset_type) and
                (not status or a.status == status) and
                (not needle or needle in a.name.lower() or needle in a.description.lower())]
        return rows[:max(0, min(limit, 500))]

    def get(self, asset_id: str) -> CatalogAsset | None:
        return next((a for a in self.assets if a.asset_id == asset_id or a.name == asset_id), None)

    def lineage_for(self, asset_id: str) -> list[dict[str, Any]]:
        asset = self.get(asset_id)
        return list(asset.lineage) if asset else []

    def public(self, **kwargs: Any) -> list[dict[str, Any]]:
        return [a.public() for a in self.search(**kwargs)]


def catalog_from_quality(results: Iterable[Any]) -> DataCatalog:
    """最小目录视图：即使 Registry 尚未配置，质量表也能在工作台展示。"""
    return DataCatalog(tables=[{"name": _get(r, "table", ""), "description": "质量检查表"} for r in results], quality=results)
