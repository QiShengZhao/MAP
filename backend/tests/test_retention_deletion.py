"""三期批次 3A6-2：PG 明细表清理（retention.py）+ 租户删除级联（deletion.py）
（ADR-21）。

覆盖清单（任务书 §5）：PG 清理的窗口与批量语义、红线表被拒绝纳管、dry-run
计划正确、审计留痕、flag 关不跑；``@pytest.mark.integration`` 覆盖活 Doris
的 ``SHOW CREATE TABLE`` 断言（分层保留数字 + storage_policy 挂载结果）。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.models import MemoryItem, Message, RunEvent, uid
from app.intelligence.governance import deletion as del_mod
from app.intelligence.governance import retention as ret_mod

# conftest.py 的 asyncio_mode=auto 让 async def test_* 自动识别为异步用例。


# ---------------------------------------------------------------- fixtures

@pytest.fixture
async def db(db_engine, monkeypatch):
    """把 db_mod.SessionLocal 指到测试引擎——session_for(PLATFORM) 在测试
    环境下回落到这个 sqlite 引擎（与 test_lineage_edges.py 同款套路，见
    app.infra.db.session_maker：PLATFORM 的 url 恒等于 settings.DATABASE_URL
    时直接返回 SessionLocal 本尊）。"""
    from app.infra import db as db_mod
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
        from app.config import settings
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
        from app.config import settings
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

    async def test_plan_includes_doris_and_lake_layers_as_interface_only(
            self, session):
        plan = await del_mod.request_tenant_deletion("tenant-x", session=session)

        doris_items = [i for i in plan.items if i.layer == del_mod.Layer.DORIS]
        lake_items = [i for i in plan.items if i.layer == del_mod.Layer.LAKE]
        assert len(doris_items) == len(del_mod.DORIS_TENANT_SCOPED_TABLES)
        assert all(i.status == del_mod.TargetStatus.INTERFACE_ONLY
                  for i in doris_items)
        assert len(lake_items) == len(del_mod.LAKE_TARGETS)
        # 混装多租户事件对象前缀不该被标成可执行
        mixed_tenant_prefix = [i for i in lake_items if "events/" in i.name]
        assert mixed_tenant_prefix
        assert all(i.status == del_mod.TargetStatus.EXCLUDED_RED_LINE
                  for i in mixed_tenant_prefix)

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


class TestDeletionExecution:

    async def test_dry_run_does_not_delete_rows(self, session):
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
        assert result.skipped_layers == ("doris", "lake")

        remaining = (await session.scalars(
            select(RunEvent.id).where(RunEvent.tenant_id == tid))).all()
        assert len(remaining) == 1  # dry-run 没删任何行

    async def test_real_execution_deletes_only_executable_pg_targets(self, session):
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
        assert result.skipped_layers == ("doris", "lake")

        remaining_ids = set((await session.scalars(select(RunEvent.id))).all())
        assert remaining_ids == {other_tenant_event.id}  # 别的租户不受影响

    async def test_execution_never_touches_red_line_tables(self, session):
        """即使真删（dry_run=False），红线表也绝不出现在 pg_deleted 里——
        执行器只处理 PG_TARGETS 里 status==EXECUTABLE 的目标。"""
        tid = "tenant-redline-check"
        await _mk_run_event(session, tenant_id=tid, created_at=datetime.utcnow())

        plan = await del_mod.request_tenant_deletion(tid, session=session)
        result = await del_mod.execute_tenant_deletion(
            plan, dry_run=False, session=session)

        assert "decision_outcomes" not in result.pg_deleted
        assert "usage_records" not in result.pg_deleted
        assert set(result.pg_deleted.keys()) == {
            "run_events", "messages", "memory_items"}


class TestDeletionAudit:

    async def test_plan_and_execution_emit_structured_audit_logs(
            self, session, caplog):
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


# =================================================== job registration ==

def test_retention_sweeper_registered_as_background_job():
    from app.scheduling import job_modules  # noqa: F401 触发全部 job 注册
    from app.scheduling import registry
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
        from analytics import doris_client
        if not doris_client.ping():
            pytest.skip("Doris 不可达——需要真实 docker-compose 栈在跑")

    def _show_create(self, table: str) -> str:
        from analytics import doris_client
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
        from analytics import doris_client
        conn = doris_client.connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW STORAGE POLICY")
                policies = {r["PolicyName"] for r in cur.fetchall()}
        finally:
            conn.close()
        assert "map_cold_90d" in policies
