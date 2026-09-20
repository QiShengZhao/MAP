"""3A6-3：pg_sync.run_all() 失败可见性回归测试。

真机验证（本机 Doris 4.0.8 + PG）过程记在
``backend/analytics/ddl/003_ods_tables.sql`` 顶部「3A6-3」一节；这里是
不依赖真实 Doris/PG 的纯单元回归，钉住两条行为：

1. ``run_all()`` 的 -1 哨兵语义保留不动（单 job 失败不拖垮其余 job），
   但末尾会汇总一条 ``log.error``，不再只有逐 job 埋没在日志里的
   ``log.exception``。
2. ``_pg_sync_tick()``（``pg_sync_loop()`` 每轮跑的东西）只在整轮全部 job
   成功时才 ``beat("analytics_pg_sync")``；一旦有 job 失败就跳过心跳，让
   失败经 ``app.platform_services.pipeline_health`` 的 ``PIPELINE_TTLS``
   在面板上冒成 stale，而不是像原来那样连调用方都读不到失败信号。
"""
from __future__ import annotations

import logging

import pytest

from thor.analytics.ingest import pg_sync


class _FakeConn:
    """站桩：run_all() 需要能 .close()，实际不发真实 SQL。"""

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _isolate_job_lists(monkeypatch):
    """run_all() 读的是模块级 ``ALL_PG_JOBS``/``DORIS_INTERNAL_JOBS`` 常量；
    测试内替换成受控的假 job，跑完自动还原（monkeypatch 的既有职责），不
    触碰 ``_ODS_JOBS`` 等生产列表本身。"""
    monkeypatch.setattr(pg_sync, "pg_connect", lambda: _FakeConn())
    monkeypatch.setattr(pg_sync.doris_client, "connect", lambda: _FakeConn())
    monkeypatch.setattr(pg_sync, "DORIS_INTERNAL_JOBS", {})


def test_run_all_keeps_negative_one_sentinel_but_logs_summary(
        monkeypatch, caplog):
    """单 job 失败：-1 哨兵保留、其余 job 不受影响、末尾有一条汇总 ERROR。"""
    jobs = (
        pg_sync.SyncJob(name="ok_job", pg_sql="", doris_table="t1",
                        columns=()),
        pg_sync.SyncJob(name="bad_job", pg_sql="", doris_table="t2",
                        columns=()),
    )
    monkeypatch.setattr(pg_sync, "ALL_PG_JOBS", jobs)

    def _fake_run_pg_job(pg_conn, doris_conn, job):
        if job.name == "bad_job":
            raise RuntimeError("no partition for this tuple (simulated)")
        return 3

    monkeypatch.setattr(pg_sync, "run_pg_job", _fake_run_pg_job)

    with caplog.at_level(logging.ERROR, logger="analytics.pg_sync"):
        results = pg_sync.run_all(verbose=False)

    # -1 哨兵设计保留：ok_job 不受 bad_job 拖累。
    assert results == {"ok_job": 3, "bad_job": -1}

    summary = [r for r in caplog.records
              if "job(s) failed this round" in r.message]
    assert len(summary) == 1, (
        "run_all() 末尾应该有且只有一条汇总 ERROR 日志")
    assert "bad_job" in summary[0].getMessage()
    assert "1/2" in summary[0].getMessage()


def test_run_all_all_success_logs_no_failure_summary(monkeypatch, caplog):
    jobs = (
        pg_sync.SyncJob(name="ok_job", pg_sql="", doris_table="t1",
                        columns=()),
    )
    monkeypatch.setattr(pg_sync, "ALL_PG_JOBS", jobs)
    monkeypatch.setattr(pg_sync, "run_pg_job",
                        lambda pg_conn, doris_conn, job: 1)

    with caplog.at_level(logging.ERROR, logger="analytics.pg_sync"):
        results = pg_sync.run_all(verbose=False)

    assert results == {"ok_job": 1}
    assert not [r for r in caplog.records
               if "job(s) failed this round" in r.message]


@pytest.mark.asyncio
async def test_pg_sync_tick_withholds_heartbeat_on_partial_failure(
        monkeypatch):
    """3A6-3 核心断言：整轮有 job 失败 -> 不 beat，交给 pipeline_health 的
    TTL 机制去把它显示成 stale（不新造一套失败通道）。"""
    beat_calls = []

    async def _fake_beat(name, redis=None):
        beat_calls.append(name)

    monkeypatch.setattr(
        "thor.platform_services.pipeline_health.beat", _fake_beat)
    monkeypatch.setattr(
        pg_sync, "run_all", lambda **kw: {"ok_job": 3, "bad_job": -1})

    await pg_sync._pg_sync_tick()

    assert beat_calls == [], (
        "有 job 失败的一轮不应该心跳——否则 pipeline_health 会误报健康")


@pytest.mark.asyncio
async def test_pg_sync_tick_beats_on_full_success(monkeypatch):
    beat_calls = []

    async def _fake_beat(name, redis=None):
        beat_calls.append(name)

    monkeypatch.setattr(
        "thor.platform_services.pipeline_health.beat", _fake_beat)
    monkeypatch.setattr(
        pg_sync, "run_all", lambda **kw: {"ok_job": 3, "other_job": 5})

    await pg_sync._pg_sync_tick()

    assert beat_calls == ["analytics_pg_sync"]


@pytest.mark.asyncio
async def test_pg_sync_tick_heartbeat_failure_does_not_raise(monkeypatch):
    """心跳本身失败（redis 抖动）不该向上抛，同
    outcome_settler.run_outcome_settler_tick 的写法。"""
    async def _boom_beat(name, redis=None):
        raise ConnectionError("redis unreachable (simulated)")

    monkeypatch.setattr(
        "thor.platform_services.pipeline_health.beat", _boom_beat)
    monkeypatch.setattr(
        pg_sync, "run_all", lambda **kw: {"ok_job": 1})

    await pg_sync._pg_sync_tick()  # 不应该抛异常
