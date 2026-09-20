"""三期批次 3A6-2：PG 明细表清理（retention.py）+ 租户删除级联（deletion.py）
（ADR-21）。三期 3A 收尾清单第⑤项起新增 Lake 层真实执行的覆盖。

覆盖清单（任务书 §5）：PG 清理的窗口与批量语义、红线表被拒绝纳管、dry-run
计划正确、审计留痕、flag 关不跑；``@pytest.mark.integration`` 覆盖活 Doris
的 ``SHOW CREATE TABLE`` 断言（分层保留数字 + storage_policy 挂载结果）以及
真实 MinIO 上的跨租户 Lake 删除（本文件"最关键的一条"：删 A 不影响 B）。
"""
from __future__ import annotations

import json
import logging
import os
import urllib.request
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import MemoryItem, Message, RunEvent, uid
from thor.intelligence.governance import deletion as del_mod
from thor.intelligence.governance import retention as ret_mod

# 真机验证用 MinIO——与 test_lake.py 同一份判断依据：默认指向 docker-compose
# 的 minio 服务宿主映射端口（``map-minio-1``，持久卷 map_miniodata），不是
# 上一轮遗留的一次性验证容器（19000，数据落在容器可写层，随时可能被清掉）。
# 这里独立复制一份常量/reachability 判断而不是跨测试文件 import——本任务
# 文件边界不包含 conftest.py，两个测试文件各自独立也更符合"测试文件不应该
# 互相耦合"的原则。
MINIO_TEST_ENDPOINT = os.environ.get("LAKE_TEST_S3_ENDPOINT",
                                     "http://127.0.0.1:29000")
MINIO_TEST_ACCESS_KEY = os.environ.get("LAKE_TEST_S3_ACCESS_KEY", "minioadmin")
MINIO_TEST_SECRET_KEY = os.environ.get("LAKE_TEST_S3_SECRET_KEY", "minioadmin")


def _minio_reachable() -> bool:
    try:
        urllib.request.urlopen(f"{MINIO_TEST_ENDPOINT}/minio/health/live",
                               timeout=2)
        return True
    except Exception:
        return False


requires_minio = pytest.mark.skipif(
    not _minio_reachable(),
    reason=f"MinIO not reachable at {MINIO_TEST_ENDPOINT} — 本地未起验证容器，"
          f"integration 测试组按约定跳过")


@pytest.fixture
def minio_endpoint(monkeypatch):
    from thor_platform.config import settings
    monkeypatch.setattr(settings, "S3_ENDPOINT", MINIO_TEST_ENDPOINT)
    monkeypatch.setattr(settings, "S3_ACCESS_KEY", MINIO_TEST_ACCESS_KEY)
    monkeypatch.setattr(settings, "S3_SECRET_KEY", MINIO_TEST_SECRET_KEY)
    return MINIO_TEST_ENDPOINT

# conftest.py 的 asyncio_mode=auto 让 async def test_* 自动识别为异步用例。


# ---------------------------------------------------------------- fixtures

@pytest.fixture
async def db(db_engine, monkeypatch):
    """把 db_mod.SessionLocal 指到测试引擎——session_for(PLATFORM) 在测试
    环境下回落到这个 sqlite 引擎（与 test_lineage_edges.py 同款套路，见
    app.infra.db.session_maker：PLATFORM 的 url 恒等于 settings.DATABASE_URL
    时直接返回 SessionLocal 本尊）。"""
    from thor_platform import db as db_mod
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    return factory


