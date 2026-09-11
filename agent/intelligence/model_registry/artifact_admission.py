"""Durable Model Registry admission guarded by the 3H2 byte authority.

The existing ``ModelAdmissionService`` remains the sole evaluator/benchmark
state transition.  This narrow asynchronous wrapper loads the registry-owned
artifact, obtains an explicitly injected verification report, then invokes
that service in one ORM transaction.  It never constructs ObjectStorage,
performs routing, or changes deployment state.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import inspect
import json
import math
from numbers import Real
from types import SimpleNamespace
from typing import Any, Iterable

from sqlalchemy import select

from agent.domain.model_registry_models import ModelArtifact, ModelVersion
from agent.intelligence.training.artifact_checksum import ArtifactChecksumDeclaration
from agent.intelligence.training.artifact_verification import (
    ArtifactObjectStoreVerificationService, ArtifactVerificationReport,
)

from .service import BenchmarkEvidence, ModelAdmissionError, ModelAdmissionService, _coerce_benchmark


_IDENTITY_LIMIT = 256
_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")
_VERIFICATION_FAILURES = frozenset({
    "artifact_verification_authority_missing",
    "artifact_verification_authority_unavailable",
    "artifact_verification_receipt_invalid",
})
_ENVELOPE_FIELDS = frozenset({
    "artifact_id", "training_run_id", "artifact_uri", "sha256",
    "authority", "authority_version", "verified_at", "admission",
    "admission_sha256",
})
_ADMISSION_FIELDS = frozenset({"eval_suite_id", "required_benchmarks", "benchmarks"})
_BENCHMARK_FIELDS = frozenset({
    "eval_suite_id", "benchmark_name", "metric_name", "passed", "score",
    "threshold", "evidence", "required", "tenant_id", "env",
})
_MISSING = object()


def _identity(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > _IDENTITY_LIMIT:
        raise ModelAdmissionError("artifact scope is invalid")
    lowered = value.lower()
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise ModelAdmissionError("artifact scope is invalid")
    return value


def _finite(value: Any, *, nullable: bool = False) -> float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(float(value)):
        raise ModelAdmissionError("artifact admission identity is invalid")
    return float(value)


def _safe_json(value: Any) -> Any:
    """Strict JSON evidence; never coerce arbitrary objects with ``default=str``."""
    if value is None or type(value) is bool:
        return value
    if type(value) is int:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ModelAdmissionError("artifact admission identity is invalid")
        return value
    if type(value) is str:
        if (not value or len(value) > 4096 or any(ord(char) < 32 or ord(char) == 127 for char in value)
                or any(marker in value.lower() for marker in _SENSITIVE)):
            raise ModelAdmissionError("artifact admission identity is invalid")
        return value
    if type(value) is list:
        if len(value) > 256:
            raise ModelAdmissionError("artifact admission identity is invalid")
        return [_safe_json(item) for item in value]
    if type(value) is dict:
        if not value or len(value) > 128:
            raise ModelAdmissionError("artifact admission identity is invalid")
        normalized: dict[str, Any] = {}
        for key, nested in value.items():
            try:
                normalized_key = _identity(key)
            except ModelAdmissionError:
                raise ModelAdmissionError("artifact admission identity is invalid") from None
            normalized[normalized_key] = _safe_json(nested)
        return normalized
    raise ModelAdmissionError("artifact admission identity is invalid")


def _canonical_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise ModelAdmissionError("artifact admission identity is invalid") from None


def _admission_digest(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _strict_raw_benchmark(value: Any) -> SimpleNamespace:
    """Snapshot an ORM-like result before legacy coercion can change its meaning.

    ``_coerce_benchmark`` intentionally supports older callers by applying
    ``bool(...)``/``str(...)`` conversions.  Those conveniences are unsafe at
    this durable identity boundary: e.g. ``passed='false'`` becomes true.  Read
    and validate every field once, then normalize that immutable snapshot.
    """
    raw = {name: getattr(value, name, _MISSING) for name in _BENCHMARK_FIELDS}
    if any(type(raw[name]) is not str for name in (
            "eval_suite_id", "benchmark_name", "metric_name", "tenant_id", "env")):
        raise ModelAdmissionError("artifact admission identity is invalid")
    if type(raw["passed"]) is not bool or type(raw["required"]) is not bool:
        raise ModelAdmissionError("artifact admission identity is invalid")
    for name in ("score", "threshold"):
        if (isinstance(raw[name], bool) or not isinstance(raw[name], Real) or
                not math.isfinite(float(raw[name]))):
            raise ModelAdmissionError("artifact admission identity is invalid")
    if type(raw["evidence"]) is not dict:
        raise ModelAdmissionError("artifact admission identity is invalid")
    return SimpleNamespace(**raw)


def _benchmark_projection(value: Any) -> tuple[dict[str, Any], BenchmarkEvidence]:
    result = _coerce_benchmark(_strict_raw_benchmark(value))
    if (type(result.passed) is not bool or type(result.required) is not bool or
            not isinstance(result.evidence, dict)):
        raise ModelAdmissionError("artifact admission identity is invalid")
    projection = {
        "eval_suite_id": _identity(result.eval_suite_id),
        "benchmark_name": _identity(result.benchmark_name),
        "metric_name": _identity(result.metric_name),
        "passed": result.passed,
        "score": _finite(result.score),
        "threshold": _finite(result.threshold, nullable=True),
        "evidence": _safe_json(result.evidence),
        "required": result.required,
        "tenant_id": None if result.tenant_id is None else _identity(result.tenant_id),
        "env": None if result.env is None else _identity(result.env),
    }
    return projection, BenchmarkEvidence(**projection)


def _canonical_admission(eval_suite: Any, benchmarks: Iterable[Any],
                         required_benchmarks: Iterable[str] | None
                         ) -> tuple[dict[str, Any], Any, tuple[BenchmarkEvidence, ...], tuple[str, ...]]:
    try:
        suite_id = _identity(getattr(eval_suite, "id", ""))
        rows = tuple(_benchmark_projection(value) for value in benchmarks)
    except ModelAdmissionError:
        raise
    except Exception:
        raise ModelAdmissionError("artifact admission identity is invalid") from None
    projections = [item[0] for item in rows]
    normalized_rows = tuple(item[1] for item in rows)
    raw_required = (required_benchmarks if required_benchmarks is not None
                    else getattr(eval_suite, "required_benchmarks", None))
    if raw_required is None:
        required = tuple(row["benchmark_name"] for row in projections if row["required"])
    else:
        if isinstance(raw_required, str):
            raise ModelAdmissionError("artifact admission identity is invalid")
        try:
            required = tuple(_identity(value) for value in raw_required)
        except (ModelAdmissionError, TypeError):
            raise ModelAdmissionError("artifact admission identity is invalid") from None
    canonical = {
        "eval_suite_id": suite_id,
        "required_benchmarks": sorted(set(required)),
        "benchmarks": sorted(projections, key=lambda row: (
            row["benchmark_name"], row["metric_name"], row["eval_suite_id"])),
    }
    # Preserve existing gate semantics while ensuring its input is the exact
    # safe projection that was fingerprinted and later replayed.
    suite = SimpleNamespace(id=suite_id, required_benchmarks=tuple(canonical["required_benchmarks"]))
    return canonical, suite, normalized_rows, tuple(canonical["required_benchmarks"])


@dataclass(frozen=True)
class ModelArtifactAdmissionReceipt:
    """Secret-free durable outcome; never a routing/deployment receipt."""

    tenant_id: str
    env: str
    model_version_id: str
    artifact_id: str
    training_run_id: str
    status: str
    is_routable: bool
    artifact_status: str
    verification_reason: str


class ModelRegistryArtifactAdmissionService:
    """Require a registry-recorded verified artifact before evaluation/admission."""

    def __init__(self, session: Any, *, artifact_verifier: ArtifactObjectStoreVerificationService | Any,
                 authority: str, authority_version: str,
                 training_run_guard: Any | None = None) -> None:
        if not callable(getattr(session, "begin", None)) or not callable(
                getattr(artifact_verifier, "verify", None)):
            raise ModelAdmissionError("artifact verification authority is required")
        if training_run_guard is not None and not callable(
                getattr(training_run_guard, "validate", None)):
            raise ModelAdmissionError("training run admission guard is invalid")
        self._session = session
        self._artifact_verifier = artifact_verifier
        self._authority = _identity(authority)
        self._authority_version = _identity(authority_version)
        self._training_run_guard = training_run_guard

    async def _guard_training_run(self, *, tenant_id: str, env: str,
                                  model_version_id: str,
                                  training_run_id: str) -> None:
        """Run an optional, local training-completion authority in this transaction.

        Registry admission remains usable for imported models that have no
        TrainingRun authority.  The local training vertical injects this guard
        so an artifact cannot be admitted merely by copying a run id into
        mutable artifact lineage.  A guard is deliberately fail-closed: its
        exceptions and truthy non-bools are not public receipts.
        """
        if self._training_run_guard is None:
            return
        try:
            result = self._training_run_guard.validate(
                session=self._session, tenant_id=tenant_id, env=env,
                model_version_id=model_version_id,
                training_run_id=training_run_id)
            if inspect.isawaitable(result):
                result = await result
        except Exception:
            raise ModelAdmissionError("training_artifact_run_invalid") from None
        if result is not True:
            raise ModelAdmissionError("training_artifact_run_invalid")

    def _stored_envelope(self, *, version: ModelVersion, artifact: ModelArtifact,
                         declaration: ArtifactChecksumDeclaration,
                         training_run_id: str, admission: dict[str, Any]) -> dict[str, Any] | None:
        """Validate an immutable first-success binding before any byte read.

        A successful admission is durable identity evidence, not a cache that a
        later mutable ORM row or injected authority may overwrite.  Replays use
        this verified envelope directly and intentionally perform zero reads.
        """
        lineage = version.lineage
        if type(lineage) is not dict or "artifact_checksum" not in lineage:
            return None
        envelope = lineage["artifact_checksum"]
        if type(envelope) is not dict or frozenset(envelope) != _ENVELOPE_FIELDS:
            raise ModelAdmissionError("artifact admission conflicts")
        try:
            values = {name: envelope[name] for name in _ENVELOPE_FIELDS}
            for name in ("artifact_id", "training_run_id", "authority", "authority_version"):
                values[name] = _identity(values[name])
            verified_at = values["verified_at"]
            if not isinstance(verified_at, str):
                raise ValueError
            parsed = datetime.fromisoformat(verified_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError
            # Reconstructing validates the URI/hash grammar without exposing it
            # in the conflict error.
            ArtifactChecksumDeclaration(
                tenant_id=declaration.tenant_id, env=declaration.env,
                model_version_id=declaration.model_version_id,
                training_run_id=values["training_run_id"],
                artifact_uri=values["artifact_uri"], sha256=values["sha256"])
            stored_admission = envelope["admission"]
            if type(stored_admission) is not dict or frozenset(stored_admission) != _ADMISSION_FIELDS:
                raise ValueError
            stored_rows = stored_admission["benchmarks"]
            stored_required = stored_admission["required_benchmarks"]
            if type(stored_rows) is not list or type(stored_required) is not list:
                raise ValueError
            # Re-run every stored row through the same strict projection, then
            # require canonical order/shape rather than trusting JSON contents.
            reconstructed = []
            for row in stored_rows:
                if type(row) is not dict or frozenset(row) != _BENCHMARK_FIELDS:
                    raise ValueError
                projected, _normalized = _benchmark_projection(BenchmarkEvidence(**row))
                reconstructed.append(projected)
            expected_stored = {
                "eval_suite_id": _identity(stored_admission["eval_suite_id"]),
                "required_benchmarks": sorted(set(_identity(item) for item in stored_required)),
                "benchmarks": sorted(reconstructed, key=lambda row: (
                    row["benchmark_name"], row["metric_name"], row["eval_suite_id"])),
            }
            if stored_admission != expected_stored or envelope["admission_sha256"] != _admission_digest(stored_admission):
                raise ValueError
        except Exception:
            raise ModelAdmissionError("artifact admission conflicts") from None
        if (values["artifact_id"], values["training_run_id"], values["artifact_uri"],
                values["sha256"], values["authority"], values["authority_version"]) != (
                artifact.id, training_run_id, declaration.artifact_uri, declaration.sha256,
                self._authority, self._authority_version):
            raise ModelAdmissionError("artifact admission conflicts")
        if stored_admission != admission:
            raise ModelAdmissionError("artifact admission conflicts")
        if (version.status != "evaluated" or version.is_routable is not True or
                artifact.status != "verified"):
            raise ModelAdmissionError("artifact admission conflicts")
        return values

    @staticmethod
    def _declaration(version: ModelVersion, artifact: ModelArtifact,
                     training_run_id: str) -> ArtifactChecksumDeclaration:
        lineage = artifact.lineage
        if (type(lineage) is not dict or lineage.get("training_run_id") != training_run_id or
                artifact.status == "revoked"):
            raise ModelAdmissionError("artifact scope is invalid")
        try:
            return ArtifactChecksumDeclaration(
                tenant_id=version.tenant_id, env=version.env,
                model_version_id=version.id, training_run_id=training_run_id,
                artifact_uri=artifact.artifact_uri, sha256=artifact.content_hash)
        except Exception:
            # Registry metadata is untrusted at this cross-authority boundary;
            # do not put its URI/hash into a public exception.
            raise ModelAdmissionError("artifact_verification_receipt_invalid") from None

    async def _load(self, *, tenant_id: str, env: str, model_version_id: str,
                    artifact_id: str) -> tuple[ModelVersion, ModelArtifact]:
        version = await self._session.scalar(select(ModelVersion).where(
            ModelVersion.id == model_version_id,
            ModelVersion.tenant_id == tenant_id, ModelVersion.env == env))
        if version is None:
            raise ModelAdmissionError("artifact scope is invalid")
        artifact = await self._session.scalar(select(ModelArtifact).where(
            ModelArtifact.id == artifact_id,
            ModelArtifact.model_version_id == version.id,
            ModelArtifact.tenant_id == tenant_id, ModelArtifact.env == env))
        if artifact is None:
            raise ModelAdmissionError("artifact scope is invalid")
        return version, artifact

    async def admit(self, *, tenant_id: str, env: str, model_version_id: str,
                    artifact_id: str, training_run_id: str, eval_suite: Any,
                    benchmarks: Iterable[Any],
                    required_benchmarks: Iterable[str] | None = None
                    ) -> ModelArtifactAdmissionReceipt:
        tenant_id = _identity(tenant_id)
        if env not in {"sim", "prod"}:
            raise ModelAdmissionError("artifact scope is invalid")
        model_version_id = _identity(model_version_id)
        artifact_id = _identity(artifact_id)
        training_run_id = _identity(training_run_id)
        admission, normalized_suite, normalized_benchmarks, normalized_required = _canonical_admission(
            eval_suite, benchmarks, required_benchmarks)
        # The session boundary owns commit/rollback.  Callers must not smuggle
        # unrelated pending writes into a guarded admission transaction.
        if self._session.in_transaction():
            raise ModelAdmissionError("artifact admission transaction is active")
        async with self._session.begin():
            version, artifact = await self._load(
                tenant_id=tenant_id, env=env, model_version_id=model_version_id,
                artifact_id=artifact_id)
            declaration = self._declaration(version, artifact, training_run_id)
            await self._guard_training_run(
                tenant_id=tenant_id, env=env, model_version_id=model_version_id,
                training_run_id=training_run_id)
            stored = self._stored_envelope(
                version=version, artifact=artifact, declaration=declaration,
                training_run_id=training_run_id, admission=admission)
            if stored is not None:
                # Exact durable replay: do not re-read bytes and, in
                # particular, never overwrite the first verified_at receipt.
                return ModelArtifactAdmissionReceipt(
                    tenant_id=tenant_id, env=env, model_version_id=version.id,
                    artifact_id=artifact.id, training_run_id=training_run_id,
                    status=version.status, is_routable=version.is_routable,
                    artifact_status=artifact.status,
                    verification_reason="artifact_object_store_verified")
            try:
                report = await self._artifact_verifier.verify(declaration)
            except Exception:
                # An authority that violates its own API is unavailable, not a
                # caller-controlled verification receipt.
                raise ModelAdmissionError("artifact_verification_authority_unavailable") from None
            if type(report) is not ArtifactVerificationReport:
                raise ModelAdmissionError("artifact_verification_receipt_invalid")
            if report.verified is not True or report.object_store_verified is not True:
                reason = (report.reason if report.reason in _VERIFICATION_FAILURES
                          else "artifact_verification_receipt_invalid")
                raise ModelAdmissionError(reason)
            receipt = report.receipt
            if receipt is None or (receipt.tenant_id, receipt.env,
                                    receipt.model_version_id, receipt.training_run_id,
                                    receipt.artifact_uri, receipt.sha256) != (
                    declaration.tenant_id, declaration.env, declaration.model_version_id,
                    declaration.training_run_id, declaration.artifact_uri,
                    declaration.sha256):
                raise ModelAdmissionError("artifact_verification_receipt_invalid")
            if (receipt.authority, receipt.authority_version) != (
                    self._authority, self._authority_version):
                raise ModelAdmissionError("artifact_verification_receipt_invalid")

            # The established admission service still owns benchmark semantics
            # and the only ModelVersion draft/evaluated mutation.
            ModelAdmissionService().admit(
                version, eval_suite=normalized_suite, benchmarks=normalized_benchmarks,
                required_benchmarks=normalized_required)
            artifact.status = "verified"
            lineage = dict(version.lineage or {})
            lineage["artifact_checksum"] = {
                "artifact_id": artifact.id, "training_run_id": training_run_id,
                "artifact_uri": declaration.artifact_uri, "sha256": declaration.sha256,
                "authority": receipt.authority,
                "authority_version": receipt.authority_version,
                "verified_at": receipt.verified_at,
                "admission": admission,
                "admission_sha256": _admission_digest(admission),
            }
            version.lineage = lineage
            return ModelArtifactAdmissionReceipt(
                tenant_id=tenant_id, env=env, model_version_id=version.id,
                artifact_id=artifact.id, training_run_id=training_run_id,
                status=version.status, is_routable=version.is_routable,
                artifact_status=artifact.status,
                verification_reason=report.reason)


__all__ = ["ModelArtifactAdmissionReceipt", "ModelRegistryArtifactAdmissionService"]
