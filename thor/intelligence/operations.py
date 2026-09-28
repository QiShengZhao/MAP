"""Version promotion and six-operation control plane (batch 3D3).

The RSI narrow paths own *how* a candidate is applied.  This module owns the
platform-level lifecycle around an already evaluated candidate: promotion,
rollback, pin, freeze, disable, replay and reproduce.  It deliberately uses a
small store protocol so that the same state machine works with an in-memory
simulator, a registry adapter, or a future deployment table without making the
engine depend on SQLAlchemy.

Every mutating operation emits a DOMAIN_EVENT_V1-shaped dictionary.  Callers
can pass ``event_sink`` (or a SQLAlchemy session) to persist it to the existing
    Thor-owned PG outbox; Kafka is never treated as an authority (ADR-24).  Promotion also
records the two lineage links required by 3D3: Candidate -> Experiment and
Experiment -> Deployment.  The lineage callback is optional because this
module must remain usable in offline/sim tests.
"""
from __future__ import annotations

import inspect
import json
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol

from thor.domain.models import uid


VALID_ENVS = frozenset({"prod", "sim"})
OPERATIONS = ("promotion", "rollback", "pin", "freeze", "disable",
              "replay", "reproduce")
HUMAN_REVIEW_LEVELS = frozenset({"L-B", "L-C", "L-D"})


class OperationError(ValueError):
    """A request violated the version-operation contract."""


class VersionNotFound(OperationError):
    """The requested target/version is not present in the registry."""


class VersionStore(Protocol):
    def put(self, version: "VersionRef") -> None: ...
    def get(self, *, tenant_id: str, env: str, target: str,
            version: str) -> "VersionRef | None": ...
    def active(self, *, tenant_id: str, env: str, target: str
               ) -> "VersionRef | None": ...
    def set_active(self, *, tenant_id: str, env: str, target: str,
                   version: str | None) -> None: ...
    def update(self, *, tenant_id: str, env: str, target: str,
               version: str, **changes: Any) -> "VersionRef": ...
    def history(self, *, tenant_id: str, env: str, target: str
                ) -> tuple["VersionRef", ...]: ...


@dataclass(frozen=True)
class VersionRef:
    """A registry/deployment-neutral immutable version reference.

    ``config`` is the exact reproducibility payload.  It is intentionally not
    interpreted here: prompts, workflows, models, policies and tools all use
    the same operation contract, while their respective registries remain the
    authority for the contents.
    """

    tenant_id: str
    target: str
    version: str
    config: Mapping[str, Any] = field(default_factory=dict)
    env: str = "prod"
    level: str = "L-A"
    candidate_id: str = ""
    experiment_id: str = ""
    state: str = "available"  # available/active/frozen/disabled/reproduced
    pinned: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not self.tenant_id or not self.target or not self.version:
            raise OperationError("tenant_id, target and version are required")
        _check_env(self.env)
        if self.level and self.level not in {"L-A", "L-B", "L-C", "L-D"}:
            raise OperationError(f"unknown rollout level {self.level!r}")


@dataclass(frozen=True)
class OperationRecord:
    operation: str
    operation_id: str
    tenant_id: str
    target: str
    env: str
    version: str
    previous_version: str | None = None
    actor_id: str = ""
    automatic: bool = False
    metadata: Mapping[str, Any] = field(default_factory=dict)
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["at"] = self.at.isoformat()
        return value


