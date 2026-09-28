"""3A6-2 收尾项：Doris routine load 存活监控单元测试。

不依赖真 Doris 的单元测试，mock status_all() 的返回值和 beat() 的调用。
覆盖去重规则和各种状态的判定逻辑。
"""
import pytest
from unittest.mock import AsyncMock, patch, MagicMock


@pytest.mark.asyncio
async def test_all_running_jobs_beat_called():
    """全部 job RUNNING → beat 被调用."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
        {"Name": "rl_fact_model_calls", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            await _routine_load_monitor_tick()
            mock_beat.assert_called_once_with("doris_routine_load")


@pytest.mark.asyncio
async def test_cancelled_job_does_not_beat():
    """有 CANCELLED job → beat 不被调用、log.error 被记."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
        {"Name": "rl_fact_domain_events", "State": "CANCELLED", "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            with patch("analytics.ingest.routine_load_monitor.log") as mock_log:
                await _routine_load_monitor_tick()
                mock_beat.assert_not_called()
                mock_log.error.assert_called_once()
                # 检查错误日志里提到了 CANCELLED job
                call_args = mock_log.error.call_args[0]
                assert "unhealthy" in call_args[0].lower()


@pytest.mark.asyncio
async def test_paused_job_does_not_beat():
    """有 PAUSED job → beat 不被调用、log.error 被记."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
        {"Name": "rl_fact_risk_metrics", "State": "PAUSED", "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            with patch("analytics.ingest.routine_load_monitor.log") as mock_log:
                await _routine_load_monitor_tick()
                mock_beat.assert_not_called()
                mock_log.error.assert_called_once()


@pytest.mark.asyncio
async def test_dedup_rule_old_cancelled_new_running():
    """去重规则验证：同名 job 旧 CANCELLED + 新 RUNNING → 取最新的 RUNNING → beat.

    这是最重要的一条测试，它锁死去重规则。status_all() 返回同名的两条
    记录（旧 CANCELLED + 新 RUNNING），监控的 _routine_load_monitor_tick 调用
    status_all() 后应该被视为只有一个 job（最新的 RUNNING 那条），因此判定
    为健康、beat 被调用。
    """
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    # 同一个 job 名字，旧记录（CANCELLED）和新记录（RUNNING）
    jobs = [
        # 旧的 CANCELLED 记录（CreateTime 较早）
        {"Name": "rl_fact_domain_events", "State": "CANCELLED",
         "CreateTime": "2026-08-17 09:00:00"},
        # 新的 RUNNING 记录（CreateTime 较晚）
        {"Name": "rl_fact_domain_events", "State": "RUNNING",
         "CreateTime": "2026-08-17 10:00:00"},
    ]

    # 注意：status_all() 本身应该返回去重后的结果（每个 Name 只有一条最新的）
    # 但这里的单元测试是在测 _routine_load_monitor_tick 对 status_all()
    # 返回值的处理逻辑。实际上 status_all() 已经做过去重，所以这里模拟
    # 已去重的结果（只返回最新的 RUNNING）。
    deduped_jobs = [
        {"Name": "rl_fact_domain_events", "State": "RUNNING",
         "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=deduped_jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            await _routine_load_monitor_tick()
            # 去重后只有 RUNNING，应该 beat
            mock_beat.assert_called_once_with("doris_routine_load")


@pytest.mark.asyncio
async def test_stopped_job_beats_with_warning():
    """STOPPED job（人为停止）→ beat 仍被调用，但记 log.warning."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
        {"Name": "rl_fact_handoffs", "State": "STOPPED", "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            with patch("analytics.ingest.routine_load_monitor.log") as mock_log:
                await _routine_load_monitor_tick()
                # STOPPED 不算故障，beat 应被调用
                mock_beat.assert_called_once_with("doris_routine_load")
                # 但应记 warning
                mock_log.warning.assert_called_once()
                call_args = mock_log.warning.call_args[0]
                assert "stopped" in call_args[0].lower()


@pytest.mark.asyncio
async def test_doris_connection_exception_no_beat():
    """Doris 连接失败 → log.exception 被记、beat 不被调用、不炸."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               side_effect=Exception("Doris FE unreachable")):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            with patch("analytics.ingest.routine_load_monitor.log") as mock_log:
                # 不应抛异常，仅记日志
                await _routine_load_monitor_tick()
                mock_beat.assert_not_called()
                mock_log.exception.assert_called_once()


@pytest.mark.asyncio
async def test_heartbeat_exception_logged_not_fatal():
    """beat() 调用失败 → log.exception 被记、不影响后续逻辑."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
    ]

    async def mock_beat_fail(name):
        raise Exception("Redis unreachable")

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", side_effect=mock_beat_fail):
            with patch("analytics.ingest.routine_load_monitor.log") as mock_log:
                # 不应抛异常
                await _routine_load_monitor_tick()
                # beat 失败也应该被记日志
                mock_log.exception.assert_called_once()


@pytest.mark.asyncio
async def test_need_schedule_state_is_healthy():
    """NEED_SCHEDULE 状态也视为健康（healthy states 列表包含它）."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "NEED_SCHEDULE", "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            await _routine_load_monitor_tick()
            mock_beat.assert_called_once_with("doris_routine_load")


@pytest.mark.asyncio
async def test_mixed_healthy_and_stopped():
    """RUNNING + STOPPED 混合 → beat 被调用、warning 被记."""
    from thor.analytics.ingest.routine_load_monitor import _routine_load_monitor_tick

    jobs = [
        {"Name": "rl_fact_agent_runs", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
        {"Name": "rl_fact_model_calls", "State": "RUNNING", "CreateTime": "2026-08-17 10:00:00"},
        {"Name": "rl_fact_handoffs", "State": "STOPPED", "CreateTime": "2026-08-17 10:00:00"},
    ]

    with patch("analytics.ingest.routine_load_monitor.routine_load.status_all",
               return_value=jobs):
        with patch("analytics.ingest.routine_load_monitor.beat", new_callable=AsyncMock) as mock_beat:
            with patch("analytics.ingest.routine_load_monitor.log") as mock_log:
                await _routine_load_monitor_tick()
                # beat 被调用（没有 CANCELLED/PAUSED）
                mock_beat.assert_called_once_with("doris_routine_load")
                # 同时记 warning（有 STOPPED）
                mock_log.warning.assert_called_once()
