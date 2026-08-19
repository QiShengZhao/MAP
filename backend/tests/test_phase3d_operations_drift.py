"""3D3/3D4 unit coverage for the storage-neutral control-plane contracts."""

import pytest

from agent.intelligence.drift import (DRIFT_KINDS, DriftService,
                                    kolmogorov_smirnov_statistic)
from agent.intelligence.operations import (InMemoryVersionStore,
                                         OperationError, OperationsService)

async def test_promotion_and_six_operations_are_env_and_tenant_isolated():
    store = InMemoryVersionStore()
    service = OperationsService(store)
    candidate = {"candidate_id": "candidate-1", "version": "v1",
                 "params": {"temperature": 0.2}, "rsi_level": "L-A",
                 "experiment_id": "exp-1"}
    promoted = await service.promote(
        tenant_id="tenant-a", env="prod", target="agent-a",
        candidate=candidate, experiment_passed=True)
    assert promoted.operation == "promotion"
    assert store.active(tenant_id="tenant-a", env="prod",
                        target="agent-a").version == "v1"

    await service.pin(tenant_id="tenant-a", env="prod", target="agent-a",
                      version="v1")
    await service.freeze(tenant_id="tenant-a", env="prod", target="agent-a",
                         version="v1")
    await service.replay(tenant_id="tenant-a", env="prod", target="agent-a",
                         version="v1")
    clone, _ = await service.reproduce(
        tenant_id="tenant-a", env="prod", target="agent-a", version="v1")
    assert clone.config == {"temperature": 0.2}
    await service.disable(tenant_id="tenant-a", env="prod", target="agent-a",
                          version="v1")
    assert store.active(tenant_id="tenant-a", env="prod",
                        target="agent-a") is None

    # A sim version and a second tenant cannot affect prod's state.
    candidate["version"] = "v2"
    candidate["experiment_id"] = "exp-2"
    await service.promote(tenant_id="tenant-a", env="sim", target="agent-a",
                          candidate=candidate, experiment_passed=True)
    assert store.active(tenant_id="tenant-a", env="prod",
                        target="agent-a") is None
    assert store.active(tenant_id="tenant-b", env="prod",
                        target="agent-a") is None


async def test_promotion_rejects_failed_experiment_and_missing_human_review():
    service = OperationsService()
    candidate = {"candidate_id": "c", "version": "v1", "params": {},
                 "rsi_level": "L-C", "experiment_id": "e"}
    with pytest.raises(OperationError):
        await service.promote(tenant_id="t", env="prod", target="a",
                              candidate=candidate, experiment_passed=False)
    with pytest.raises(OperationError, match="human approval"):
        await service.promote(tenant_id="t", env="prod", target="a",
                              candidate=candidate, experiment_passed=True)


async def test_all_nine_drift_detectors_and_response_chain():
    assert set(DRIFT_KINDS) == {"input", "task", "outcome", "reward", "model",
                                "tool", "retrieval", "cost", "latency"}
    service = DriftService()
    callbacks = []

    async def run_eval(**kwargs):
        callbacks.append("eval")
        return {"run_id": "eval-1", "passed": False}

    async def make_candidate(**kwargs):
        callbacks.append("candidate")
        return {"candidate_id": "candidate-2"}

    async def retrain(**kwargs):
        callbacks.append("retrain")
        return {"job_id": "job-1"}

    response = await service.detect_and_respond(
        "input", list(range(20)), list(range(100, 120)), tenant_id="t",
        suite_key="smoke", eval_runner=run_eval,
        candidate_builder=make_candidate, retrain_trigger=retrain)
    assert response.result.drifted is True
    assert callbacks == ["eval", "candidate", "retrain"]
    assert [e["event_type"] for e in service.events] == [
        "drift.detected", "drift.alert", "drift.eval_requested",
        "drift.candidate_requested", "drift.retrain_requested"]
    assert isinstance(service.events[0]["payload"], str)


def test_ks_is_zero_for_equal_windows_and_positive_for_shift():
    assert kolmogorov_smirnov_statistic([1, 2, 3], [1, 2, 3]) == 0
    assert kolmogorov_smirnov_statistic([1, 2, 3], [10, 11, 12]) > 0