@pytest.fixture
async def session(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as s:
        yield s


async def _mk_run_event(session, *, tenant_id="t1", created_at) -> RunEvent:
    # run_id/seq 唯一约束（ix_run_events_run_seq）：每条测试事件各用一个新
    # run_id，避免测试之间/同一测试内多条事件互相撞唯一键。
    ev = RunEvent(tenant_id=tenant_id, run_id=uid(), seq=1, type="test.event",
                 payload={}, created_at=created_at)
    session.add(ev)
    await session.commit()
    return ev


# =========================================================== retention.py ==

# --------------------------------------------------------------- 红线拒绝 --

class TestRetentionDenylist:

    def test_red_line_table_name_rejected_at_construction(self):
        with pytest.raises(ret_mod.RetentionDenylistViolation):
            ret_mod.RetentionRule(
                table_name="orders", model=RunEvent,
                timestamp_column="created_at", retention_days=90,
                db_binding="platform", description="should never register")

    @pytest.mark.parametrize("bad_name", [
        "payment_channels", "seller_ledger_entries", "erp_audit_events",
        "refund_requests", "customer_store_credits", "tax_rules",
        "decision_outcomes", "seller_payouts",
    ])
    def test_various_transaction_finance_audit_names_rejected(self, bad_name):
        with pytest.raises(ret_mod.RetentionDenylistViolation):
            ret_mod.RetentionRule(
                table_name=bad_name, model=RunEvent,
                timestamp_column="created_at", retention_days=90,
                db_binding="platform", description="x")

    def test_non_positive_retention_days_rejected(self):
        with pytest.raises(ValueError):
            ret_mod.RetentionRule(
                table_name="some_safe_table", model=RunEvent,
                timestamp_column="created_at", retention_days=0,
                db_binding="platform", description="x")

    def test_registry_only_contains_run_events_so_far(self):
        """首批窄启动——任何人往 RETENTION_TABLES 加表都应该是一次显式、
        经过讨论的改动，这条断言防止"顺手加了一张表"悄悄溜过 review。"""
        assert [r.table_name for r in ret_mod.RETENTION_TABLES] == ["run_events"]


# --------------------------------------------------------------- 窗口/批量 --

class TestSweepWindowAndBatching:

    async def test_only_rows_older_than_retention_window_are_deleted(self, session):
        now = datetime(2026, 8, 17, 12, 0, 0)
        old = await _mk_run_event(session, created_at=now - timedelta(days=91))
        boundary = await _mk_run_event(
            session, created_at=now - timedelta(days=90, seconds=1))
        recent = await _mk_run_event(session, created_at=now - timedelta(days=1))

        rule = ret_mod.RETENTION_TABLES[0]
        result = await ret_mod.sweep_table(rule, now=now, session=session)

        assert result.deleted == 2  # old + boundary，都早于 cutoff
        assert result.table_name == "run_events"
        assert result.retention_days == 90

        remaining_ids = set((await session.scalars(select(RunEvent.id))).all())
        assert remaining_ids == {recent.id}
        assert old.id not in remaining_ids
        assert boundary.id not in remaining_ids

    async def test_rows_exactly_at_cutoff_are_kept_not_deleted(self, session):
        """``ts < cutoff`` 是严格小于——恰好等于窗口边界的行不该被误删
        （retention_days 是一个"活满这么久"的保证，不是"不多不少"）。"""
        now = datetime(2026, 8, 17, 12, 0, 0)
        cutoff = now - timedelta(days=90)
        kept = await _mk_run_event(session, created_at=cutoff)

        rule = ret_mod.RETENTION_TABLES[0]
        result = await ret_mod.sweep_table(rule, now=now, session=session)

        assert result.deleted == 0
        remaining = (await session.scalars(select(RunEvent.id))).all()
        assert list(remaining) == [kept.id]

    async def test_batching_respects_batch_size_and_max_batches(self, session):
        """7 条过期行、batch_size=3 → 应该跑 3 批（3+3+1），总共删 7 条。"""
        now = datetime(2026, 8, 17, 12, 0, 0)
        old = now - timedelta(days=200)
        for _ in range(7):
            await _mk_run_event(session, created_at=old)

        rule = ret_mod.RETENTION_TABLES[0]
        result = await ret_mod.sweep_table(
            rule, now=now, batch_size=3, max_batches=20, session=session)

        assert result.deleted == 7
        assert result.batches == 3
        remaining = (await session.scalars(select(RunEvent.id))).all()
        assert remaining == []

    async def test_max_batches_per_tick_caps_a_single_tick(self, session):
        """10 条过期行、batch_size=2、max_batches=3 → 单轮最多删 6 条，
        剩下 4 条留给下一轮 tick（"别把一轮吃满"纪律）。"""
        now = datetime(2026, 8, 17, 12, 0, 0)
        old = now - timedelta(days=200)
        for _ in range(10):
            await _mk_run_event(session, created_at=old)

        rule = ret_mod.RETENTION_TABLES[0]
        result = await ret_mod.sweep_table(
            rule, now=now, batch_size=2, max_batches=3, session=session)

        assert result.deleted == 6
        assert result.batches == 3
        remaining = (await session.scalars(select(RunEvent.id))).all()
        assert len(remaining) == 4


# --------------------------------------------------------------- flag 关闭 --

class TestSweeperFlagGating:

    async def test_flag_disabled_skips_entirely_and_touches_nothing(
            self, db, monkeypatch):
        from thor_platform.config import settings
        monkeypatch.setattr(settings, "RETENTION_SWEEPER_ENABLED", False)

        async with db() as s:
            await _mk_run_event(
                s, created_at=datetime.utcnow() - timedelta(days=365))

        results = await ret_mod.run_retention_sweep()
        assert results == []

        async with db() as s:
            remaining = (await s.scalars(select(RunEvent.id))).all()
        assert len(remaining) == 1  # 没被碰过

    async def test_flag_enabled_sweeps_via_run_retention_sweep(
            self, db, monkeypatch):
        from thor_platform.config import settings
        monkeypatch.setattr(settings, "RETENTION_SWEEPER_ENABLED", True)

        async with db() as s:
            await _mk_run_event(
                s, created_at=datetime.utcnow() - timedelta(days=365))
            await _mk_run_event(
                s, created_at=datetime.utcnow() - timedelta(days=1))

        results = await ret_mod.run_retention_sweep()
        assert len(results) == 1
        assert results[0].table_name == "run_events"
        assert results[0].deleted == 1

        async with db() as s:
            remaining = (await s.scalars(select(RunEvent.id))).all()
        assert len(remaining) == 1


# --------------------------------------------------------------- 审计留痕 --

class TestRetentionAudit:

    async def test_sweep_emits_structured_audit_log(self, session, caplog):
        now = datetime(2026, 8, 17, 12, 0, 0)
        await _mk_run_event(session, created_at=now - timedelta(days=200))

        rule = ret_mod.RETENTION_TABLES[0]
        with caplog.at_level(logging.INFO, logger="governance.retention"):
            result = await ret_mod.sweep_table(rule, now=now, session=session)

        assert result.deleted == 1
        messages = [r.message for r in caplog.records
                   if r.name == "governance.retention"]
        assert any("governance.retention.sweep" in m for m in messages)
        assert any("table=run_events" in m and "deleted=1" in m
                  for m in messages)


# ============================================================ deletion.py ==

class TestDeletionScopeAndValidation:

    async def test_empty_tenant_id_rejected(self, session):
        with pytest.raises(ValueError):
            await del_mod.request_tenant_deletion("", session=session)

    async def test_unsupported_scope_raises_not_implemented(self, session):
        with pytest.raises(NotImplementedError):
            await del_mod.request_tenant_deletion(
                "t1", scope="partial", session=session)  # type: ignore[arg-type]


class TestDeletionRedLine:

    def test_excluded_target_cannot_be_marked_executable(self):
        with pytest.raises(AssertionError):
            del_mod.PgTarget(
                table_name="orders", model=None, tenant_column="tenant_id",
                db_binding="order", status=del_mod.TargetStatus.EXECUTABLE,
                note="should never be allowed")

    def test_pg_targets_partition_matches_expectation(self):
        names_by_status = {
            t.table_name: t.status for t in del_mod.PG_TARGETS}
        assert names_by_status["run_events"] == del_mod.TargetStatus.EXECUTABLE
        assert names_by_status["messages"] == del_mod.TargetStatus.EXECUTABLE
        assert names_by_status["memory_items"] == del_mod.TargetStatus.EXECUTABLE
        assert (names_by_status["decision_outcomes"]
               == del_mod.TargetStatus.EXCLUDED_RED_LINE)
        assert (names_by_status["usage_records"]
               == del_mod.TargetStatus.EXCLUDED_RED_LINE)

    def test_doris_dwd_derived_table_included_alongside_source_ods_tables(self):
        """协调者实证：dwd_* 派生表若不与源 ODS 表同批处理会留孤儿——
        断言两者确实在同一份删除目标清单里。"""
        assert "dwd_order_item_detail" in del_mod.DORIS_TENANT_SCOPED_TABLES
        assert "ods_order_items" in del_mod.DORIS_TENANT_SCOPED_TABLES
        assert "ods_orders" in del_mod.DORIS_TENANT_SCOPED_TABLES


class TestDeletionPlan:

    async def test_plan_reports_estimated_counts_for_executable_pg_targets(
            self, session):
        tid = "tenant-plan-1"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())
        session.add(Message(tenant_id=tid, session_id="s1", role="user",
                            content={"text": "hi"}))
        await session.commit()

        plan = await del_mod.request_tenant_deletion(tid, session=session)

        pg_items = {i.name: i for i in plan.items if i.layer == del_mod.Layer.PG}
        assert pg_items["run_events"].estimated_count == 2
        assert pg_items["messages"].estimated_count == 1
        assert pg_items["memory_items"].estimated_count == 0
        assert pg_items["run_events"].status == del_mod.TargetStatus.EXECUTABLE

        # 红线表：出现在计划里（可见），但不给出预估行数（未评估/不执行）
        assert pg_items["decision_outcomes"].status == (
            del_mod.TargetStatus.EXCLUDED_RED_LINE)
        assert pg_items["decision_outcomes"].estimated_count is None

    async def test_plan_includes_doris_as_interface_only(self, session):
        plan = await del_mod.request_tenant_deletion("tenant-x", session=session)

        doris_items = [i for i in plan.items if i.layer == del_mod.Layer.DORIS]
        assert len(doris_items) == len(del_mod.DORIS_TENANT_SCOPED_TABLES)
        assert all(i.status == del_mod.TargetStatus.INTERFACE_ONLY
                  for i in doris_items)

    def test_lake_events_and_trajectories_prefixes_are_executable(self):
        """ADR-21 §6.6 已解决：event_archive_key 新增 tenant_id 路径段后，
        events/ 前缀不再混装多租户，与 trajectories/ 一样可安全前缀删除、
        标记为 EXECUTABLE——不再是修复前的 EXCLUDED_RED_LINE。"""
        by_prefix = {lt.prefix_template: lt.status
                    for lt in del_mod.LAKE_TARGETS}
        assert by_prefix["events/{env}/{tenant_id}/"] == (
            del_mod.TargetStatus.EXECUTABLE)
        assert by_prefix["trajectories/{env}/{tenant_id}/"] == (
            del_mod.TargetStatus.EXECUTABLE)
        # map-datasets/map-models 两个 3E 占位桶尚未有真实写入方，维持
        # INTERFACE_ONLY——这不是本次任务范围内要解决的缺口。
        assert by_prefix["{tenant_id}/"] == del_mod.TargetStatus.INTERFACE_ONLY

    async def test_plan_lake_items_reflect_executable_status(self, session):
        plan = await del_mod.request_tenant_deletion("tenant-lake-plan",
                                                      session=session)
        lake_items = [i for i in plan.items if i.layer == del_mod.Layer.LAKE]
        assert len(lake_items) == len(del_mod.LAKE_TARGETS)
        events_item = next(i for i in lake_items if "events/" in i.name)
        trajectories_item = next(i for i in lake_items
                                 if "trajectories/" in i.name)
        assert events_item.status == del_mod.TargetStatus.EXECUTABLE
        assert trajectories_item.status == del_mod.TargetStatus.EXECUTABLE

    async def test_plan_is_marked_known_incomplete(self, session):
        plan = await del_mod.request_tenant_deletion("tenant-y", session=session)
        assert plan.known_incomplete is True

    async def test_plan_does_not_delete_anything(self, session):
        """纯只读——request_tenant_deletion 只产出计划,不该改任何行。"""
        tid = "tenant-readonly"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())
        await del_mod.request_tenant_deletion(tid, session=session)

        remaining = (await session.scalars(
            select(RunEvent.id).where(RunEvent.tenant_id == tid))).all()
        assert len(remaining) == 1


