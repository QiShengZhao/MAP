"""3E1-3 Doris projection and Dataset→Trajectory lineage evidence."""
from sqlalchemy import select

from thor.analytics.ingest.pg_sync import ALL_PG_JOBS
from thor.domain.lineage_models import EdgeType, LineageEdge
from thor.intelligence.dataset.factory import RawSample
from thor.intelligence.dataset.lineage import record_dataset_trajectory_lineage


def test_fact_training_samples_pg_projection_is_enabled():
    jobs = {job.name: job for job in ALL_PG_JOBS}
    job = jobs["fact_training_samples"]
    assert job.doris_table == "fact_training_samples"
    assert "FROM dataset_samples" in job.pg_sql
    assert job.columns == (
        "sample_id", "tenant_id", "dt", "env", "source_kind",
        "label_source", "event_ts", "synced_at")


async def test_dataset_version_records_unique_trajectory_lineage(db_session):
    samples = [
        RawSample(sample_id="s1", tenant_id="t1", env="sim",
                  source="trajectory", consent_scope="shared_models",
                  payload={"x": 1}, trajectory_id="tr-1"),
        RawSample(sample_id="s2", tenant_id="t1", env="sim",
                  source="trajectory", consent_scope="shared_models",
                  payload={"x": 2}, trajectory_id="tr-1"),
        RawSample(sample_id="s3", tenant_id="t1", env="sim",
                  source="synthetic", consent_scope="shared_models",
                  payload={"x": 3}, trajectory_id=""),
    ]
    rows = await record_dataset_trajectory_lineage(
        db_session, tenant_id="t1", dataset_version_id="dv-1", samples=samples)
    assert len(rows) == 1
    await db_session.commit()
    row = await db_session.scalar(select(LineageEdge).where(
        LineageEdge.edge_type == EdgeType.DATASET_TO_TRAJECTORY))
    assert row.src_type == "dataset_version" and row.src_id == "dv-1"
    assert row.dst_type == "trajectory" and row.dst_id == "tr-1"


async def test_dataset_lineage_rejects_cross_tenant_sample(db_session):
    sample = RawSample(sample_id="s1", tenant_id="other", env="sim",
                       source="trajectory", consent_scope="shared_models",
                       payload={}, trajectory_id="tr-1")
    try:
        await record_dataset_trajectory_lineage(
            db_session, tenant_id="t1", dataset_version_id="dv-1",
            samples=[sample])
    except ValueError as exc:
        assert "another tenant" in str(exc)
    else:
        raise AssertionError("cross-tenant lineage must fail")
