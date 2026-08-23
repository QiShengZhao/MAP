"""3E2-1 synthetic generators and simulator contracts."""
from datetime import datetime

import pytest

from agent.intelligence.dataset.factory import RawSample
from agent.intelligence.dataset.synthetic import (
    AdversarialGenerator,
    EnvironmentSimulator,
    FailureGenerator,
    ScenarioGenerator,
    SimulatorContractError,
    SyntheticTrainingError,
    TaskGenerator,
    UnknownSyntheticType,
    UserSimulator,
    generate_synthetic,
    get_generator,
)


@pytest.mark.parametrize("generator", [
    ScenarioGenerator(), TaskGenerator(), AdversarialGenerator(), FailureGenerator(),
])
def test_all_generators_return_governed_raw_sample(generator):
    sample = generator.generate("tenant-a", "sim", {"task": "refund order"}, seed=7)
    assert isinstance(sample, RawSample)
    assert sample.source == "synthetic"
    assert sample.tenant_id == "tenant-a"
    assert sample.env == "sim"
    assert sample.payload["generator_model"] == "synthetic-generator"
    assert sample.payload["generator_version"] == "1.0.0"
    assert sample.payload["generation_prompt"]
    assert isinstance(sample.payload["generation_time"], datetime)
    assert sample.payload["quality_score"] == sample.quality_score


def test_generation_is_deterministic_and_tenant_env_scoped():
    generator = TaskGenerator(generator_model="m", generator_version="v2")
    first = generator.generate("tenant-a", "sim", "refund", seed=19)
    second = generator.generate("tenant-a", "sim", "refund", seed=19)
    assert first == second
    assert first.sample_id != generator.generate("tenant-b", "sim", "refund", seed=19).sample_id
    assert first.sample_id != generator.generate("tenant-a", "prod", "refund", seed=19).sample_id


def test_training_is_explicitly_rejected():
    generator = ScenarioGenerator()
    with pytest.raises(SyntheticTrainingError):
        generator.generate("tenant-a", "sim", "task", for_training=True)
    with pytest.raises(SyntheticTrainingError):
        generator.generate("tenant-a", "sim", "task", purpose="tenant_training")


def test_unknown_generator_fails_loud():
    with pytest.raises(UnknownSyntheticType, match="unknown"):
        get_generator("unknown")
    with pytest.raises(UnknownSyntheticType):
        generate_synthetic("unknown", "tenant-a", "sim")


def test_simulators_preserve_scope_and_are_deterministic():
    user = UserSimulator().simulate(
        tenant_id="tenant-a", env="sim", seed=3, context={"request": "hello"})
    assert user.simulator == "user"
    assert user.tenant_id == "tenant-a"
    assert user.output == UserSimulator().simulate(
        tenant_id="tenant-a", env="sim", seed=3, context={"request": "hello"}).output
    environment = EnvironmentSimulator().simulate(
        tenant_id="tenant-a", env="sim", seed=3, context={"event": "timeout"})
    assert environment.simulator == "environment"
    assert environment.env == "sim"


def test_simulator_adapter_contract_rejects_non_mapping():
    class Broken:
        def simulate(self, **_kwargs):
            return "not an object"

    with pytest.raises(SimulatorContractError):
        UserSimulator(Broken()).simulate(
            tenant_id="tenant-a", env="sim", seed=1, context={})


def test_scope_and_quality_validation_fail_loud():
    with pytest.raises(ValueError, match="tenant_id"):
        TaskGenerator().generate("", "sim", "task")
    with pytest.raises(ValueError, match="env"):
        TaskGenerator().generate("tenant-a", "staging", "task")
    with pytest.raises(ValueError, match="quality_score"):
        TaskGenerator().generate("tenant-a", "sim", "task", quality_score=2)
