"""3E3-3/3E3-4 model admission and deployment service contracts."""

from types import SimpleNamespace

import pytest

from agent.intelligence.model_registry.service import (
    BenchmarkEvidence,
    ModelAdmissionError,
    ModelAdmissionService,
    ModelDeploymentService,
    OpenAICompatibilityError,
)
from app.domain.model_registry_models import ModelDeployment, ModelVersion


def _version(**overrides):
    payload = dict(
        id="version-1", model_id="model-1", tenant_id="tenant-1", env="sim",
        version=1, model_ref="local-v1", status="draft", is_routable=False,
        lineage={"dataset_version_id": "dataset-v1"})
    payload.update(overrides)
    return ModelVersion(**payload)


def _suite(**overrides):
    payload = dict(id="eval-suite-1", gate_threshold=1.0)
    payload.update(overrides)
    return SimpleNamespace(**payload)


def _benchmark(**overrides):
    payload = dict(
        eval_suite_id="eval-suite-1", benchmark_name="held-out",
        metric_name="accuracy", passed=True, score=0.92, threshold=0.90,
        evidence={"run_id": "eval-run-1"}, required=True,
        tenant_id="tenant-1", env="sim")
    payload.update(overrides)
    return BenchmarkEvidence(**payload)


def _deployment(**overrides):
    payload = dict(
        id="deployment-1", model_version_id="version-1", tenant_id="tenant-1",
        env="sim", version=1, name="local-v1", status="registered",
        routing_weight=1.0, metadata_json={"provider_type": "external"})
    payload.update(overrides)
    return ModelDeployment(**payload)


def test_admission_requires_bound_eval_suite_and_all_required_benchmarks():
    version = _version()
    result = ModelAdmissionService().admit(
        version, eval_suite=_suite(), benchmarks=[_benchmark()])
    assert result.is_routable is True
    assert result.status == "evaluated"

    with pytest.raises(ModelAdmissionError, match="required benchmark"):
        ModelAdmissionService().admit(
            _version(id="version-2"), eval_suite=_suite(),
            benchmarks=[_benchmark(required=False)])


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"passed": False}, "failed"),
        ({"score": 0.89}, "threshold"),
        ({"evidence": {}}, "evidence"),
        ({"eval_suite_id": "other-suite"}, "suite"),
    ],
)
def test_failed_or_unbound_benchmark_never_enters_routing(changes, message):
    version = _version()
    with pytest.raises(ModelAdmissionError, match=message):
        ModelAdmissionService().admit(
            version, eval_suite=_suite(), benchmarks=[_benchmark(**changes)])
    assert version.is_routable is False
    assert version.status == "draft"


def test_deployment_service_requires_routable_version_before_serving():
    version = _version()
    deployment = _deployment()
    service = ModelDeploymentService(deployment, version)

    service.advance("evaluated")
    service.advance("shadow")
    with pytest.raises(ModelAdmissionError, match="routable"):
        service.advance("serving")
    assert deployment.status == "shadow"


def test_serving_deployment_requires_positive_runtime_weight():
    version = ModelAdmissionService().admit(
        _version(), eval_suite=_suite(), benchmarks=[_benchmark()])
    deployment = _deployment(routing_weight=0)
    service = ModelDeploymentService(deployment, version)
    service.advance("evaluated")
    service.advance("shadow")
    with pytest.raises(ModelAdmissionError, match="routing_weight"):
        service.advance("serving")


def test_external_and_self_hosted_deployments_share_state_machine_with_canary():
    version = ModelAdmissionService().admit(
        _version(), eval_suite=_suite(), benchmarks=[_benchmark()])
    deployment = _deployment(metadata_json={"provider_type": "self_hosted"})
    service = ModelDeploymentService(deployment, version)
    service.advance("evaluated")
    service.advance("shadow")
    service.advance(
        "canary", experiment_id="experiment-3d-1",
        endpoint_contract={
            "protocol": "openai_compatible", "base_url": "http://model:8000/v1",
            "operations": ["chat.completions", "embeddings"],
            "auth_ref": "secret://model-endpoint",
        })
    service.advance("serving")
    service.advance("retired")
    assert deployment.status == "retired"


def test_self_hosted_endpoint_must_be_openai_compatible_and_secret_safe():
    version = ModelAdmissionService().admit(
        _version(), eval_suite=_suite(), benchmarks=[_benchmark()])
    deployment = _deployment(metadata_json={"provider_type": "self_hosted"})
    service = ModelDeploymentService(deployment, version)
    service.advance("evaluated")
    service.advance("shadow")

    with pytest.raises(OpenAICompatibilityError, match="protocol"):
        service.advance("serving", endpoint_contract={
            "protocol": "custom", "base_url": "http://model:8000/v1",
            "operations": ["chat.completions"],
        })
    with pytest.raises(OpenAICompatibilityError, match="credential"):
        service.advance("serving", endpoint_contract={
            "protocol": "openai_compatible", "base_url": "http://user:pass@model:8000/v1",
            "operations": ["chat.completions"],
        })


def test_canary_requires_experiment_channel_and_illegal_skip_fails_loud():
    version = ModelAdmissionService().admit(
        _version(), eval_suite=_suite(), benchmarks=[_benchmark()])
    service = ModelDeploymentService(_deployment(), version)
    with pytest.raises(ValueError, match="illegal deployment transition"):
        service.advance("serving")
    service.advance("evaluated")
    service.advance("shadow")
    with pytest.raises(ValueError, match="experiment"):
        service.advance("canary")