class InMemoryVersionStore:
    """Deterministic store for sim/replay tests (env and tenant isolated)."""

    def __init__(self) -> None:
        self._versions: dict[tuple[str, str, str, str], VersionRef] = {}
        self._active: dict[tuple[str, str, str], str] = {}
        self._history: list[VersionRef] = []

    def put(self, version: VersionRef) -> None:
        key = (version.tenant_id, version.env, version.target, version.version)
        current = self._versions.get(key)
        if current is not None and current.config != version.config:
            raise OperationError("version is immutable; use a new version")
        self._versions[key] = version
        if current is None:
            self._history.append(version)

    def get(self, *, tenant_id: str, env: str, target: str,
            version: str) -> VersionRef | None:
        return self._versions.get((tenant_id, env, target, version))

    def active(self, *, tenant_id: str, env: str, target: str) -> VersionRef | None:
        version = self._active.get((tenant_id, env, target))
        if version is None:
            return None
        return self.get(tenant_id=tenant_id, env=env, target=target,
                        version=version)

    def set_active(self, *, tenant_id: str, env: str, target: str,
                   version: str | None) -> None:
        key = (tenant_id, env, target)
        if version is None:
            self._active.pop(key, None)
            return
        row = self.get(tenant_id=tenant_id, env=env, target=target,
                       version=version)
        if row is None:
            raise VersionNotFound(f"{target}:{version}")
        self._active[key] = version

    def update(self, *, tenant_id: str, env: str, target: str,
               version: str, **changes: Any) -> VersionRef:
        row = self.get(tenant_id=tenant_id, env=env, target=target,
                       version=version)
        if row is None:
            raise VersionNotFound(f"{target}:{version}")
        updated = replace(row, **changes)
        self._versions[(tenant_id, env, target, version)] = updated
        for i, old in enumerate(self._history):
            if (old.tenant_id, old.env, old.target, old.version) == \
                    (tenant_id, env, target, version):
                self._history[i] = updated
                break
        return updated

    def history(self, *, tenant_id: str, env: str, target: str
                ) -> tuple[VersionRef, ...]:
        return tuple(v for v in self._history
                     if (v.tenant_id, v.env, v.target) ==
                     (tenant_id, env, target))


def _check_env(env: str) -> None:
    if env not in VALID_ENVS:
        raise OperationError(f"unknown env {env!r}; expected prod or sim")


def _field(value: Any, key: str, default: Any = "") -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def version_from_candidate(candidate: Any, *, tenant_id: str, target: str,
                           env: str, level: str = "L-A") -> VersionRef:
    """Build a version from an optimizer candidate without importing engine."""
    candidate_id = str(_field(candidate, "candidate_id",
                              _field(candidate, "id", "")))
    version = str(_field(candidate, "version",
                         _field(candidate, "candidate_key", candidate_id)))
    config = _field(candidate, "config", _field(candidate, "params", {}))
    if not isinstance(config, Mapping):
        raise OperationError("candidate config/params must be a mapping")
    return VersionRef(tenant_id=tenant_id, target=target, version=version,
                      config=dict(config), env=env, level=level,
                      candidate_id=candidate_id,
                      experiment_id=str(_field(candidate, "experiment_id", "")))


