"""Model Registry admission and deployment gates.

This module is intentionally independent of the ORM and ``model_router``.  It
accepts registry objects (or small test doubles) and mutates only the supplied
ModelVersion/ModelDeployment state.  Persistence remains the caller's job;
the gates therefore apply equally to an API service, a worker, or a replay.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

from agent.domain.model_registry_models import DEPLOYMENT_TRANSITIONS


class ModelAdmissionError(ValueError):
    """ModelVersion cannot enter the routing whitelist."""


class OpenAICompatibilityError(ModelAdmissionError):
    """Self-hosted endpoint does not satisfy the OpenAI-compatible contract."""


@dataclass(frozen=True)
class BenchmarkEvidence:
    """One benchmark result bound to one immutable EvalSuite identity."""

    eval_suite_id: str
    benchmark_name: str
    metric_name: str
    passed: bool
    score: float
    threshold: float | None
    evidence: Mapping[str, Any]
    required: bool = True
    tenant_id: str | None = None
    env: str | None = None


def _coerce_benchmark(value: Any) -> BenchmarkEvidence:
    if isinstance(value, BenchmarkEvidence):
        return value
    status = getattr(value, "status", "")
    passed = bool(getattr(value, "passed", False)) or status == "passed"
    return BenchmarkEvidence(
        eval_suite_id=str(getattr(value, "eval_suite_id", "")),
        benchmark_name=str(getattr(value, "benchmark_name", "")),
        metric_name=str(getattr(value, "metric_name", "")),
        passed=passed,
        score=float(getattr(value, "score", 0.0)),
        threshold=getattr(value, "threshold", None),
        evidence=getattr(value, "evidence", None) or {},
        required=bool(getattr(value, "required", True)),
        tenant_id=getattr(value, "tenant_id", None),
        env=getattr(value, "env", None),
    )


class ModelAdmissionService:
    """Apply the EvalSuite benchmark gate before setting ``is_routable``."""

    def admit(
        self,
        version: Any,
        *,
        eval_suite: Any,
        benchmarks: Iterable[Any],
        required_benchmarks: Iterable[str] | None = None,
    ) -> Any:
        # Fail closed on every attempted admission.  A stale/previously admitted
        # row must not remain routable when a fresh EvalSuite gate fails.
        version.is_routable = False
        suite_id = str(getattr(eval_suite, "id", "")).strip()
        if not suite_id:
            raise ModelAdmissionError("EvalSuite id is required")
        if getattr(version, "status", "") == "retired":
            raise ModelAdmissionError("retired ModelVersion cannot be admitted")

        results = tuple(_coerce_benchmark(item) for item in benchmarks)
        if not results:
            raise ModelAdmissionError("required benchmark results are missing")
        expected_tenant = getattr(version, "tenant_id", None)
        expected_env = getattr(version, "env", None)
        for result in results:
            if result.eval_suite_id != suite_id:
                raise ModelAdmissionError(
                    f"benchmark {result.benchmark_name!r} is bound to another eval suite "
                    "(EvalSuite identity mismatch)")
            if result.tenant_id not in (None, expected_tenant):
                raise ModelAdmissionError("benchmark tenant does not match ModelVersion")
            if result.env not in (None, expected_env):
                raise ModelAdmissionError("benchmark env does not match ModelVersion")

        declared = getattr(eval_suite, "required_benchmarks", None)
        required = tuple(str(name) for name in (
            required_benchmarks if required_benchmarks is not None
            else declared if declared is not None
            else (item.benchmark_name for item in results if item.required)))
        if not required:
            raise ModelAdmissionError("EvalSuite has no required benchmark contract")

        by_name: dict[str, list[BenchmarkEvidence]] = {}
        by_key: set[tuple[str, str]] = set()
        for result in results:
            key = (result.benchmark_name, result.metric_name)
            if key in by_key:
                raise ModelAdmissionError(
                    f"duplicate benchmark result: {result.benchmark_name!r}/"
                    f"{result.metric_name!r}")
            by_key.add(key)
            by_name.setdefault(result.benchmark_name, []).append(result)
        missing = [name for name in required if name not in by_name]
        if missing:
            raise ModelAdmissionError(
                f"required benchmark result missing: {', '.join(missing)}")

        for name in required:
            for result in by_name[name]:
                if not result.passed:
                    raise ModelAdmissionError(f"required benchmark {name!r} failed")
                if result.threshold is None:
                    raise ModelAdmissionError(
                        f"required benchmark {name!r} has no threshold")
                if result.score < float(result.threshold):
                    raise ModelAdmissionError(
                        f"required benchmark {name!r} is below threshold")
                if not isinstance(result.evidence, Mapping) or not result.evidence:
                    raise ModelAdmissionError(
                        f"required benchmark {name!r} has no evidence")

        lineage = dict(getattr(version, "lineage", None) or {})
        lineage["eval_suite_id"] = suite_id
        lineage["required_benchmarks"] = list(required)
        lineage["benchmark_evidence"] = {
            name: (
                dict(by_name[name][0].evidence)
                if len(by_name[name]) == 1
                else [dict(result.evidence) for result in by_name[name]])
            for name in required}
        version.lineage = lineage
        version.status = "evaluated"
        version.is_routable = True
        return version


_INLINE_CREDENTIAL_PARTS = (
    "token", "password", "secret", "credential", "api_key", "access_key")


def _reject_inline_credentials(value: Any, *, field: str = "endpoint") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if (normalized.endswith("_ref") or normalized == "secret_ref"):
                continue
            if any(part in normalized for part in _INLINE_CREDENTIAL_PARTS):
                if nested not in (None, "", {}, []):
                    raise OpenAICompatibilityError(
                        f"inline credential field {field}.{key} is forbidden")
            _reject_inline_credentials(nested, field=f"{field}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            _reject_inline_credentials(nested, field=f"{field}[{index}]")


def validate_openai_compatible_endpoint(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the portable contract used by self-hosted deployments."""
    if not isinstance(contract, Mapping):
        raise OpenAICompatibilityError("OpenAI-compatible endpoint contract is required")
    _reject_inline_credentials(contract)
    if contract.get("protocol") != "openai_compatible":
        raise OpenAICompatibilityError("endpoint protocol must be openai_compatible")
    base_url = str(contract.get("base_url", "")).strip()
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise OpenAICompatibilityError("endpoint base_url must be an http(s) URL")
    if parsed.username or parsed.password:
        raise OpenAICompatibilityError("endpoint URL userinfo/credential is forbidden")
    path = parsed.path.rstrip("/")
    if path != "/v1" and not path.startswith("/v1/"):
        raise OpenAICompatibilityError("endpoint base_url must expose an /v1 path")
    operations = contract.get("operations", ())
    if isinstance(operations, str):
        operations = (operations,)
    operations = tuple(str(item) for item in operations)
    supported = {"chat.completions", "chat/completions", "completions", "embeddings", "rerank"}
    if not any(operation in supported for operation in operations):
        raise OpenAICompatibilityError(
            "endpoint must declare at least one OpenAI operation")
    return {
        "protocol": "openai_compatible",
        "base_url": base_url,
        "operations": operations,
        "auth_ref": contract.get("auth_ref") or contract.get("secret_ref", ""),
    }