async def _fake_lake_layer(tenant_id: str, *, dry_run: bool) -> dict:
    """单元测试桩：这些用例要验的是 PG 层行为，不该因为 Lake 层需要真实
    S3 连接而依赖本地 MinIO 是否在跑——真实 Lake 执行的覆盖在下面
    ``TestDeletionLakeIntegration``（``@pytest.mark.integration``，探测不到
    MinIO 就跳过,不是假装测过）。"""
    return {"fake-bucket/fake-prefix/": 0}


class TestDeletionExecution:

    async def test_dry_run_does_not_delete_rows(self, session, monkeypatch):
        monkeypatch.setattr(del_mod, "_execute_lake_layer", _fake_lake_layer)
        tid = "tenant-dryrun"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())
        session.add(MemoryItem(tenant_id=tid, workspace_id=None, session_id=None,
                               run_id=None, user_id=None, scope="workspace",
                               kind="note", title="", content="x",
                               source_type="system", source_id="",
                               confidence=0.6, pinned=False))
        await session.commit()

        plan = await del_mod.request_tenant_deletion(tid, session=session)
        result = await del_mod.execute_tenant_deletion(
            plan, dry_run=True, session=session)

        assert result.dry_run is True
        assert result.pg_deleted["run_events"] == 1
        assert result.pg_deleted["memory_items"] == 1
        assert result.skipped_layers == ("doris",)
        assert result.lake_deleted == {"fake-bucket/fake-prefix/": 0}

        remaining = (await session.scalars(
            select(RunEvent.id).where(RunEvent.tenant_id == tid))).all()
        assert len(remaining) == 1  # dry-run 没删任何行

    async def test_real_execution_deletes_only_executable_pg_targets(
            self, session, monkeypatch):
        monkeypatch.setattr(del_mod, "_execute_lake_layer", _fake_lake_layer)
        tid = "tenant-real-delete"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())
        other_tenant_event = await _mk_run_event(
            session, tenant_id="tenant-other", created_at=datetime.utcnow())

        plan = await del_mod.request_tenant_deletion(tid, session=session)
        result = await del_mod.execute_tenant_deletion(
            plan, dry_run=False, session=session)

        assert result.dry_run is False
        assert result.pg_deleted["run_events"] == 2
        assert result.skipped_layers == ("doris",)

        remaining_ids = set((await session.scalars(select(RunEvent.id))).all())
        assert remaining_ids == {other_tenant_event.id}  # 别的租户不受影响

    async def test_execution_never_touches_red_line_tables(
            self, session, monkeypatch):
        """即使真删（dry_run=False），红线表也绝不出现在 pg_deleted 里——
        执行器只处理 PG_TARGETS 里 status==EXECUTABLE 的目标。"""
        monkeypatch.setattr(del_mod, "_execute_lake_layer", _fake_lake_layer)
        tid = "tenant-redline-check"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())

        plan = await del_mod.request_tenant_deletion(tid, session=session)
        result = await del_mod.execute_tenant_deletion(
            plan, dry_run=False, session=session)

        assert "decision_outcomes" not in result.pg_deleted
        assert "usage_records" not in result.pg_deleted
        assert set(result.pg_deleted.keys()) == {
            "run_events", "messages", "memory_items"}

    async def test_execute_lake_layer_enumerates_env_values_for_executable_targets(
            self, monkeypatch):
        """不连真实 MinIO，只验证 ``_execute_lake_layer`` 拼出来的前缀集合
        是否正确——按 ENV_VALUES 展开、只覆盖 EXECUTABLE 目标、dry_run 走
        list_prefix、真删走 delete_prefix。"""
        calls: list[tuple[str, str, str]] = []

        async def fake_list_prefix(bucket, prefix):
            calls.append(("list", bucket, prefix))
            return ["x"] * 2

        async def fake_delete_prefix(bucket, prefix):
            calls.append(("delete", bucket, prefix))
            return 2

        from thor.data import lake as lake_mod
        monkeypatch.setattr(lake_mod, "list_prefix", fake_list_prefix)
        monkeypatch.setattr(lake_mod, "delete_prefix", fake_delete_prefix)

        result = await del_mod._execute_lake_layer("tenant-z", dry_run=True)
        kinds = {c[0] for c in calls}
        assert kinds == {"list"}, "dry_run=True 只应该调用 list_prefix"
        prefixes = {c[2] for c in calls}
        # 只有 EXECUTABLE 的两个前缀模板（trajectories/、events/）×两个
        # ENV_VALUES，恰好 4 个——INTERFACE_ONLY 的 map-datasets/map-models
        # （"{tenant_id}/" 模板）不该出现在这里面。
        assert prefixes == {
            "trajectories/prod/tenant-z/", "trajectories/sim/tenant-z/",
            "events/prod/tenant-z/", "events/sim/tenant-z/",
        }
        assert all(v == 2 for v in result.values())

        calls.clear()
        await del_mod._execute_lake_layer("tenant-z", dry_run=False)
        kinds = {c[0] for c in calls}
        assert kinds == {"delete"}, "dry_run=False 只应该调用 delete_prefix"


