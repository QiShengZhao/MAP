"""Deterministic, governance-first Dataset Factory (3E0-2).

The factory deliberately owns no model-training or approval logic.  It turns
raw sample metadata into a frozen, content-addressed manifest through a small
set of deterministic stages.  A manifest store is injected so tests and
offline jobs do not need an object-store dependency; ``LakeManifestStore`` is
provided for the production adapter.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from numbers import Real
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from agent.intelligence.governance.consent import (
    CONSENT_SHARED_MODELS,
    ConsentViolation,
    assert_may_enter_shared_dataset,
)


class UnknownPIIType(ValueError):
    """Raised when a source declares PII the redactor does not understand."""


class DatasetFrozenError(ValueError):
    """Raised when a version or its manifest is written after freezing."""


class DatasetApprovalError(PermissionError):
    """Raised when a version lacks complete human approval evidence."""


class DatasetLeakageError(ValueError):
    """Raised when split, environment, or held-out visibility boundaries fail."""


class DatasetFactoryResultConflict(ValueError):
    """Raised when a Factory result cannot be durably bound to the Registry."""


@dataclass(frozen=True)
class LeakageReport:
    """Evidence returned by the dataset boundary leakage check."""

    env: str | None
    train_count: int
    eval_count: int
    held_out_count: int
    rsi_visible_count: int


def _sample_identity(sample: Any) -> tuple[str, str, str]:
    sample_id = str(sample) if isinstance(sample, str) else str(sample.sample_id)
    if isinstance(sample, str):
        return sample_id, "", ""
    env = getattr(sample, "env", "")
    content_hash = getattr(sample, "content_hash", "")
    if not content_hash:
        content_hash = _sha(getattr(sample, "payload", {}))
    return sample_id, str(content_hash), str(env)


def assert_no_dataset_leakage(
    train: Sequence[Any],
    evaluation: Sequence[Any],
    *,
    held_out: Sequence[Any] = (),
    rsi_visible: Sequence[Any] = (),
) -> LeakageReport:
    """Assert split identity/hash isolation and RSI held-out visibility.

    Every concrete sample must carry one environment, and all concrete split
    members in a dataset must agree on it.  ``rsi_visible`` may contain sample
    objects or IDs; allowing IDs mirrors an RSI job that only received a
    manifest projection, while still preventing held-out membership leaks.
    """
    splits = {"train": tuple(train), "eval": tuple(evaluation),
              "held_out": tuple(held_out)}
    identities: dict[str, tuple[set[str], set[str], set[str]]] = {}
    environments: set[str] = set()
    for name, members in splits.items():
        ids: set[str] = set()
        hashes: set[str] = set()
        envs: set[str] = set()
        for member in members:
            sample_id, content_hash, env = _sample_identity(member)
            if sample_id in ids:
                raise DatasetLeakageError(
                    f"duplicate sample_id in {name} split: {sample_id}")
            ids.add(sample_id)
            if content_hash:
                hashes.add(content_hash)
            if env:
                envs.add(env)
                environments.add(env)
        if len(envs) > 1:
            raise DatasetLeakageError(f"mixed env in {name} split: {sorted(envs)}")
        identities[name] = (ids, hashes, envs)
    if len(environments) > 1:
        raise DatasetLeakageError(f"dataset splits mix env: {sorted(environments)}")

    train_ids, train_hashes, _ = identities["train"]
    eval_ids, eval_hashes, _ = identities["eval"]
    if train_ids & eval_ids:
        raise DatasetLeakageError("train/eval sample_id intersection")
    if train_hashes & eval_hashes:
        raise DatasetLeakageError("train/eval content_hash intersection")
    held_ids, held_hashes, _ = identities["held_out"]
    for name, other_ids, other_hashes in (
            ("train", train_ids, train_hashes), ("eval", eval_ids, eval_hashes)):
        if held_ids & other_ids or held_hashes & other_hashes:
            raise DatasetLeakageError(f"held_out/{name} leakage")

    rsi_ids: set[str] = set()
    rsi_hashes: set[str] = set()
    rsi_envs: set[str] = set()
    for member in rsi_visible:
        sample_id, content_hash, env = _sample_identity(member)
        rsi_ids.add(sample_id)
        if content_hash:
            rsi_hashes.add(content_hash)
        if env:
            rsi_envs.add(env)
    if len(rsi_envs) > 1 or (rsi_envs and rsi_envs != environments):
        raise DatasetLeakageError(
            f"RSI visible samples mix dataset env: {sorted(rsi_envs)}")
    if held_ids & rsi_ids or held_hashes & rsi_hashes:
        raise DatasetLeakageError("held_out samples visible to RSI")
    return LeakageReport(
        env=next(iter(environments), None), train_count=len(train),
        eval_count=len(evaluation), held_out_count=len(held_out),
        rsi_visible_count=len(rsi_visible))


# Name used by callers that prefer the noun form; retain one implementation.
assert_dataset_leakage_free = assert_no_dataset_leakage


class ManifestStore(Protocol):
    async def put_manifest(self, key: str, body: bytes) -> None: ...


KNOWN_PII_TYPES = frozenset({
    "email", "phone", "name", "address", "ip", "device_id",
    "payment", "government_id", "location",
})
PII_KEYS = {
    "email": "email", "phone": "phone", "telephone": "phone",
    "name": "name", "full_name": "name", "address": "address",
    "ip": "ip", "ip_address": "ip", "device_id": "device_id",
    "payment": "payment", "card_number": "payment",
    "government_id": "government_id", "ssn": "government_id",
    "location": "location", "latitude": "location", "longitude": "location",
}
STAGE_NAMES = (
    "raw", "filtering", "privacy", "dedup", "quality", "labeling",
    "evaluation", "version",
)
DATASET_TYPES = frozenset({
    "sft", "preference", "tool_use", "planning", "agent_trajectory",
    "failure", "hard_example", "evaluation", "regression", "reward",
    "rag", "synthetic", "distillation",
})
FACTORY_MODES = frozenset({"shared_training", "tenant_training", "analysis"})


def _canonical(value: Any) -> bytes:
    """Canonical JSON is the sole serialization used for hashes and writes."""
    def default(item: Any) -> str:
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError(f"unsupported manifest value: {type(item)!r}")

    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=default,
    ).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


@dataclass(frozen=True)
class RawSample:
    sample_id: str
    tenant_id: str
    env: str
    source: str
    consent_scope: str
    payload: Mapping[str, Any]
    pii_types: tuple[str, ...] = ()
    trajectory_id: str = ""
    quality_score: float = 1.0
    label_source: str = "unlabeled"
    retention: str = "90d"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        for name in ("sample_id", "tenant_id", "env", "source", "retention"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} is required")
        if self.env not in {"sim", "prod"}:
            raise ValueError(f"unsupported env: {self.env!r}")
        if self.consent_scope not in {"none", "own_models", "shared_models", "absent"}:
            raise ValueError(f"unsupported consent_scope: {self.consent_scope!r}")
        if not isinstance(self.payload, Mapping):
            raise TypeError("payload must be a mapping")
        if not 0 <= self.quality_score <= 1:
            raise ValueError("quality_score must be between 0 and 1")


@dataclass(frozen=True)
class PreparedSample:
    sample_id: str
    tenant_id: str
    env: str
    source: str
    consent_scope: str
    payload: Mapping[str, Any]
    pii_types: tuple[str, ...]
    trajectory_id: str
    quality_score: float
    label_source: str
    retention: str
    created_at: datetime
    redaction_version: str
    privacy_class: str = "standard"
    evaluation_status: str = "not_evaluated"
    content_hash: str = ""


@dataclass(frozen=True)
class StageManifest:
    stage: str
    sample_ids: tuple[str, ...]
    excluded_sample_ids: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "sample_ids": list(self.sample_ids),
            "excluded_sample_ids": list(self.excluded_sample_ids),
            "metadata": self.metadata,
        }


@dataclass(frozen=True)
class FactoryResult:
    tenant_id: str
    env: str
    dataset_name: str
    dataset_type: str
    samples: tuple[PreparedSample, ...]
    manifests: Mapping[str, StageManifest]
    manifest_hash: str
    training_eligible: bool

    @property
    def stage_names(self) -> tuple[str, ...]:
        return STAGE_NAMES


class _NullManifestStore:
    async def put_manifest(self, key: str, body: bytes) -> None:
        return None


class LakeManifestStore:
    """Thin adapter over the existing object-storage contract."""

    def __init__(self, bucket: str | None = None) -> None:
        self.bucket = bucket

    async def put_manifest(self, key: str, body: bytes) -> None:
        from agent.data import lake
        from map_platform.object_storage import object_storage

        bucket = self.bucket or lake.DATASETS_BUCKET
        await lake.ensure_buckets((bucket,))
        await object_storage.put(
            key, body, mime="application/json", bucket=bucket)


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            pii_type = PII_KEYS.get(str(key).lower())
            redacted[key] = (
                f"[REDACTED:{pii_type}]" if pii_type else _redact(item)
            )
        return redacted
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, tuple):
        return [_redact(item) for item in value]
    return value


def _sample_record(sample: RawSample | PreparedSample) -> dict[str, Any]:
    result = {
        "sample_id": sample.sample_id,
        "tenant_id": sample.tenant_id,
        "env": sample.env,
        "source": sample.source,
        "consent_scope": sample.consent_scope,
        "payload": sample.payload,
        "quality_score": sample.quality_score,
        "label_source": sample.label_source,
        "retention": sample.retention,
        "trajectory_id": sample.trajectory_id,
    }
    if isinstance(sample, PreparedSample):
        result.update({
            "pii_types": list(sample.pii_types),
            "redaction_version": sample.redaction_version,
            "privacy_class": sample.privacy_class,
            "evaluation_status": sample.evaluation_status,
            "content_hash": sample.content_hash,
        })
    else:
        result["pii_types"] = list(sample.pii_types)
    return result


class DatasetFactory:
    """Build and persist a deterministic dataset manifest."""

    def __init__(
        self,
        *,
        manifest_store: ManifestStore | None = None,
        redaction_version: str = "pii-v1",
        filter_predicate: Callable[[RawSample], bool] | None = None,
        labeler: Callable[[PreparedSample], str] | None = None,
        evaluator: Callable[[PreparedSample], str] | None = None,
    ) -> None:
        self.manifest_store = manifest_store or _NullManifestStore()
        if not redaction_version.strip():
            raise ValueError("redaction_version is required")
        self.redaction_version = redaction_version
        self.filter_predicate = filter_predicate
        self.labeler = labeler
        self.evaluator = evaluator

    @staticmethod
    def assert_no_leakage(
        train: Sequence[Any], evaluation: Sequence[Any], *,
        held_out: Sequence[Any] = (), rsi_visible: Sequence[Any] = (),
    ) -> LeakageReport:
        return assert_no_dataset_leakage(
            train, evaluation, held_out=held_out, rsi_visible=rsi_visible)

    async def build(
        self,
        *,
        tenant_id: str,
        env: str,
        dataset_name: str,
        dataset_type: str,
        samples: Sequence[RawSample],
        mode: str = "shared_training",
        min_quality_score: float = 0.0,
    ) -> FactoryResult:
        if env not in {"sim", "prod"}:
            raise ValueError(f"unsupported env: {env!r}")
        if not dataset_name.strip() or not tenant_id.strip():
            raise ValueError("tenant_id and dataset_name are required")
        if dataset_type not in DATASET_TYPES:
            raise ValueError(f"unsupported dataset_type: {dataset_type!r}")
        if mode not in FACTORY_MODES:
            raise ValueError(f"unsupported factory mode: {mode!r}")
        if not 0 <= min_quality_score <= 1:
            raise ValueError("min_quality_score must be between 0 and 1")
        raw = tuple(sorted(samples, key=lambda item: item.sample_id))
        if any(item.tenant_id != tenant_id or item.env != env for item in raw):
            raise ValueError("all samples must belong to the requested tenant/env")
        # Preflight all hard gates before writing even the raw manifest.
        for sample in raw:
            for pii_type in sample.pii_types:
                if pii_type not in KNOWN_PII_TYPES:
                    raise UnknownPIIType(f"unknown PII type: {pii_type}")
            if mode == "shared_training":
                assert_may_enter_shared_dataset(sample)
            elif mode == "tenant_training" and sample.consent_scope not in {
                    "own_models", CONSENT_SHARED_MODELS}:
                raise ConsentViolation(
                    f"sample {sample.sample_id!r} cannot enter tenant training: "
                    f"consent_scope={sample.consent_scope!r}")

        manifests: dict[str, StageManifest] = {}

        async def persist(stage: str, ids: Sequence[str], excluded: Sequence[str] = (), **meta: Any) -> None:
            manifest = StageManifest(
                stage=stage,
                sample_ids=tuple(sorted(ids)),
                excluded_sample_ids=tuple(sorted(excluded)),
                metadata=meta,
            )
            manifests[stage] = manifest
            body = _canonical({
                "dataset_name": dataset_name,
                "dataset_type": dataset_type,
                "tenant_id": tenant_id,
                "env": env,
                **manifest.as_dict(),
            })
            await self.manifest_store.put_manifest(
                f"{tenant_id}/{env}/{dataset_name}/{stage}.json", body)

        await persist("raw", [item.sample_id for item in raw], count=len(raw))
        filtered = tuple(
            item for item in raw
            if self.filter_predicate is None or self.filter_predicate(item)
        )
        await persist("filtering", [item.sample_id for item in filtered],
                      [item.sample_id for item in raw if item not in filtered])

        private = tuple(
            PreparedSample(
                sample_id=item.sample_id, tenant_id=item.tenant_id, env=item.env,
                source=item.source, consent_scope=item.consent_scope,
                payload=_redact(item.payload), pii_types=item.pii_types,
                trajectory_id=item.trajectory_id, quality_score=item.quality_score,
                label_source=item.label_source, retention=item.retention,
                created_at=item.created_at, redaction_version=self.redaction_version,
                content_hash=_sha(_redact(item.payload)),
            ) for item in filtered
        )
        await persist("privacy", [item.sample_id for item in private],
                      redaction_version=self.redaction_version)

        # Pick the highest-quality representative for duplicate payloads.  This
        # avoids an input-order dependency (and means a low-quality duplicate
        # cannot hide a usable sample before the quality gate).
        representatives: dict[str, PreparedSample] = {}
        for item in private:
            current = representatives.get(item.content_hash)
            if current is None or (item.quality_score, item.sample_id) > (
                    current.quality_score, current.sample_id):
                representatives[item.content_hash] = item
        deduped = sorted(representatives.values(), key=lambda item: item.sample_id)
        kept_ids = {item.sample_id for item in deduped}
        dedup_excluded = [item.sample_id for item in private if item.sample_id not in kept_ids]
        await persist("dedup", [item.sample_id for item in deduped], dedup_excluded)

        qualified = tuple(item for item in deduped if item.quality_score >= min_quality_score)
        await persist("quality", [item.sample_id for item in qualified],
                      sorted(set(dedup_excluded) | {
                          item.sample_id for item in deduped if item not in qualified
                      }),
                      min_quality_score=min_quality_score)

        labeled_items: list[PreparedSample] = []
        for item in qualified:
            label_source = self.labeler(item) if self.labeler else item.label_source
            if not isinstance(label_source, str) or not label_source.strip():
                raise ValueError(f"labeler returned empty label for {item.sample_id!r}")
            labeled_items.append(PreparedSample(
                **{**item.__dict__, "label_source": label_source}))
        labeled = tuple(labeled_items)
        await persist("labeling", [item.sample_id for item in labeled])
        evaluated_items: list[PreparedSample] = []
        for item in labeled:
            evaluation_status = (
                self.evaluator(item) if self.evaluator else item.evaluation_status)
            if not isinstance(evaluation_status, str) or not evaluation_status.strip():
                raise ValueError(
                    f"evaluator returned empty status for {item.sample_id!r}")
            evaluated_items.append(PreparedSample(
                **{**item.__dict__, "evaluation_status": evaluation_status}))
        evaluated = tuple(evaluated_items)
        await persist("evaluation", [item.sample_id for item in evaluated],
                      statuses={item.sample_id: item.evaluation_status for item in evaluated})
        eligible = mode != "analysis" and all(
            item.consent_scope == CONSENT_SHARED_MODELS
            if mode == "shared_training" else
            item.consent_scope in {"own_models", CONSENT_SHARED_MODELS}
            for item in evaluated
        )
        await persist("version", [item.sample_id for item in evaluated],
                      frozen=True, training_eligible=eligible,
                      manifest_hash=_sha([_sample_record(item) for item in evaluated]))
        final_payload = {
            "dataset_name": dataset_name,
            "dataset_type": dataset_type,
            "tenant_id": tenant_id,
            "env": env,
            "stages": [manifests[stage].as_dict() for stage in STAGE_NAMES],
            "samples": [_sample_record(item) for item in evaluated],
            "training_eligible": eligible,
        }
        return FactoryResult(
            tenant_id=tenant_id, env=env, dataset_name=dataset_name,
            dataset_type=dataset_type, samples=evaluated, manifests=manifests,
            manifest_hash=_sha(final_payload), training_eligible=eligible,
        )


class DatasetRepository:
    """Small async repository enforcing the frozen-version write boundary."""

    def __init__(self, session: Any) -> None:
        self.session = session

    @staticmethod
    def _factory_result_plan(
        *, tenant_id: str, env: str, dataset_name: str, dataset_type: str,
        version: int, manifest_uri: str, result: FactoryResult,
    ) -> dict[str, Any]:
        """Validate every mutable Factory input before opening a write path.

        Factory payloads are consulted only to recompute the already-redacted
        manifest hash.  They never enter this returned, database-bound plan.
        """
        if (type(result) is not FactoryResult or env not in {"sim", "prod"} or
                dataset_type not in DATASET_TYPES or type(version) is not int or version < 1 or
                any(type(value) is not str or not value.strip() for value in (
                    tenant_id, dataset_name, dataset_type, manifest_uri))):
            raise DatasetFactoryResultConflict("factory result is invalid")
        if (result.tenant_id, result.env, result.dataset_name, result.dataset_type) != (
                tenant_id, env, dataset_name, dataset_type):
            raise DatasetFactoryResultConflict("factory result scope conflicts")
        if (type(result.manifest_hash) is not str or len(result.manifest_hash) != 64 or
                any(char not in "0123456789abcdef" for char in result.manifest_hash) or
                type(result.training_eligible) is not bool or type(result.samples) is not tuple or
                type(result.manifests) is not dict or tuple(result.manifests) != STAGE_NAMES):
            raise DatasetFactoryResultConflict("factory result is invalid")
        sample_ids: set[str] = set()
        sample_rows: list[dict[str, Any]] = []
        for sample in result.samples:
            if type(sample) is not PreparedSample:
                raise DatasetFactoryResultConflict("factory result is invalid")
            if (sample.tenant_id, sample.env) != (tenant_id, env) or sample.sample_id in sample_ids:
                raise DatasetFactoryResultConflict("factory result scope conflicts")
            if (type(sample.trajectory_id) is not str or
                    any(type(value) is not str or not value.strip() for value in (
                    sample.sample_id, sample.source, sample.consent_scope,
                    sample.label_source, sample.retention, sample.redaction_version,
                    sample.privacy_class, sample.evaluation_status, sample.content_hash)) or
                    sample.consent_scope not in {"none", "own_models", "shared_models", "absent"} or
                    sample.source == "synthetic" or isinstance(sample.quality_score, bool) or
                    not isinstance(sample.quality_score, Real) or
                    not math.isfinite(float(sample.quality_score)) or
                    not 0 <= float(sample.quality_score) <= 1 or
                    type(sample.pii_types) is not tuple or
                    any(type(item) is not str or item not in KNOWN_PII_TYPES for item in sample.pii_types) or
                    not isinstance(sample.created_at, datetime) or not isinstance(sample.payload, Mapping) or
                    sample.content_hash != _sha(sample.payload)):
                raise DatasetFactoryResultConflict("factory result governance is invalid")
            sample_ids.add(sample.sample_id)
            created_at = sample.created_at
            if created_at.tzinfo is not None:
                if created_at.utcoffset() is None:
                    raise DatasetFactoryResultConflict("factory result governance is invalid")
                created_at = created_at.astimezone(timezone.utc).replace(tzinfo=None)
            sample_rows.append({
                "sample_id": sample.sample_id, "tenant_id": tenant_id,
                "source": sample.source, "consent_scope": sample.consent_scope,
                "trajectory_id": sample.trajectory_id, "env": env,
                "privacy_class": sample.privacy_class,
                "redaction_version": sample.redaction_version,
                "label_source": sample.label_source,
                "quality_score": float(sample.quality_score), "created_at": created_at,
                "retention": sample.retention,
                "content_uri": f"{manifest_uri}#sample/{sample.sample_id}",
                "content_hash": sample.content_hash,
                "metadata_json": {
                    "evaluation_status": sample.evaluation_status,
                    "pii_types": list(sample.pii_types),
                },
            })
        for stage in STAGE_NAMES:
            manifest = result.manifests[stage]
            if (type(manifest) is not StageManifest or manifest.stage != stage or
                    type(manifest.sample_ids) is not tuple or
                    type(manifest.excluded_sample_ids) is not tuple or
                    type(manifest.metadata) is not dict or
                    tuple(sorted(set(manifest.sample_ids))) != manifest.sample_ids or
                    tuple(sorted(set(manifest.excluded_sample_ids))) != manifest.excluded_sample_ids or
                    set(manifest.sample_ids) & set(manifest.excluded_sample_ids)):
                raise DatasetFactoryResultConflict("factory result is invalid")
        version_manifest = result.manifests["version"]
        if (version_manifest.sample_ids != tuple(sorted(sample_ids)) or
                version_manifest.metadata.get("manifest_hash") != _sha([
                    _sample_record(sample) for sample in result.samples])):
            raise DatasetFactoryResultConflict("factory result conflicts")
        expected_hash = _sha({
            "dataset_name": dataset_name, "dataset_type": dataset_type,
            "tenant_id": tenant_id, "env": env,
            "stages": [result.manifests[stage].as_dict() for stage in STAGE_NAMES],
            "samples": [_sample_record(sample) for sample in result.samples],
            "training_eligible": result.training_eligible,
        })
        if expected_hash != result.manifest_hash:
            raise DatasetFactoryResultConflict("factory result conflicts")
        quality_score = min((row["quality_score"] for row in sample_rows), default=0.0)
        lineage = {
            "factory_manifest_hash": result.manifest_hash,
            "factory_stage_hash": _sha([
                result.manifests[stage].as_dict() for stage in STAGE_NAMES]),
            "training_eligible": result.training_eligible,
        }
        return {
            "tenant_id": tenant_id, "env": env, "dataset_name": dataset_name,
            "dataset_type": dataset_type, "version": version, "manifest_uri": manifest_uri,
            "manifest_hash": result.manifest_hash, "sample_rows": tuple(sample_rows),
            "quality_score": quality_score, "lineage": lineage,
        }

    async def persist_factory_result(
        self, *, tenant_id: str, env: str, dataset_name: str, dataset_type: str,
        version: int, manifest_uri: str, result: FactoryResult,
    ) -> Any:
        """Persist an exact Factory result as a draft Registry version.

        This is deliberately below approval/freeze: it creates only a draft
        version and replays an exact durable write without adding sample bytes.
        """
        plan = self._factory_result_plan(
            tenant_id=tenant_id, env=env, dataset_name=dataset_name,
            dataset_type=dataset_type, version=version, manifest_uri=manifest_uri,
            result=result)
        if self.session.in_transaction():
            raise DatasetFactoryResultConflict("factory result transaction is active")
        from sqlalchemy import select
        from agent.domain.dataset_models import Dataset, DatasetSample, DatasetSplit, DatasetVersion
        async with self.session.begin():
            dataset = await self.session.scalar(select(Dataset).where(
                Dataset.tenant_id == tenant_id, Dataset.name == dataset_name))
            if dataset is not None and dataset.dataset_type != dataset_type:
                raise DatasetFactoryResultConflict("factory result conflicts")
            existing_version = None
            if dataset is not None:
                existing_version = await self.session.scalar(select(DatasetVersion).where(
                    DatasetVersion.dataset_id == dataset.id, DatasetVersion.version == version))
            existing_samples = list((await self.session.scalars(select(DatasetSample).where(
                DatasetSample.sample_id.in_([row["sample_id"] for row in plan["sample_rows"]])))).all())
            if existing_version is not None:
                if (existing_version.status, existing_version.is_frozen) not in {
                        ("draft", False), ("approved", False), ("frozen", True)}:
                    raise DatasetFactoryResultConflict("factory result conflicts")
                expected_version = {
                    "tenant_id": tenant_id, "env": env, "manifest_uri": manifest_uri,
                    "manifest_hash": plan["manifest_hash"], "sample_count": len(plan["sample_rows"]),
                    "quality_score": plan["quality_score"],
                    "lineage": plan["lineage"], "created_by": "dataset-factory",
                }
                if any(getattr(existing_version, name) != value
                       for name, value in expected_version.items()):
                    raise DatasetFactoryResultConflict("factory result conflicts")
                splits = list((await self.session.scalars(select(DatasetSplit).where(
                    DatasetSplit.dataset_version_id == existing_version.id))).all())
                if len(splits) != 1 or splits[0].name != "train":
                    raise DatasetFactoryResultConflict("factory result conflicts")
                split = splits[0]
                if (split.tenant_id, split.env, split.sample_count,
                                     split.manifest_uri) != (
                                        tenant_id, env, len(plan["sample_rows"]), manifest_uri):
                    raise DatasetFactoryResultConflict("factory result conflicts")
                rows_for_version = list((await self.session.scalars(select(DatasetSample).where(
                    DatasetSample.dataset_version_id == existing_version.id))).all())
                expected_samples = {row["sample_id"]: row for row in plan["sample_rows"]}
                if (len(rows_for_version) != len(expected_samples) or
                        {row.sample_id for row in rows_for_version} != set(expected_samples) or
                        any(any(getattr(row, key) != value for key, value in expected.items())
                            for row in rows_for_version for expected in [expected_samples[row.sample_id]])):
                    raise DatasetFactoryResultConflict("factory result conflicts")
                return existing_version
            if existing_samples:
                raise DatasetFactoryResultConflict("factory result conflicts")
            if dataset is None:
                dataset = Dataset(
                    tenant_id=tenant_id, name=dataset_name, dataset_type=dataset_type,
                    created_by="dataset-factory")
                self.session.add(dataset)
                await self.session.flush()
            registry_version = DatasetVersion(
                dataset_id=dataset.id, tenant_id=tenant_id, env=env, version=version,
                manifest_uri=manifest_uri, manifest_hash=plan["manifest_hash"],
                sample_count=len(plan["sample_rows"]), quality_score=plan["quality_score"],
                status="draft", is_frozen=False, lineage=plan["lineage"],
                created_by="dataset-factory")
            self.session.add(registry_version)
            await self.session.flush()
            split = DatasetSplit(
                dataset_version_id=registry_version.id, tenant_id=tenant_id, env=env,
                name="train", sample_count=len(plan["sample_rows"]), manifest_uri=manifest_uri)
            self.session.add(split)
            await self.session.flush()
            for row in plan["sample_rows"]:
                self.session.add(DatasetSample(
                    **row, dataset_id=dataset.id, dataset_version_id=registry_version.id,
                    split_id=split.id))
            await self.session.flush()
            return registry_version

    async def create_dataset(self, *, tenant_id: str, name: str,
                             dataset_type: str, **kwargs: Any) -> Any:
        from agent.domain.dataset_models import Dataset
        row = Dataset(tenant_id=tenant_id, name=name, dataset_type=dataset_type, **kwargs)
        self.session.add(row)
        await self.session.flush()
        return row

    async def create_version(self, *, dataset_id: str, tenant_id: str, env: str,
                             manifest_uri: str, manifest_hash: str,
                             version: int = 1, **kwargs: Any) -> Any:
        from agent.domain.dataset_models import DatasetVersion
        row = DatasetVersion(
            dataset_id=dataset_id, tenant_id=tenant_id, env=env,
            version=version, manifest_uri=manifest_uri,
            manifest_hash=manifest_hash, **kwargs)
        self.session.add(row)
        await self.session.flush()
        return row

    async def _version(self, version_id: str) -> Any:
        from sqlalchemy import select
        from agent.domain.dataset_models import DatasetVersion
        return (await self.session.execute(
            select(DatasetVersion).where(DatasetVersion.id == version_id)
        )).scalar_one()

    async def update_version(self, version_id: str, **changes: Any) -> Any:
        row = await self._version(version_id)
        if row.is_frozen:
            raise DatasetFrozenError(f"dataset version {version_id} is frozen")
        for key, value in changes.items():
            if key in {"id", "dataset_id", "tenant_id", "version"}:
                raise ValueError(f"immutable version field: {key}")
            setattr(row, key, value)
        await self.session.flush()
        return row

    async def approve_version(
        self,
        version_id: str,
        *,
        approved_by: str,
        reason: str,
        proposal_ref: str,
        approved_at: datetime | None = None,
    ) -> Any:
        """Record complete human evidence before a version can freeze."""
        row = await self._version(version_id)
        if row.is_frozen:
            raise DatasetFrozenError(f"dataset version {version_id} is frozen")
        evidence = {
            "approved_by": approved_by,
            "approval_reason": reason,
            "proposal_ref": proposal_ref,
        }
        if any(not isinstance(value, str) or not value.strip()
               for value in evidence.values()):
            raise DatasetApprovalError(
                "approval requires approved_by, reason, and proposal_ref")
        row.approved_by = approved_by.strip()
        row.approval_reason = reason.strip()
        row.proposal_ref = proposal_ref.strip()
        row.approved_at = approved_at or datetime.now(timezone.utc).replace(tzinfo=None)
        row.status = "approved"
        await self.session.flush()
        return row

    async def freeze_version(self, version_id: str) -> Any:
        row = await self._version(version_id)
        if row.is_frozen:
            return row
        if row.status != "approved":
            raise DatasetApprovalError(
                "dataset version must be approved before freeze")
        if any(not isinstance(value, str) or not value.strip() for value in (
                row.approved_by, row.approval_reason, row.proposal_ref)) or (
                    row.approved_at is None):
            raise DatasetApprovalError(
                "dataset version approval evidence is incomplete")
        row.status = "frozen"
        row.is_frozen = True
        row.frozen_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await self.session.flush()
        return row
