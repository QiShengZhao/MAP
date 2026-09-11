"""3G1 pre-job adapters backed by the 3E Dataset Factory and Registry.

Only ``data_window`` -> ``dataset_build`` -> ``quality_gate`` is implemented
here.  Training, model evaluation, shadow, canary, and production remain
injected stages of :class:`ContinuousTrainingService`.
"""
from __future__ import annotations

import inspect
import math
from datetime import datetime, timezone
from numbers import Real
from typing import Any, Awaitable, Callable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.intelligence.continuous.training import TriggerEvent
from agent.intelligence.dataset.factory import (
    DatasetFactory,
    DatasetRepository,
    FactoryResult,
    PreparedSample,
    RawSample,
)
from agent.intelligence.dataset.publication import (
    DatasetBuildPublicationReceipt,
    DatasetBuildPublicationRequest,
)
from agent.intelligence.dataset.parquet import DATASET_PUBLISHED_BUCKET
from agent.domain.dataset_models import Dataset, DatasetSample, DatasetSplit, DatasetVersion


class ContinuousDatasetAdapterError(ValueError):
    """Stable pre-job adapter failure; no raw provider details escape."""


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ContinuousDatasetAdapterError(f"{name}_invalid")
    result = float(value)
    if not math.isfinite(result):
        raise ContinuousDatasetAdapterError(f"{name}_invalid")
    return result


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContinuousDatasetAdapterError(f"{name}_required")
    return value.strip()


async def _invoke_provider(provider: Callable[..., Any], *, event: TriggerEvent,
                           stage: str, context: Mapping[str, Any]) -> Any:
    try:
        params = inspect.signature(provider).parameters
    except (TypeError, ValueError):
        params = {}
    values = {"event": event, "stage": stage, "context": context}
    try:
        if any(param.kind == inspect.Parameter.VAR_KEYWORD
               for param in params.values()):
            result = provider(**values)
        elif params:
            kwargs = {name: values[name] for name in values if name in params}
            result = provider(**kwargs) if kwargs else provider(event)
        else:
            result = provider(event)
        return await result if inspect.isawaitable(result) else result
    except ContinuousDatasetAdapterError:
        raise
    except Exception as exc:
        raise ContinuousDatasetAdapterError("data_window_provider_failed") from exc