class TestDeletionAudit:

    async def test_plan_and_execution_emit_structured_audit_logs(
            self, session, caplog, monkeypatch):
        monkeypatch.setattr(del_mod, "_execute_lake_layer", _fake_lake_layer)
        tid = "tenant-audit"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())

        with caplog.at_level(logging.INFO, logger="governance.deletion"):
            plan = await del_mod.request_tenant_deletion(tid, session=session)
            result = await del_mod.execute_tenant_deletion(
                plan, dry_run=False, session=session)

        messages = [r.message for r in caplog.records
                   if r.name == "governance.deletion"]
        assert any("governance.deletion.plan_created" in m
                  and f"tenant_id={tid}" in m for m in messages)
        assert any("governance.deletion.executed" in m
                  and f"tenant_id={tid}" in m and "dry_run=False" in m
                  for m in messages)
        assert result.plan_id == plan.plan_id


# =========================================== Lake 层真实执行（集成测试）====

@requires_minio
@pytest.mark.integration
class TestDeletionLakeIntegration:
    """本文件"最关键的一条"：跨租户误删验证——删除租户 A 的 Lake 数据，
    租户 B 的对象必须一个都不少。真机对着 docker-compose 的 MinIO 实例跑
    （见文件顶部 MINIO_TEST_ENDPOINT 的说明），不可达时整类跳过。"""

    async def _seed_lake_events(self, minio_endpoint, tenant: str,
                                env: str = "prod") -> str:
        """直接用新布局的 event_archive_key 落一个对象，模拟"这个租户已经
        有归档事件"——不经过真实 Kafka，只测 Lake 层的对象存在性。"""
        from datetime import datetime as _dt

        from thor.data.eventbus.event_archiver import event_archive_key
        from thor.data import lake
        from thor_platform.object_storage import object_storage

        await lake.ensure_buckets((lake.RAW_BUCKET,))
        when = _dt(2026, 8, 17, 12)
        key = event_archive_key("run-events", env, tenant, when,
                                f"seed-{uuid.uuid4().hex[:8]}")
        await object_storage.put(
            key, json.dumps({"tenant_id": tenant, "event_id": "e-1"}).encode(),
            mime="application/x-ndjson", bucket=lake.RAW_BUCKET)
        return key

    async def _seed_lake_trajectory(self, minio_endpoint, tenant: str,
                                    env: str = "prod") -> str:
        from datetime import datetime as _dt

        from thor.data import lake
        from thor_platform.object_storage import object_storage
        from thor.intelligence.trajectory_archive import trajectory_key

        await lake.ensure_buckets((lake.RAW_BUCKET,))
        when = _dt(2026, 8, 17, 12)
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        key = trajectory_key(env, tenant, run_id, when)
        await object_storage.put(key, b'{"run_id":"x"}\n',
                                 mime="application/x-ndjson",
                                 bucket=lake.RAW_BUCKET)
        return key

    @pytest.mark.asyncio
    async def test_cross_tenant_deletion_removes_only_target_tenant(
            self, minio_endpoint, session):
        """造两个租户各自的 events + trajectories 对象 → 对租户 A 执行真删
        → 断言 A 的对象全部消失、B 的对象一个不少。这是本任务最关键的验收
        点，直接对着真实 MinIO 断言对象列举结果，不 mock 任何一层。"""
        from thor.data import lake

        tenant_a = f"t-cross-a-{uuid.uuid4().hex[:8]}"
        tenant_b = f"t-cross-b-{uuid.uuid4().hex[:8]}"

        a_event_key = await self._seed_lake_events(minio_endpoint, tenant_a)
        a_traj_key = await self._seed_lake_trajectory(minio_endpoint, tenant_a)
        b_event_key = await self._seed_lake_events(minio_endpoint, tenant_b)
        b_traj_key = await self._seed_lake_trajectory(minio_endpoint, tenant_b)

        # 迁移前置检查：两个租户各自的对象都真的写进去了
        assert await lake.list_prefix(lake.RAW_BUCKET, f"events/prod/{tenant_a}/")
        assert await lake.list_prefix(lake.RAW_BUCKET, f"events/prod/{tenant_b}/")

        plan = await del_mod.request_tenant_deletion(tenant_a, session=session)
        result = await del_mod.execute_tenant_deletion(
            plan, dry_run=False, session=session)

        assert result.dry_run is False
        assert sum(result.lake_deleted.values()) >= 2, (
            f"至少应该删掉 A 的 event+trajectory 两个对象，实际 "
            f"{result.lake_deleted}")

        # A 的对象必须全部消失
        a_events_remaining = await lake.list_prefix(
            lake.RAW_BUCKET, f"events/prod/{tenant_a}/")
        a_traj_remaining = await lake.list_prefix(
            lake.RAW_BUCKET, f"trajectories/prod/{tenant_a}/")
        assert a_events_remaining == [], (
            f"租户 A 的 events 对象应该全部被删除，实际残留 "
            f"{a_events_remaining}")
        assert a_traj_remaining == [], (
            f"租户 A 的 trajectories 对象应该全部被删除，实际残留 "
            f"{a_traj_remaining}")

        # B 的对象必须一个都不少（最关键的断言：删多了比删不掉更糟）
        b_events_remaining = await lake.list_prefix(
            lake.RAW_BUCKET, f"events/prod/{tenant_b}/")
        b_traj_remaining = await lake.list_prefix(
            lake.RAW_BUCKET, f"trajectories/prod/{tenant_b}/")
        assert b_events_remaining == [b_event_key], (
            f"租户 B 的 events 对象不该受影响，实际 {b_events_remaining}")
        assert b_traj_remaining == [b_traj_key], (
            f"租户 B 的 trajectories 对象不该受影响，实际 {b_traj_remaining}")

        # 收尾：清掉本用例给 B 留下的验证对象，不污染共享 MinIO 实例
        await lake.delete_prefix(lake.RAW_BUCKET, f"events/prod/{tenant_b}/")
        await lake.delete_prefix(lake.RAW_BUCKET, f"trajectories/prod/{tenant_b}/")

    @pytest.mark.asyncio
    async def test_dry_run_lists_but_does_not_delete(self, minio_endpoint,
                                                      session):
        from thor.data import lake

        tenant = f"t-dryrun-lake-{uuid.uuid4().hex[:8]}"
        await self._seed_lake_events(minio_endpoint, tenant)

        plan = await del_mod.request_tenant_deletion(tenant, session=session)
        result = await del_mod.execute_tenant_deletion(
            plan, dry_run=True, session=session)

        assert result.dry_run is True
        assert result.lake_deleted[f"map-raw/events/prod/{tenant}/"] == 1

        remaining = await lake.list_prefix(lake.RAW_BUCKET,
                                           f"events/prod/{tenant}/")
        assert len(remaining) == 1, "dry_run 不应该真的删除对象"

        await lake.delete_prefix(lake.RAW_BUCKET, f"events/prod/{tenant}/")


