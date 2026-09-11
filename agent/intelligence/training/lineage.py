"""Model/dataset full-lineage view for the 3E5-2 training path.

The service stores only generic ``lineage_edges`` facts and reads them back
through the existing H8 helper.  It does not add foreign keys or duplicate a
lineage table.  All traversal is bounded and visited-node aware, so malformed
cycles cannot make a query loop forever.  ``tenant_id`` is mandatory on every
operation; an optional ``env`` additionally validates each endpoint against
its owning ORM table.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from sqlalchemy import select

from agent.domain.dataset_models import DatasetVersion, Sample
from agent.domain.lineage_models import EdgeType, LineageEdge
from agent.domain.model_registry_models import ModelVersion
from agent.domain.training_models import TrainingRun
from agent.domain.models import AgentTrajectory
from agent.intelligence.lineage import edges_from, edges_to, record_edge


class FullLineageError(ValueError):
    """Invalid lineage scope, node identity or traversal request."""


_NODE_ALIASES = {
    "model": "model_version", "model_version": "model_version",
    "training": "training_run", "training_run": "training_run",
    "dataset": "dataset_version", "dataset_version": "dataset_version",
    "sample": "sample", "trajectory": "trajectory",
}
_NODE_MODELS: dict[str, tuple[Any, str]] = {
    "model_version": (ModelVersion, "id"),
    "training_run": (TrainingRun, "id"),
    "dataset_version": (DatasetVersion, "id"),
    "sample": (Sample, "sample_id"),
    "trajectory": (AgentTrajectory, "id"),
}


def _scope(tenant_id: Any, env: str | None) -> tuple[str, str | None]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise FullLineageError("tenant_id is required")
    if env is not None:
        if env not in {"sim", "prod"}:
            raise FullLineageError(f"unsupported env: {env!r}")
    return tenant_id.strip(), env


def _node(node_type: str, node_id: Any) -> tuple[str, str]:
    normalized = _NODE_ALIASES.get(node_type)
    if normalized is None:
        raise FullLineageError(f"unsupported lineage node type: {node_type!r}")
    if not isinstance(node_id, str) or not node_id.strip():
        raise FullLineageError(f"{normalized} id is required")
    return normalized, node_id.strip()


@dataclass(frozen=True)
class LineageWriteReport:
    """Result of an idempotent full-chain write."""

    created: int
    duplicate: int
    edges: tuple[LineageEdge, ...] = ()


def _sample_pairs(
    samples: Mapping[str, str] | Iterable[str] | None,
    sample_trajectories: Mapping[str, str] | None,
    trajectories: Iterable[str],
) -> tuple[tuple[str, str | None], ...]:
    """Normalize sample provenance without inventing a relation silently."""
    if samples is None:
        sample_ids: tuple[str, ...] = ()
    elif isinstance(samples, Mapping):
        sample_ids = tuple(str(item) for item in samples)
        sample_trajectories = dict(samples)
    else:
        sample_ids = tuple(str(item) for item in samples)
    mapping = dict(sample_trajectories or {})
    trajectory_ids = tuple(str(item) for item in trajectories)
    pairs: list[tuple[str, str | None]] = []
    for sample_id in sample_ids:
        if not sample_id.strip():
            raise FullLineageError("sample id is required")
        trajectory_id = mapping.get(sample_id)
        if trajectory_id is not None:
            trajectory_id = str(trajectory_id).strip()
            if not trajectory_id:
                raise FullLineageError("trajectory id is required")
        pairs.append((sample_id.strip(), trajectory_id))
    # A single trajectory list is a convenience for callers whose samples are
    # already known to have the same provenance; explicit mappings remain the
    # preferred form for mixed trajectories.
    if not mapping and trajectory_ids:
        for sample_id in sample_ids:
            for trajectory_id in trajectory_ids:
                if not trajectory_id.strip():
                    raise FullLineageError("trajectory id is required")
                pairs.append((sample_id.strip(), trajectory_id.strip()))
        pairs = [(sample_id, trajectory_id) for sample_id, trajectory_id in pairs
                 if trajectory_id is not None]
    return tuple(dict.fromkeys(pairs))


async def record_full_lineage(
    session: Any,
    *,
    tenant_id: str,
    env: str | None = None,
    model_version_id: str,
    training_run_id: str,
    dataset_version_id: str,
    samples: Mapping[str, str] | Iterable[str] | None = None,
    sample_trajectories: Mapping[str, str] | None = None,
    trajectory_ids: Iterable[str] = (),
) -> LineageWriteReport:
    """Persist the ModelVersion→TrainingRun→DatasetVersion→Sample→Trajectory chain.

    Repeated calls are idempotent because ``record_edge`` uses the shared
    unique constraint/savepoint contract.  The function deliberately does not
    mutate any source ORM row.
    """
    tenant, target_env = _scope(tenant_id, env)
    model_version_id = _node("model_version", model_version_id)[1]
    training_run_id = _node("training_run", training_run_id)[1]
    dataset_version_id = _node("dataset_version", dataset_version_id)[1]
    pairs = _sample_pairs(samples, sample_trajectories, trajectory_ids)
    requests: list[tuple[str, str, str, str, str]] = [
        ("model_version", model_version_id, "training_run", training_run_id,
         EdgeType.MODEL_VERSION_TO_TRAINING_RUN),
        ("training_run", training_run_id, "dataset_version", dataset_version_id,
         EdgeType.TRAINING_RUN_TO_DATASET_VERSION),
    ]
    for sample_id, trajectory_id in pairs:
        requests.append(("dataset_version", dataset_version_id, "sample", sample_id,
                         EdgeType.DATASET_VERSION_TO_SAMPLE))
        if trajectory_id is not None:
            requests.append(("sample", sample_id, "trajectory", trajectory_id,
                             EdgeType.SAMPLE_TO_TRAJECTORY))
    # ``env`` is an endpoint scope check, not an edge column (the existing
    # schema is intentionally tenant-scoped).  Unknown synthetic IDs remain
    # usable when env is omitted; explicit env calls fail closed below.
    if target_env is not None:
        for node_type, node_id in (
                ("model_version", model_version_id),
                ("training_run", training_run_id),
                ("dataset_version", dataset_version_id),
                *(tuple(("sample", sample_id) for sample_id, _ in pairs)),
                *(tuple(("trajectory", trajectory_id) for _, trajectory_id in pairs
                        if trajectory_id is not None)),):
            if not await _node_in_scope(session, node_type, node_id, tenant, target_env):
                raise FullLineageError(
                    f"{node_type} {node_id!r} is not in tenant/env scope")
    written: list[LineageEdge] = []
    duplicate = 0
    for src_type, src_id, dst_type, dst_id, edge_type in requests:
        row = await record_edge(
            session, tenant_id=tenant, src_type=src_type, src_id=src_id,
            dst_type=dst_type, dst_id=dst_id, edge_type=edge_type)
        if row is None:
            duplicate += 1
        else:
            written.append(row)
    return LineageWriteReport(
        created=len(written), duplicate=duplicate, edges=tuple(written))


async def _node_in_scope(
    session: Any, node_type: str, node_id: str, tenant_id: str, env: str,
) -> bool:
    model_info = _NODE_MODELS.get(node_type)
    if model_info is None:
        return False
    model, id_column = model_info
    column = getattr(model, id_column)
    return (await session.scalar(select(model).where(
        column == node_id, model.tenant_id == tenant_id, model.env == env
    ))) is not None


async def _walk(
    session: Any,
    *,
    tenant_id: str,
    env: str | None,
    start_type: str,
    start_id: str,
    edge_types: tuple[str, ...],
    reverse: bool = False,
    max_depth: int = 32,
) -> set[tuple[str, str]]:
    if max_depth < 1 or max_depth > 128:
        raise FullLineageError("max_depth must be between 1 and 128")
    tenant, target_env = _scope(tenant_id, env)
    current = {_node(start_type, start_id)}
    if target_env is not None:
        start_node_type, start_node_id = next(iter(current))
        if not await _node_in_scope(
                session, start_node_type, start_node_id, tenant, target_env):
            return set()
    visited = set(current)
    for depth, edge_type in enumerate(edge_types, start=1):
        if depth > max_depth:
            raise FullLineageError("lineage traversal exceeded max_depth")
        following: set[tuple[str, str]] = set()
        for src_type, node_id in sorted(current):
            rows = (await edges_to(
                session, dst_type=src_type, dst_id=node_id,
                edge_type=edge_type, tenant_id=tenant)
                    if reverse else await edges_from(
                        session, src_type=src_type, src_id=node_id,
                        edge_type=edge_type, tenant_id=tenant))
            for row in rows:
                candidate = (_node(row.src_type, row.src_id)
                             if reverse else _node(row.dst_type, row.dst_id))
                if candidate in visited:
                    continue
                if target_env is not None and not await _node_in_scope(
                        session, candidate[0], candidate[1], tenant, target_env):
                    continue
                following.add(candidate)
                visited.add(candidate)
        current = following
        if not current:
            break
    return current


async def model_datasets(
    session: Any, *, model_version_id: str, tenant_id: str, env: str | None = None,
) -> list[str]:
    nodes = await _walk(
        session, tenant_id=tenant_id, env=env, start_type="model_version",
        start_id=model_version_id,
        edge_types=(EdgeType.MODEL_VERSION_TO_TRAINING_RUN,
                    EdgeType.TRAINING_RUN_TO_DATASET_VERSION))
    return sorted(node_id for node_type, node_id in nodes
                  if node_type == "dataset_version")


async def model_samples(
    session: Any, *, model_version_id: str, tenant_id: str, env: str | None = None,
) -> list[str]:
    nodes = await _walk(
        session, tenant_id=tenant_id, env=env, start_type="model_version",
        start_id=model_version_id,
        edge_types=(EdgeType.MODEL_VERSION_TO_TRAINING_RUN,
                    EdgeType.TRAINING_RUN_TO_DATASET_VERSION,
                    EdgeType.DATASET_VERSION_TO_SAMPLE))
    return sorted(node_id for node_type, node_id in nodes if node_type == "sample")


async def model_trajectories(
    session: Any, *, model_version_id: str, tenant_id: str, env: str | None = None,
) -> list[str]:
    nodes = await _walk(
        session, tenant_id=tenant_id, env=env, start_type="model_version",
        start_id=model_version_id,
        edge_types=(EdgeType.MODEL_VERSION_TO_TRAINING_RUN,
                    EdgeType.TRAINING_RUN_TO_DATASET_VERSION,
                    EdgeType.DATASET_VERSION_TO_SAMPLE,
                    EdgeType.SAMPLE_TO_TRAJECTORY))
    return sorted(node_id for node_type, node_id in nodes
                  if node_type == "trajectory")


async def sample_models(
    session: Any, *, sample_id: str, tenant_id: str, env: str | None = None,
) -> list[str]:
    nodes = await _walk(
        session, tenant_id=tenant_id, env=env, start_type="sample",
        start_id=sample_id,
        edge_types=(EdgeType.DATASET_VERSION_TO_SAMPLE,
                    EdgeType.TRAINING_RUN_TO_DATASET_VERSION,
                    EdgeType.MODEL_VERSION_TO_TRAINING_RUN),
        reverse=True)
    return sorted(node_id for node_type, node_id in nodes
                  if node_type == "model_version")


async def trajectory_models(
    session: Any, *, trajectory_id: str, tenant_id: str, env: str | None = None,
) -> list[str]:
    nodes = await _walk(
        session, tenant_id=tenant_id, env=env, start_type="trajectory",
        start_id=trajectory_id,
        edge_types=(EdgeType.SAMPLE_TO_TRAJECTORY,
                    EdgeType.DATASET_VERSION_TO_SAMPLE,
                    EdgeType.TRAINING_RUN_TO_DATASET_VERSION,
                    EdgeType.MODEL_VERSION_TO_TRAINING_RUN),
        reverse=True)
    return sorted(node_id for node_type, node_id in nodes
                  if node_type == "model_version")


# Descriptive aliases make the five questions easy to discover without
# changing the existing one-hop helper signatures.
datasets_for_model = model_datasets
samples_for_model = model_samples
trajectories_for_model = model_trajectories
models_for_sample = sample_models
models_for_trajectory = trajectory_models
model_used_datasets = model_datasets
model_used_samples = model_samples
model_used_trajectories = model_trajectories
sample_trained_models = sample_models
trajectory_impact_models = trajectory_models
record_lineage = record_full_lineage


__all__ = [
    "FullLineageError", "LineageWriteReport", "record_full_lineage",
    "record_lineage", "model_datasets", "model_samples", "model_trajectories",
    "sample_models", "trajectory_models", "datasets_for_model",
    "samples_for_model", "trajectories_for_model", "models_for_sample",
    "models_for_trajectory", "model_used_datasets", "model_used_samples",
    "model_used_trajectories", "sample_trained_models", "trajectory_impact_models",
]
