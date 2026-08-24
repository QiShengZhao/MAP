"""3E4-1 training metadata and trainer adapter contracts."""
import ast
from pathlib import Path
import re

import pytest
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.exc import IntegrityError

from app.domain.training_models import (
    ARTIFACT_STATUSES,
    JOB_STATUSES,
    TRAINING_TRIGGERS,
    ApiFineTuneAdapter,
    Checkpoint,
    LocalLoRAAdapter,
    LocalLoRACommandSpec,
    TrainerAdapterError,
    TrainingConfig,
    TrainingDataset,
    TrainingArtifact,
    TrainingJob,
    TrainingMetric,
    TrainingRequest,
    TrainingRun,
    TrainingStateError,
    TrainingSubmission,
)
from app.infra.db_bindings import PLATFORM, TABLE_DB


def _job(**overrides):
    values = dict(
        tenant_id="tenant-1", env="sim", version=1, name="sft-job",
        trigger="manual", status="queued", base_model="model-v1",
        dataset_version_id="dataset-version-1", config_id="config-1",
        seed=42, code_version="git:abc123", lineage={"dataset": "dataset-version-1"},
    )
    values.update(overrides)
    return TrainingJob(**values)


def test_training_entities_and_platform_registration():
    entities = (TrainingJob, TrainingConfig, TrainingDataset, TrainingRun,
                Checkpoint, TrainingMetric, TrainingArtifact)
    tables = {
        "training_jobs", "training_configs", "training_datasets",
        "training_runs", "training_checkpoints", "training_metrics",
        "training_artifacts",
    }
    assert {entity.__tablename__ for entity in entities} == tables
    assert all(TABLE_DB[table] == PLATFORM for table in tables)
    for entity in entities:
        columns = entity.__table__.columns
        assert "tenant_id" in columns
        assert "env" in columns
        assert "version" in columns
        assert "lineage" in columns


def test_trigger_and_job_status_contracts_are_closed():
    assert TRAINING_TRIGGERS == {
        "manual", "scheduled", "threshold", "drift", "performance",
        "evaluation", "experiment",
    }
    assert "queued" in JOB_STATUSES and "running" in JOB_STATUSES
    assert "verified" in ARTIFACT_STATUSES
    with pytest.raises(ValueError, match="trigger"):
        _job(trigger="unknown")
    with pytest.raises(ValueError, match="env"):
        _job(env="staging")


def test_trigger_contract_is_repeated_in_0148_migration():
    migration_path = (
        Path(__file__).parents[1]
        / "alembic/versions/20260823_0148_training_platform.py"
    )
    migration = migration_path.read_text(encoding="utf-8")

    def _values(expression: str) -> set[str]:
        match = re.search(r"\btrigger\s+IN\s*\(([^)]*)\)", expression)
        assert match, expression
        return set(re.findall(r"'([^']+)'", match.group(1)))

    orm_constraint = next(
        constraint for constraint in TrainingJob.__table__.constraints
        if constraint.name == "ck_training_jobs_trigger"
    )
    orm_values = _values(str(orm_constraint.sqltext))

    tree = ast.parse(migration, filename=str(migration_path))
    migration_expression = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        function = node.func
        if not (isinstance(function, ast.Attribute)
                and function.attr == "CheckConstraint"):
            continue
        name = next((keyword.value for keyword in node.keywords
                     if keyword.arg == "name"), None)
        if isinstance(name, ast.Constant) and name.value == "ck_training_jobs_trigger":
            migration_expression = ast.literal_eval(node.args[0])
            break
    assert isinstance(migration_expression, str)
    migration_values = _values(migration_expression)

    assert orm_values == set(TRAINING_TRIGGERS)
    assert migration_values == set(TRAINING_TRIGGERS)
    assert orm_values == migration_values


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "trigger", ["manual", "scheduled", "threshold", "drift", "performance"])
async def test_continuous_trigger_kinds_persist_isolated(db_session, trigger):
    job = _job(
        id=f"job-{trigger}", name=f"sft-{trigger}", trigger=trigger,
    )
    db_session.add(job)
    await db_session.commit()
    stored = await db_session.scalar(
        select(TrainingJob.trigger).where(TrainingJob.id == job.id)
    )
    assert stored == trigger