# =================================================== job registration ==

def test_retention_sweeper_registered_as_background_job():
    from thor.scheduling import job_modules  # noqa: F401 触发全部 job 注册
    from thor.scheduling import registry
    assert "retention_sweeper_timer" in registry.background_job_names()


# =================================================== Doris integration ==

pytestmark_integration = pytest.mark.integration


@pytest.mark.integration
class TestDorisRetentionLive:
    """需要真实 docker-compose Doris 栈（doris-fe:9030）在跑；探测不到就
    整类 skip，不是失败——同 test_doris_reconciliation.py 既有约定。"""

    @classmethod
    @pytest.fixture(scope="class", autouse=True)
    def _require_doris(cls):
        import sys
        from pathlib import Path
        backend_dir = Path(__file__).resolve().parent.parent
        if str(backend_dir) not in sys.path:
            sys.path.insert(0, str(backend_dir))
        from thor.analytics import doris_client
        if not doris_client.ping():
            pytest.skip("Doris 不可达——需要真实 docker-compose 栈在跑")

    def _show_create(self, table: str) -> str:
        from thor.analytics import doris_client
        conn = doris_client.connect()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SHOW CREATE TABLE {table}")
                return cur.fetchone()["Create Table"]
        finally:
            conn.close()

    @pytest.mark.parametrize("table", [
        "fact_agent_runs", "fact_trajectory_steps", "fact_model_calls",
        "fact_tool_calls", "fact_retrievals", "fact_handoffs", "fact_cost",
        "fact_failures", "fact_domain_events",
    ])
    def test_detail_fact_tables_have_90_day_daily_dynamic_partition(self, table):
        ddl = self._show_create(table)
        assert '"dynamic_partition.enable" = "true"' in ddl
        assert '"dynamic_partition.time_unit" = "DAY"' in ddl
        assert '"dynamic_partition.start" = "-90"' in ddl

    @pytest.mark.parametrize("table", [
        "fact_outcomes", "fact_evaluations", "fact_rewards", "fact_feedback",
        "fact_experiments", "fact_training_samples",
        "ods_orders", "ods_order_items", "ods_products", "ods_inventory",
        "ods_customers", "ods_shop_funnel_events", "dwd_order_item_detail",
    ])
    def test_aggregate_and_dimension_tables_have_24_month_dynamic_partition(
            self, table):
        ddl = self._show_create(table)
        assert '"dynamic_partition.enable" = "true"' in ddl
        assert '"dynamic_partition.time_unit" = "MONTH"' in ddl
        assert '"dynamic_partition.start" = "-24"' in ddl

    @pytest.mark.parametrize("table", [
        "fact_trajectory_steps", "fact_model_calls", "fact_tool_calls",
        "fact_retrievals", "fact_handoffs", "fact_failures", "fact_cost",
    ])
    def test_mow_compatible_detail_tables_have_cold_storage_policy_mounted(
            self, table):
        ddl = self._show_create(table)
        assert '"dynamic_partition.storage_policy" = "map_cold_90d"' in ddl

    def test_unique_key_mow_table_has_no_storage_policy_forced(self):
        """fact_agent_runs 是 Unique Key(MoW) 表——本任务刻意不给它挂
        storage_policy（Doris 拒绝在 MoW 表的分区上挂 storage_policy，见
        007_storage_policy_mount.sql 顶部注释）；这里断言它保持"未挂载"，
        不是遗漏。"""
        ddl = self._show_create("fact_agent_runs")
        assert '"dynamic_partition.storage_policy" = ""' in ddl

    def test_cold_storage_resource_and_policy_exist(self):
        from thor.analytics import doris_client
        conn = doris_client.connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW STORAGE POLICY")
                policies = {r["PolicyName"] for r in cur.fetchall()}
        finally:
            conn.close()
        assert "map_cold_90d" in policies