class OperationsService:
    """Promotion and six-operation state machine.

    ``event_sink`` receives one dict per event and may be sync or async.  If a
    SQLAlchemy session is supplied to a call, the same event is also appended to
    ``version_operation_outbox``.  The latter is deliberately best-effort only when no
    session is supplied: callers retain transaction ownership and decide when
    to commit.
    """

    def __init__(self, store: VersionStore | None = None, *,
                 event_sink: Any = None, lineage_sink: Any = None,
                 version_sink: Any = None) -> None:
        self.store = store or InMemoryVersionStore()
        self.event_sink = event_sink
        self.lineage_sink = lineage_sink
        # Optional adapter to the existing Agent/Playbook/Model registry.  The
        # service never creates a second production registry; in sim/tests the
        # VersionStore is sufficient.
        self.version_sink = version_sink
        self.records: list[OperationRecord] = []
        self.events: list[dict[str, Any]] = []

    async def promote(self, *, tenant_id: str, env: str, target: str,
                      candidate: Any, experiment: Any = None,
                      experiment_passed: bool | None = None,
                      level: str | None = None, actor_id: str = "",
                      human_approved: bool = False, automatic: bool = True,
                      session: Any = None, metadata: Mapping[str, Any] | None = None
                      ) -> OperationRecord:
        _check_env(env)
        experiment_id = str(_field(experiment, "id", ""))
        if not experiment_id:
            experiment_id = str(_field(candidate, "experiment_id", ""))
        if not experiment_id:
            raise OperationError("promotion requires an experiment_id")
        candidate_tenant = str(_field(candidate, "tenant_id", tenant_id) or tenant_id)
        if candidate_tenant != tenant_id:
            raise OperationError("candidate belongs to a different tenant")
        candidate_status = str(_field(candidate, "status", "") or "")
        if candidate_status in {"failed", "rollback_requested", "disabled"}:
            raise OperationError(
                f"candidate status {candidate_status!r} is not promotable")
        experiment_env = str(_field(experiment, "env", env) or env)
        if experiment_env != env:
            raise OperationError("experiment env and promotion env must match")
        experiment_status = str(_field(experiment, "status", "") or "")
        if experiment_status in {"stopped", "failed", "draft"}:
            raise OperationError(
                f"experiment status {experiment_status!r} is not promotable")
        result_payload = _field(experiment, "result", {})
        if isinstance(result_payload, Mapping):
            sample_env = str(result_payload.get("sample_env", "") or "")
            if env == "prod" and sample_env and sample_env != "prod":
                raise OperationError(
                    "promotion conclusions must be based on prod samples")
        passed = experiment_passed
        if passed is None:
            passed = bool(_field(experiment, "passed",
                                 _field(experiment, "gate_passed", False)))
            if not passed and isinstance(result_payload, Mapping):
                passed = bool(result_payload.get("passed",
                                                 result_payload.get("gate_passed",
                                                                    result_payload.get(
                                                                        "promotion_eligible",
                                                                        False))))
        if not passed:
            raise OperationError("experiment did not pass; promotion refused")
        resolved_level = level or str(_field(candidate, "rsi_level", "L-A"))
        if resolved_level in HUMAN_REVIEW_LEVELS and not human_approved:
            raise OperationError(f"{resolved_level} promotion requires human approval")
        version = version_from_candidate(candidate, tenant_id=tenant_id,
                                         target=target, env=env,
                                         level=resolved_level)
        # Experiment id is the authoritative association, even if a malformed
        # candidate carries a different/stale value.
        version = replace(version, experiment_id=experiment_id)
        await _send(self.version_sink, version)
        existing = self.store.get(tenant_id=tenant_id, env=env, target=target,
                                  version=version.version)
        if existing is not None and existing.config != version.config:
            raise OperationError("candidate version already exists with different content")
        self.store.put(version)
        previous = self.store.active(tenant_id=tenant_id, env=env, target=target)
        if previous is not None and previous.state == "frozen":
            raise OperationError("target is frozen; unfreeze before promotion")
        if (previous is not None and previous.version != version.version
                and previous.pinned and automatic):
            raise OperationError("target is pinned; manual unpin required before automatic promotion")
        if previous is not None and previous.version == version.version:
            return await self._record("promotion", version, previous=previous,
                                       actor_id=actor_id, automatic=automatic,
                                       metadata={**(metadata or {}),
                                                 "experiment_id": experiment_id},
                                       session=session)
        self.store.update(tenant_id=tenant_id, env=env, target=target,
                          version=version.version, state="active")
        if previous is not None and previous.version != version.version:
            self.store.update(tenant_id=tenant_id, env=env, target=target,
                              version=previous.version, state="available")
        self.store.set_active(tenant_id=tenant_id, env=env, target=target,
                              version=version.version)
        record = await self._record(
            "promotion", version, previous=previous, actor_id=actor_id,
            automatic=automatic,
            metadata={**(metadata or {}), "experiment_id": experiment_id,
                      "candidate_id": version.candidate_id,
                      "human_approved": human_approved}, session=session)
        await self._lineage(session=session, tenant_id=tenant_id,
                            candidate_id=version.candidate_id,
                            experiment_id=experiment_id,
                            deployment_id=record.operation_id)
        return record

    async def rollback(self, *, tenant_id: str, env: str, target: str,
                       version: str, actor_id: str = "", session: Any = None,
                       metadata: Mapping[str, Any] | None = None) -> OperationRecord:
        row = self._require(tenant_id, env, target, version)
        if row.state == "disabled":
            raise OperationError("disabled version cannot be activated")
        previous = self.store.active(tenant_id=tenant_id, env=env, target=target)
        self.store.update(tenant_id=tenant_id, env=env, target=target,
                          version=version, state="active")
        if previous is not None and previous.version != version:
            self.store.update(tenant_id=tenant_id, env=env, target=target,
                              version=previous.version, state="available")
        self.store.set_active(tenant_id=tenant_id, env=env, target=target,
                              version=version)
        return await self._record("rollback", row, previous=previous,
                                  actor_id=actor_id, automatic=False,
                                  metadata=metadata, session=session)

    async def pin(self, *, tenant_id: str, env: str, target: str,
                  version: str, actor_id: str = "", session: Any = None,
                  metadata: Mapping[str, Any] | None = None) -> OperationRecord:
        row = self._require(tenant_id, env, target, version)
        if row.state == "disabled":
            raise OperationError("disabled version cannot be pinned")
        previous = self.store.active(tenant_id=tenant_id, env=env, target=target)
        self.store.update(tenant_id=tenant_id, env=env, target=target,
                          version=version, pinned=True, state="active")
        if previous is not None and previous.version != version:
            self.store.update(tenant_id=tenant_id, env=env, target=target,
                              version=previous.version, state="available")
        self.store.set_active(tenant_id=tenant_id, env=env, target=target,
                              version=version)
        return await self._record("pin", row, previous=previous, actor_id=actor_id,
                                  metadata=metadata, session=session)

    async def freeze(self, *, tenant_id: str, env: str, target: str,
                     version: str, actor_id: str = "", session: Any = None,
                     metadata: Mapping[str, Any] | None = None) -> OperationRecord:
        row = self._require(tenant_id, env, target, version)
        self.store.update(tenant_id=tenant_id, env=env, target=target,
                          version=version, state="frozen")
        return await self._record("freeze", row, actor_id=actor_id,
                                  metadata=metadata, session=session)

    async def disable(self, *, tenant_id: str, env: str, target: str,
                      version: str, actor_id: str = "", session: Any = None,
                      metadata: Mapping[str, Any] | None = None) -> OperationRecord:
        row = self._require(tenant_id, env, target, version)
        if self.store.active(tenant_id=tenant_id, env=env, target=target) \
                and self.store.active(tenant_id=tenant_id, env=env,
                                      target=target).version == version:
            self.store.set_active(tenant_id=tenant_id, env=env, target=target,
                                  version=None)
        self.store.update(tenant_id=tenant_id, env=env, target=target,
                          version=version, state="disabled")
        return await self._record("disable", row, actor_id=actor_id,
                                  metadata=metadata, session=session)

    async def replay(self, *, tenant_id: str, env: str, target: str,
                     version: str, actor_id: str = "", session: Any = None,
                     metadata: Mapping[str, Any] | None = None) -> OperationRecord:
        row = self._require(tenant_id, env, target, version)
        # Replay is read-only with respect to active state.  It still emits an
        # audit event, making an incident/reproduction traceable.
        return await self._record("replay", row, actor_id=actor_id,
                                  metadata={**(metadata or {}),
                                            "read_only": True}, session=session)

    async def reproduce(self, *, tenant_id: str, env: str, target: str,
                        version: str, actor_id: str = "", session: Any = None,
                        metadata: Mapping[str, Any] | None = None
                        ) -> tuple[VersionRef, OperationRecord]:
        row = self._require(tenant_id, env, target, version)
        # Stable id is useful for retrying a reproduction request; the version
        # itself remains immutable and the reproduction is an explicit target.
        reproduction_target = f"{target}#reproduce:{version}"
        reproduced_version = f"{version}@reproduce"
        clone = VersionRef(tenant_id=tenant_id, target=reproduction_target,
                           version=reproduced_version, config=dict(row.config),
                           env=env, level=row.level, candidate_id=row.candidate_id,
                           experiment_id=row.experiment_id, state="reproduced")
        self.store.put(clone)
        record = await self._record("reproduce", clone, actor_id=actor_id,
                                    metadata={**(metadata or {}),
                                              "source_target": target,
                                              "source_version": version},
                                    session=session)
        return clone, record

    def _require(self, tenant_id: str, env: str, target: str,
                 version: str) -> VersionRef:
        _check_env(env)
        row = self.store.get(tenant_id=tenant_id, env=env, target=target,
                             version=version)
        if row is None:
            raise VersionNotFound(f"{tenant_id}/{env}/{target}:{version}")
        return row

    async def _record(self, operation: str, row: VersionRef, *,
                      previous: VersionRef | None = None, actor_id: str = "",
                      automatic: bool = False,
                      metadata: Mapping[str, Any] | None = None,
                      session: Any = None) -> OperationRecord:
        record = OperationRecord(
            operation=operation, operation_id=uid(), tenant_id=row.tenant_id,
            target=row.target, env=row.env, version=row.version,
            previous_version=previous.version if previous else None,
            actor_id=actor_id, automatic=automatic, metadata=dict(metadata or {}))
        self.records.append(record)
        event = build_operation_event(record)
        self.events.append(event)
        await _send(self.event_sink, event)
        if session is not None:
            _append_outbox(session, event)
            if operation in {"promotion", "rollback"}:
                _append_deployment_history(session, record, row=row)
        return record

    async def _lineage(self, *, session: Any, tenant_id: str,
                       candidate_id: str, experiment_id: str,
                       deployment_id: str) -> None:
        if not candidate_id or not experiment_id:
            return
        payload = {"tenant_id": tenant_id, "candidate_id": candidate_id,
                   "experiment_id": experiment_id,
                   "deployment_id": deployment_id}
        await _send(self.lineage_sink, payload)
        if session is None:
            return
        try:
            from thor.intelligence.lineage import record_edge
            from thor.domain.lineage_models import EdgeType
            await record_edge(session, tenant_id=tenant_id,
                              src_type="candidate", src_id=candidate_id,
                              dst_type="experiment", dst_id=experiment_id,
                              edge_type=EdgeType.CANDIDATE_TO_EXPERIMENT)
            await record_edge(session, tenant_id=tenant_id,
                              src_type="experiment", src_id=experiment_id,
                              dst_type="deployment", dst_id=deployment_id,
                              edge_type=EdgeType.EXPERIMENT_TO_DEPLOYMENT)
        except Exception:  # lineage must not erase a committed promotion
            # The caller owns the transaction; the failed edge remains visible
            # through the operation event and can be repaired by a backfill.
            return