class DatasetRegistryTrainingAdapters:
    """Implement the first three continuous-training stages with 3E authority."""

    def __init__(self, session: AsyncSession, *, tenant_id: str,
                 window_provider: Callable[..., Any], approval_checker: Callable[..., Any],
                 dataset_name: str,
                 dataset_type: str = "sft", min_quality_score: float = 0.8,
                 min_samples: int = 1,
                 dataset_factory: DatasetFactory | None = None,
                 publication_service: Any | None = None) -> None:
        if not isinstance(session, AsyncSession):
            raise ContinuousDatasetAdapterError("session_required")
        self.tenant_id = _required(tenant_id, "tenant_id")
        if not callable(window_provider):
            raise ContinuousDatasetAdapterError("window_provider_required")
        if not callable(approval_checker):
            raise ContinuousDatasetAdapterError("approval_checker_required")
        self.window_provider = window_provider
        self.approval_checker = approval_checker
        self.dataset_name = _required(dataset_name, "dataset_name")
        self.dataset_type = _required(dataset_type, "dataset_type")
        self.min_quality_score = _finite(min_quality_score, "min_quality_score")
        if not 0 <= self.min_quality_score <= 1:
            raise ContinuousDatasetAdapterError("min_quality_score_invalid")
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
            raise ContinuousDatasetAdapterError("min_samples_invalid")
        self.min_samples = min_samples
        self.session = session
        self.dataset_factory = dataset_factory or DatasetFactory()
        # Publication is explicit: a frozen Registry version is not evidence
        # that a governed Parquet object/inventory exists.
        self.publication_service = publication_service
        self._factory_results: dict[str, FactoryResult] = {}

    def _event_scope(self, event: TriggerEvent) -> None:
        if not isinstance(event, TriggerEvent) or event.tenant_id != self.tenant_id:
            raise ContinuousDatasetAdapterError("event tenant scope mismatch")

    @staticmethod
    def _sample_scope(event: TriggerEvent, sample: RawSample) -> None:
        if sample.tenant_id != event.tenant_id or sample.env != event.env:
            raise ContinuousDatasetAdapterError("window sample scope mismatch")
        if sample.consent_scope not in {"own_models", "shared_models"}:
            raise ContinuousDatasetAdapterError("window sample consent is not training eligible")

    async def data_window(self, *, event: TriggerEvent, stage: str = "data_window",
                          context: Mapping[str, Any] | None = None,
                          **_kwargs: Any) -> dict[str, Any]:
        self._event_scope(event)
        raw = await _invoke_provider(
            self.window_provider, event=event, stage=stage, context=context or {})
        if not isinstance(raw, Mapping):
            raise ContinuousDatasetAdapterError("data_window_output_invalid")
        for name, expected in (("tenant_id", event.tenant_id), ("env", event.env),
                               ("task_key", event.task_key),
                               ("task_version", event.task_version)):
            if raw.get(name) != expected:
                raise ContinuousDatasetAdapterError("window scope mismatch")
        window_id = _required(raw.get("window_id"), "window_id")
        samples = raw.get("samples")
        if not isinstance(samples, Sequence) or isinstance(samples, (str, bytes)):
            raise ContinuousDatasetAdapterError("window samples_invalid")
        samples = tuple(samples)
        for sample in samples:
            if not isinstance(sample, RawSample):
                raise ContinuousDatasetAdapterError("window sample_type_invalid")
            self._sample_scope(event, sample)
        return {
            "passed": True, "tenant_id": event.tenant_id, "env": event.env,
            "task_key": event.task_key, "task_version": event.task_version,
            "window_id": window_id, "samples": samples,
            "lineage": dict(raw.get("lineage", {})) if isinstance(raw.get("lineage", {}), Mapping) else {},
        }

    def _dataset_identity(self, event: TriggerEvent) -> str:
        return f"{self.dataset_name}:{event.task_key}:{event.env}"

    async def dataset_build(self, *, event: TriggerEvent, stage: str = "dataset_build",
                            context: Mapping[str, Any] | None = None,
                            **_kwargs: Any) -> dict[str, Any]:
        self._event_scope(event)
        window = (context or {}).get("data_window")
        if not isinstance(window, Mapping) or window.get("passed") is not True:
            raise ContinuousDatasetAdapterError("data_window_required")
        samples = window.get("samples")
        if not isinstance(samples, tuple):
            raise ContinuousDatasetAdapterError("data_window_not_normalized")
        try:
            built = await self.dataset_factory.build(
                tenant_id=event.tenant_id, env=event.env,
                dataset_name=self._dataset_identity(event),
                dataset_type=self.dataset_type, samples=samples,
                mode="tenant_training", min_quality_score=self.min_quality_score)
        except ContinuousDatasetAdapterError:
            raise
        except Exception as exc:
            raise ContinuousDatasetAdapterError("dataset_factory_failed") from exc

        dataset_name = self._dataset_identity(event)
        try:
            async with self.session.begin_nested():
                dataset = await self.session.scalar(select(Dataset).where(
                    Dataset.tenant_id == self.tenant_id, Dataset.name == dataset_name))
                if dataset is None:
                    dataset = await DatasetRepository(self.session).create_dataset(
                        tenant_id=self.tenant_id, name=dataset_name,
                        dataset_type=self.dataset_type,
                        created_by="continuous-training")
                version = await self.session.scalar(select(DatasetVersion).where(
                    DatasetVersion.dataset_id == dataset.id,
                    DatasetVersion.version == event.task_version))
                if version is not None:
                    if (version.tenant_id != self.tenant_id or version.env != event.env or
                            version.manifest_hash != built.manifest_hash):
                        raise ContinuousDatasetAdapterError("dataset_version_conflict")
                else:
                    quality = min((item.quality_score for item in built.samples), default=0.0)
                    version = await DatasetRepository(self.session).create_version(
                        dataset_id=dataset.id, tenant_id=self.tenant_id, env=event.env,
                        manifest_uri=(f"datasets/{self.tenant_id}/{event.env}/"
                                      f"{event.task_key}/v{event.task_version}/manifest.json"),
                        manifest_hash=built.manifest_hash, version=event.task_version,
                        sample_count=len(built.samples), quality_score=quality,
                        status="draft", is_frozen=False,
                        lineage={**event.as_lineage(), "window_id": window["window_id"]},
                        policy_snapshot={"min_quality_score": self.min_quality_score},
                        created_by="continuous-training")
                    split = DatasetSplit(
                        dataset_version_id=version.id, tenant_id=self.tenant_id,
                        env=event.env, name="train", sample_count=len(built.samples),
                        manifest_uri=version.manifest_uri)
                    self.session.add(split)
                    await self.session.flush()
                    for item in built.samples:
                        self.session.add(DatasetSample(
                            sample_id=item.sample_id, tenant_id=self.tenant_id,
                            source=item.source, consent_scope=item.consent_scope,
                            trajectory_id=item.trajectory_id, dataset_id=dataset.id,
                            dataset_version_id=version.id, split_id=split.id, env=event.env,
                            privacy_class=item.privacy_class,
                            redaction_version=item.redaction_version,
                            label_source=item.label_source, quality_score=item.quality_score,
                            created_at=item.created_at.replace(tzinfo=None)
                            if item.created_at.tzinfo else item.created_at,
                            retention=item.retention, content_hash=item.content_hash,
                            metadata_json={"evaluation_status": item.evaluation_status},
                        ))
                    await self.session.flush()
        except ContinuousDatasetAdapterError:
            raise
        except Exception as exc:
            raise ContinuousDatasetAdapterError("dataset_registry_write_failed") from exc
        self._factory_results[version.id] = built
        return {
            "passed": True, "tenant_id": self.tenant_id, "env": event.env,
            "task_key": event.task_key, "task_version": event.task_version,
            "dataset_id": dataset.id, "dataset_version_id": version.id,
            "manifest_hash": built.manifest_hash, "sample_count": version.sample_count,
            "quality_score": version.quality_score,
            "training_eligible": built.training_eligible,
            "lineage": {**event.as_lineage(), "window_id": window["window_id"],
                         "manifest_hash": built.manifest_hash},
        }

    async def _factory_result_for_quality_gate(self, *, event: TriggerEvent,
                                               window: Mapping[str, Any],
                                               built: Mapping[str, Any],
                                               version_id: str) -> FactoryResult:
        """Use a strict in-process handoff, or deterministically rebuild it.

        The FactoryResult is intentionally not put into stage output/lineage:
        it contains sample payloads.  On a process retry the same normalized
        window is rebuilt through the existing deterministic Factory contract.
        """
        candidate = self._factory_results.get(version_id)
        if candidate is None:
            samples = window.get("samples")
            if not isinstance(samples, tuple) or any(type(item) is not RawSample for item in samples):
                raise ContinuousDatasetAdapterError("publication_window_invalid")
            try:
                candidate = await self.dataset_factory.build(
                    tenant_id=event.tenant_id, env=event.env,
                    dataset_name=self._dataset_identity(event),
                    dataset_type=self.dataset_type, samples=samples,
                    mode="tenant_training", min_quality_score=self.min_quality_score)
            except Exception:
                raise ContinuousDatasetAdapterError("publication_factory_rebuild_failed") from None
        if type(candidate) is not FactoryResult:
            raise ContinuousDatasetAdapterError("publication_factory_result_invalid")
        if (candidate.manifest_hash != built.get("manifest_hash") or
                len(candidate.samples) != built.get("sample_count") or
                candidate.training_eligible is not built.get("training_eligible")):
            raise ContinuousDatasetAdapterError("publication_factory_result_mismatch")
        return candidate

    @staticmethod
    def _publication_evidence(receipt: DatasetBuildPublicationReceipt) -> dict[str, Any]:
        return {
            "request_fingerprint": receipt.request_fingerprint,
            "dataset_version_id": receipt.dataset_version_id,
            "manifest_hash": receipt.manifest_hash,
            "object_bucket": receipt.object_bucket,
            "object_key": receipt.object_key,
            "content_sha256": receipt.content_sha256,
            "row_count": receipt.row_count,
            "training_eligible": receipt.training_eligible,
            "published_at": receipt.published_at,
        }

    @staticmethod
    def _valid_publication_receipt(receipt: Any, *, event: TriggerEvent,
                                  dataset_id: str, version_id: str,
                                  manifest_hash: str, request_id: str,
                                  row_count: int) -> bool:
        if type(receipt) is not DatasetBuildPublicationReceipt:
            return False
        expected_key = f"datasets/{event.tenant_id}/{event.env}/{dataset_id}/v{event.task_version}.parquet"
        if (receipt.completed is not True or receipt.request_id != request_id or
                receipt.tenant_id != event.tenant_id or
                receipt.env != event.env or receipt.dataset_id != dataset_id or
                receipt.dataset_version_id != version_id or
                receipt.version != event.task_version or
                receipt.manifest_hash != manifest_hash or
                receipt.object_bucket != DATASET_PUBLISHED_BUCKET or
                receipt.object_key != expected_key or receipt.row_count != row_count or
                receipt.training_eligible is not True or
                type(receipt.row_count) is not int or receipt.row_count < 1):
            return False
        hashes = (receipt.request_fingerprint, receipt.content_sha256)
        if any(not isinstance(value, str) or len(value) != 64 or
               any(char not in "0123456789abcdef" for char in value) for value in hashes):
            return False
        identities = (receipt.object_bucket, receipt.object_key)
        if any(not isinstance(value, str) or not value or len(value) > 512 or
               "://" in value or "@" in value or "\\" in value or
               any(ord(char) < 32 or ord(char) == 127 for char in value) or
               any(marker in value.lower() for marker in
                   ("secret", "token", "password", "credential", "api_key",
                    "access_key", "authorization")) for value in identities):
            return False
        try:
            published_at = datetime.fromisoformat(receipt.published_at.replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            return False
        return published_at.tzinfo is not None and published_at.utcoffset() is not None

    async def quality_gate(self, *, event: TriggerEvent, stage: str = "quality_gate",
                           context: Mapping[str, Any] | None = None,
                           **_kwargs: Any) -> dict[str, Any]:
        self._event_scope(event)
        window = (context or {}).get("data_window")
        if not isinstance(window, Mapping) or window.get("passed") is not True:
            raise ContinuousDatasetAdapterError("data_window_required")
        if any(window.get(name) != expected for name, expected in (
                ("tenant_id", event.tenant_id), ("env", event.env),
                ("task_key", event.task_key), ("task_version", event.task_version))):
            raise ContinuousDatasetAdapterError("publication_window_scope_mismatch")
        built = (context or {}).get("dataset_build")
        if not isinstance(built, Mapping) or built.get("passed") is not True:
            raise ContinuousDatasetAdapterError("dataset_build_required")
        if any(built.get(name) != expected for name, expected in (
                ("tenant_id", event.tenant_id), ("env", event.env),
                ("task_key", event.task_key), ("task_version", event.task_version))):
            raise ContinuousDatasetAdapterError("dataset_build_scope_mismatch")
        if (not isinstance(built.get("dataset_id"), str) or not built["dataset_id"].strip() or
                type(built.get("sample_count")) is not int or built["sample_count"] < 0 or
                not isinstance(built.get("manifest_hash"), str) or len(built["manifest_hash"]) != 64):
            raise ContinuousDatasetAdapterError("dataset_build_scope_mismatch")
        version_id = _required(built.get("dataset_version_id"), "dataset_version_id")
        version = await self.session.scalar(select(DatasetVersion).where(
            DatasetVersion.id == version_id,
            DatasetVersion.tenant_id == self.tenant_id,
            DatasetVersion.env == event.env,
            DatasetVersion.version == event.task_version))
        if version is None:
            raise ContinuousDatasetAdapterError("dataset_version_scope_mismatch")
        if version.dataset_id != built["dataset_id"]:
            raise ContinuousDatasetAdapterError("dataset_version_scope_mismatch")
        if version.sample_count < self.min_samples:
            return {"passed": False, "reason": "no_qualified_samples",
                    "dataset_version_id": version.id}
        if version.quality_score < self.min_quality_score:
            return {"passed": False, "reason": "quality_below_threshold",
                    "dataset_version_id": version.id}
        if built.get("training_eligible") is not True:
            return {"passed": False, "reason": "training_ineligible",
                    "dataset_version_id": version.id}
        if not (version.is_frozen and version.status == "frozen"):
            approval = event.approval
            if approval is None:
                return {"passed": False, "reason": "approval_required_before_freeze",
                        "dataset_version_id": version.id}
            if approval.granted is not True:
                return {"passed": False, "reason": "approval_not_granted",
                        "dataset_version_id": version.id}
            if (approval.tenant_id, approval.env, approval.task_key,
                    approval.task_version) != event.scope:
                return {"passed": False, "reason": "approval_scope_mismatch",
                        "dataset_version_id": version.id}
            try:
                authorized = await _invoke_provider(
                    self.approval_checker, event=event, stage="approval_check",
                    context={"approval": approval})
            except ContinuousDatasetAdapterError:
                return {"passed": False, "reason": "approval_authority_failed",
                        "dataset_version_id": version.id}
            if authorized is not True:
                return {"passed": False, "reason": "approval_not_authorized",
                        "dataset_version_id": version.id}
            try:
                async with self.session.begin_nested():
                    repository = DatasetRepository(self.session)
                    await repository.approve_version(
                        version.id, approved_by=approval.approved_by,
                        reason=approval.reason, proposal_ref=approval.proposal_ref,
                        approved_at=approval.approved_at)
                    await repository.freeze_version(version.id)
            except Exception:
                raise ContinuousDatasetAdapterError("dataset_freeze_failed") from None
        if self.publication_service is None:
            return {"passed": False, "reason": "publication_authority_missing",
                    "dataset_version_id": version.id, "frozen": True, "retryable": True}
        try:
            factory = await self._factory_result_for_quality_gate(
                event=event, window=window, built=built, version_id=version.id)
            request_id = f"continuous-publication-{event.event_id}"
            receipt = await self.publication_service.publish(DatasetBuildPublicationRequest(
                request_id=request_id,
                tenant_id=event.tenant_id, env=event.env, dataset_id=built["dataset_id"],
                version=event.task_version, actor_id=version.approved_by,
                factory_result=factory))
        except Exception:
            return {"passed": False, "reason": "publication_failed",
                    "dataset_version_id": version.id, "frozen": True, "retryable": True}
        if not self._valid_publication_receipt(
                receipt, event=event, dataset_id=built["dataset_id"], version_id=version.id,
                manifest_hash=built["manifest_hash"], request_id=request_id,
                row_count=built["sample_count"]):
            return {"passed": False, "reason": "publication_receipt_invalid",
                    "dataset_version_id": version.id, "frozen": True, "retryable": True}
        # FactoryResult contains redacted-but-still-sensitive sample payloads.
        # Keep it only for a failed retry; successful publication releases it.
        self._factory_results.pop(version.id, None)
        return {"passed": True, "dataset_version_id": version.id, "frozen": True,
                "lineage": dict(version.lineage),
                "publication": self._publication_evidence(receipt)}


__all__ = ["ContinuousDatasetAdapterError", "DatasetRegistryTrainingAdapters"]