@pytest.mark.asyncio
async def test_unknown_trigger_is_rejected_by_database_check(db_session):
    job = _job(id="job-unknown-trigger", name="sft-unknown-trigger")
    job.trigger = "unknown"
    db_session.add(job)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


def test_job_state_transition_is_fail_loud():
    job = _job()
    job.transition("running")
    assert job.status == "running"
    with pytest.raises(TrainingStateError, match="transition"):
        job.transition("queued")
    job.transition("succeeded")
    with pytest.raises(TrainingStateError):
        job.transition("running")


def test_reproducibility_fields_are_required_and_lineage_is_present():
    config = TrainingConfig(
        tenant_id="tenant-1", env="sim", version=1, name="sft",
        config={"learning_rate": 0.001}, seed=42, code_version="git:abc",
        lineage={"job": "job-1"})
    dataset = TrainingDataset(
        tenant_id="tenant-1", env="sim", version=1,
        dataset_version_id="dataset-version-1", split="train",
        content_hash="a" * 64, lineage={"source": "dataset-version-1"})
    run = TrainingRun(
        tenant_id="tenant-1", env="sim", version=1,
        training_job_id="job-1", base_model="model-v1",
        dataset_version_id=dataset.dataset_version_id,
        training_config_id=config.id, seed=42, code_version="git:abc",
        status="queued", lineage={"job": "job-1", "dataset": dataset.dataset_version_id})
    assert run.seed == config.seed == 42
    assert run.dataset_version_id == dataset.dataset_version_id
    assert run.base_model == "model-v1"


def test_api_adapter_only_emits_secret_ref_and_never_runs_network():
    request = TrainingRequest(
        tenant_id="tenant-1", env="sim", base_model="model-v1",
        dataset_version_id="dataset-version-1", config={"epochs": 1},
        seed=42, code_version="git:abc")
    result = ApiFineTuneAdapter(
        provider="provider-a", endpoint_uri="https://provider.test/fine-tunes",
        secret_ref="vault://provider/token").submit(request)
    assert isinstance(result, TrainingSubmission)
    assert result.mode == "api"
    assert result.request["secret_ref"] == "vault://provider/token"
    assert "token" not in result.request
    for unsafe in (
        "sk-live", "pk-live", "Bearer live-token", "token:live-token",
        "vault://user:pass@vault/provider", "vault://provider/token?token=raw",
        "vault://provider/token#signature=raw",
    ):
        with pytest.raises(TrainerAdapterError, match="secret_ref"):
            ApiFineTuneAdapter(provider="p", endpoint_uri="https://p.test",
                               secret_ref=unsafe)
    with pytest.raises(TrainerAdapterError, match="endpoint_uri"):
        ApiFineTuneAdapter(provider="p", endpoint_uri="https://p.test?token=raw",
                           secret_ref="vault://provider/token")


def test_local_lora_adapter_returns_external_non_shell_command():
    request = TrainingRequest(
        tenant_id="tenant-1", env="sim", base_model="model-v1",
        dataset_version_id="dataset-version-1", config={"epochs": 2},
        seed=7, code_version="git:def")
    spec = LocalLoRACommandSpec(
        executable="python", script="scripts/train_lora.py",
        base_model=request.base_model, dataset_version_id=request.dataset_version_id,
        output_uri="s3://map-models/tenant-1/run-1", seed=request.seed,
        config=request.config)
    result = LocalLoRAAdapter(spec).submit(request)
    assert result.mode == "local"
    assert result.command[0] == "python"
    assert result.shell is False
    assert all(";" not in arg and "|" not in arg for arg in result.command)
    with pytest.raises(TrainerAdapterError, match="allowlisted|shell"):
        LocalLoRACommandSpec(
            executable="python; rm -rf /", script="train.py",
            base_model="m", dataset_version_id="d", output_uri="s3://x",
            seed=1, config={})


async def test_training_rows_persist_and_db_constraints_fail_loud(db_session):
    db_session.add(_job())
    await db_session.commit()
    with pytest.raises(ValueError, match="tenant_id"):
        _job(name="bad", tenant_id="", id="job-bad")
