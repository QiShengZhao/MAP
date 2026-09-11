"""Dataset-version to source-trajectory provenance wiring (3E1-3)."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from agent.domain.lineage_models import EdgeType, LineageEdge
from agent.intelligence.lineage import record_edge


async def record_dataset_trajectory_lineage(
    session: Any,
    *,
    tenant_id: str,
    dataset_version_id: str,
    samples: Iterable[Any],
) -> tuple[LineageEdge, ...]:
    """Record provenance for every trajectory-backed dataset sample.

    Synthetic and imported samples may legitimately have no trajectory and
    are skipped. Duplicate trajectory references are collapsed before writes;
    the shared lineage helper remains the final idempotency boundary.
    """
    if not tenant_id.strip() or not dataset_version_id.strip():
        raise ValueError("tenant_id and dataset_version_id are required")
    trajectory_ids: set[str] = set()
    for sample in samples:
        if getattr(sample, "tenant_id", tenant_id) != tenant_id:
            raise ValueError("dataset lineage sample belongs to another tenant")
        trajectory_id = str(getattr(sample, "trajectory_id", "")).strip()
        if trajectory_id:
            trajectory_ids.add(trajectory_id)
    rows: list[LineageEdge] = []
    for trajectory_id in sorted(trajectory_ids):
        row = await record_edge(
            session, tenant_id=tenant_id,
            src_type="dataset_version", src_id=dataset_version_id,
            dst_type="trajectory", dst_id=trajectory_id,
            edge_type=EdgeType.DATASET_TO_TRAJECTORY)
        if row is not None:
            rows.append(row)
    return tuple(rows)