class ModelDeploymentService:
    """Coordinate deployment state transitions around admission evidence."""

    def __init__(self, deployment: Any, version: Any, *, provider_type: str | None = None):
        if getattr(deployment, "model_version_id", None) != getattr(version, "id", None):
            raise ModelAdmissionError("deployment and ModelVersion identity mismatch")
        for field in ("tenant_id", "env"):
            if getattr(deployment, field, None) != getattr(version, field, None):
                raise ModelAdmissionError(
                    f"deployment and ModelVersion {field} mismatch")
        self.deployment = deployment
        self.version = version
        metadata = getattr(deployment, "metadata_json", None) or {}
        self.provider_type = provider_type or metadata.get("provider_type", "external")

    def advance(
        self,
        target: str,
        *,
        experiment_id: str | None = None,
        endpoint_contract: Mapping[str, Any] | None = None,
    ) -> Any:
        current = str(getattr(self.deployment, "status", ""))
        allowed = DEPLOYMENT_TRANSITIONS.get(current, frozenset())
        if target not in allowed:
            raise ValueError(f"illegal deployment transition: {current} -> {target}")
        if target == "canary" and not str(experiment_id or "").strip():
            raise ValueError("canary deployment requires an experiment channel")
        if target == "serving" and not bool(getattr(self.version, "is_routable", False)):
            raise ModelAdmissionError(
                "ModelVersion must pass EvalSuite benchmarks and be routable before serving")
        if target == "serving":
            routing_weight = float(
                getattr(self.deployment, "routing_weight", 0) or 0)
            if not math.isfinite(routing_weight) or routing_weight <= 0:
                raise ModelAdmissionError(
                    "serving deployment requires a positive finite routing_weight")
        if (self.provider_type in {"self_hosted", "self-hosted", "local"}
                and target in {"canary", "serving"}):
            if endpoint_contract is None:
                endpoint_contract = (
                    (getattr(self.deployment, "metadata_json", None) or {})
                    .get("endpoint_contract"))
            if endpoint_contract is None:
                raise OpenAICompatibilityError(
                    "self-hosted deployment requires an OpenAI-compatible endpoint")
            normalized_endpoint = validate_openai_compatible_endpoint(endpoint_contract)
            metadata = dict(getattr(self.deployment, "metadata_json", None) or {})
            metadata["endpoint_contract"] = normalized_endpoint
            self.deployment.metadata_json = metadata
        if experiment_id:
            lineage = dict(getattr(self.deployment, "lineage", None) or {})
            lineage["experiment_id"] = experiment_id
            self.deployment.lineage = lineage
        self.deployment.transition_to(target)
        return self.deployment


# Explicit aliases keep the control-plane vocabulary readable at call sites
# while retaining the concrete service names used by the package exports.
ModelRegistryService = ModelAdmissionService
DeploymentService = ModelDeploymentService


def admit_model_version(
    version: Any,
    *,
    eval_suite: Any,
    benchmarks: Iterable[Any],
    required_benchmarks: Iterable[str] | None = None,
) -> Any:
    """Functional entry point for workers that do not need a service object."""
    return ModelAdmissionService().admit(
        version, eval_suite=eval_suite, benchmarks=benchmarks,
        required_benchmarks=required_benchmarks)