def build_operation_event(record: OperationRecord) -> dict[str, Any]:
    """Return a valid DOMAIN_EVENT_V1 record for an operation."""
    payload = json.dumps(record.to_dict(), ensure_ascii=False, default=str)
    return {
        "event_id": record.operation_id,
        "schema_version": 1,
        "trace_id": record.operation_id,
        "aggregate_type": "agent_version",
        "aggregate_id": f"{record.target}:{record.version}",
        "tenant_id": record.tenant_id,
        "event_type": f"version.{record.operation}",
        "occurred_at": record.at.isoformat(),
        "payload": payload,
        "env": record.env,
    }


def _append_outbox(session: Any, event: Mapping[str, Any]) -> None:
    from thor.domain.models import VersionOperationOutbox
    payload = json.loads(str(event["payload"]))
    session.add(VersionOperationOutbox(
        id=str(event["event_id"]), tenant_id=str(event["tenant_id"]),
        event_type=str(event["event_type"]),
        aggregate_type=str(event["aggregate_type"]),
        aggregate_id=str(event["aggregate_id"]),
        idempotency_key=f"{event['event_type']}:{event['event_id']}",
        payload=payload, trace_id=str(event["trace_id"])))


def _append_deployment_history(session: Any, record: OperationRecord,
                               *, row: VersionRef) -> None:
    """Project deployment changes into the existing RSI deployment history.

    This is deliberately a history projection, not a second active-version
    authority.  Active state stays in the caller-provided VersionStore; the
    existing ``rsi_deployment_records`` table supplies pacing/audit history.
    """
    from thor.domain.rsi_models import RsiDeploymentRecord
    session.add(RsiDeploymentRecord(
        tenant_id=record.tenant_id, env=record.env,
        resource_key=record.target, level=row.level,
        change_summary=(f"{record.operation} {record.target}:{record.version}"
                        + (f" (from {record.previous_version})"
                           if record.previous_version else "")),
        deployed_at=record.at.replace(tzinfo=None)))


async def _send(sink: Any, value: Any) -> None:
    if sink is None:
        return
    result = sink(value)
    if inspect.isawaitable(result):
        await result


# Stable aliases make the H9/3D3 contract easy for API adapters to consume.
PromotionService = OperationsService
VersionOperations = OperationsService


__all__ = [
    "VALID_ENVS", "OPERATIONS", "HUMAN_REVIEW_LEVELS", "OperationError",
    "VersionNotFound", "VersionRef", "OperationRecord", "VersionStore",
    "InMemoryVersionStore", "OperationsService", "PromotionService",
    "VersionOperations", "version_from_candidate", "build_operation_event",
]
