"""二期批次 A · N4：轨迹归档与训练样本重建。

出口验收 #6（docs/phase2/batch0-plan.md §11）：「N4 轨迹可重建训练样本 ——
重建脚本跑通」。所以这里的核心不是「有没有写文件」，而是**从归档能不能真的
反向拼出 (context, action, outcome)**——两年后要蒸馏时才发现格式不够用，
那批数据就白存了。
"""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import Run, RunEvent, RunStatus, Session, Tenant
from thor.domain.models import AgentDecision, AgentTrajectory, DecisionOutcome
from thor.intelligence.outcome import settler as settler_mod
from thor.intelligence.outcome.resolvers import ResolvedSignal
from thor.intelligence.outcome.settler import OutcomeSettler
from thor.intelligence.trajectory_archive import (archive_finished_runs,
                                                      archive_run, build_steps,
                                                      trajectory_key)

# 注册 ERP 表到 Base.metadata（结算器写 decision.settled 事件要落
# erp_outbox_events；不 import 这个模块，db_engine fixture 的 create_all
# 建不出这张表——与 test_outcome_settler.py 同一注释）。
from MAPstore.backend.domain import erp_models  # noqa: F401
# guard_models 定义 exogenous_shocks 表：settler.py 现在无条件 import 它
# （3A0-8b，用于持久化外生冲击查询）。它虽然会被 settler_mod 的顶层 import
# 间接带进 Base.metadata，这里仍显式 import 一次——同 erp_models 的理由：
# 让"这个测试文件依赖哪些表"在文件顶部一眼可查，不依赖别的模块的导入顺序
# 这种隐性耦合（模块级 import 的时机必须早于任何 db_engine fixture 跑
# create_all，放进函数体内局部 import 就晚了，这正是本文件最初踩过的坑）。
from thor.domain import guard_models  # noqa: F401

# 重建脚本不是包的一部分（scripts/ 无 __init__），按路径加载——验收要求的是
# 「脚本跑通」，测的就得是那个脚本本身，而不是另抄一份逻辑。
_SPEC = importlib.util.spec_from_file_location(
    "rebuild_trajectory_samples",
    Path(__file__).resolve().parent.parent / "scripts"
    / "rebuild_trajectory_samples.py")
rebuild = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rebuild)


async def _noop():
    return None


async def _seed_run(db, *, tenant="t-traj", run_id="run-traj-1",
                    status=RunStatus.completed) -> Run:
    db.add(Tenant(id=tenant, name="traj", slug=f"traj-{run_id}"))
    db.add(Session(id=f"sess-{run_id}", tenant_id=tenant,
                   workspace_id=f"ws-{run_id}", user_id="u-1"))
    run = Run(id=run_id, tenant_id=tenant, session_id=f"sess-{run_id}",
              user_id="u-1", status=status,
              agent_config={"name": "pricing-agent"},
              usage={"prompt_tokens": 1200, "completion_tokens": 180},
              finished_at=datetime(2026, 8, 12, 2, 0, 0))
    db.add(run)
    for seq, (etype, payload) in enumerate([
        ("run.started", {"run_id": run_id}),
        ("model.provider", {"provider": "deepseek", "model": "deepseek-chat"}),
        ("tool.call", {"id": "c1", "name": "commerce.pricing.set",
                       "args": {"sku": "SKU-1", "price_cents": 1899}}),
        ("tool.result", {"id": "c1", "name": "commerce.pricing.set",
                         "output": "ok"}),
        ("run.completed", {"content": "已调价", "usage": {}}),
    ], start=1):
        db.add(RunEvent(tenant_id=tenant, run_id=run_id, seq=seq,
                        type=etype, payload=payload,
                        created_at=datetime(2026, 8, 12, 2, 0, seq)))
    await db.commit()
    return run


def test_trajectory_key_puts_env_first():
    """env 在最前：sim 与 prod 要能整段隔离取用/删除。"""
    k = trajectory_key("sim", "t-1", "r-9", datetime(2026, 8, 12))
    assert k == "trajectories/sim/t-1/2026/08/12/r-9.jsonl"


@pytest.mark.asyncio
async def test_build_steps_keeps_the_three_mandated_fields(db_session):
    run = await _seed_run(db_session)
    events = list((await db_session.scalars(
        select(RunEvent).where(RunEvent.run_id == run.id)
        .order_by(RunEvent.seq))).all())
    steps = build_steps(run, events)

    call_steps = [s for s in steps if s["tool_call"]]
    assert call_steps, "工具调用没有进轨迹，样本无从谈起"
    s = call_steps[0]
    # ① outcome_verdict 先留空，结算后回填
    assert s["outcome_verdict"] is None
    # ② context_digest 存 ID 不存全文
    assert set(s["context_digest"]) == {"signals", "memory_ids", "objective_id"}
    # ③ tool_call.version 必须存
    assert s["tool_call"]["version"] == 1
    assert s["tool_call"]["name"] == "commerce.pricing.set"
    assert s["tool_result"]["output"] == "ok"
    assert s["model"] == "deepseek-chat"
    assert s["prompt_tokens"] == 1200


@pytest.mark.asyncio
async def test_archive_writes_jsonl_and_row(db_session, monkeypatch):
    captured = {}

    async def fake_put(key, data, mime="application/octet-stream", bucket=None):
        captured["key"], captured["data"], captured["mime"] = key, data, mime

    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", fake_put)

    run = await _seed_run(db_session)
    assert await archive_run(db_session, run) is True
    await db_session.commit()

    assert captured["key"] == (
        f"trajectories/prod/t-traj/2026/08/12/{run.id}.jsonl")
    assert captured["mime"] == "application/x-ndjson"
    lines = captured["data"].decode("utf-8").splitlines()
    assert all(json.loads(ln)["run_id"] == run.id for ln in lines)

    row = await db_session.scalar(select(AgentTrajectory).where(
        AgentTrajectory.run_id == run.id))
    assert row is not None and row.env == "prod"
    assert row.agent_type == "pricing-agent"
    assert row.outcome_verdict == "", "verdict 应留空待结算回填"


@pytest.mark.asyncio
async def test_archive_is_idempotent(db_session, monkeypatch):
    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put",
                        lambda *a, **kw: _noop())

    run = await _seed_run(db_session)
    assert await archive_run(db_session, run) is True
    await db_session.commit()
    assert await archive_run(db_session, run) is False, "重复归档会产生重复样本"


@pytest.mark.asyncio
async def test_s3_failure_still_persists_trajectory(db_session, monkeypatch):
    """S3 挂了也要落库——两者都丢才是真的丢数据，而这批数据回不去。"""
    async def boom(*a, **kw):
        raise RuntimeError("s3 down")

    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", boom)

    run = await _seed_run(db_session)
    assert await archive_run(db_session, run) is True
    await db_session.commit()
    row = await db_session.scalar(select(AgentTrajectory).where(
        AgentTrajectory.run_id == run.id))
    assert row is not None and row.turns, "S3 失败不应连轨迹一起丢"


@pytest.mark.asyncio
async def test_unfinished_runs_are_not_archived(db_session, monkeypatch):
    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", lambda *a, **kw: _noop())

    await _seed_run(db_session, run_id="run-running-1",
                    status=RunStatus.running)
    assert await archive_finished_runs(db_session) == 0


@pytest.mark.asyncio
async def test_rebuild_script_produces_training_samples(db_session,
                                                        monkeypatch):
    """出口验收 #6：从归档重建出 (context, action, outcome) 三元组。"""
    blob = {}

    async def fake_put(key, data, mime="application/octet-stream", bucket=None):
        blob["data"] = data

    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", fake_put)

    run = await _seed_run(db_session)
    await archive_run(db_session, run)
    await db_session.commit()

    # 完全按归档产物走一遍重建，不借助任何 DB 状态
    steps = [json.loads(ln)
             for ln in blob["data"].decode("utf-8").splitlines() if ln]
    samples = rebuild.samples_from_steps(steps)

    assert len(samples) == 1, "一次工具调用应重建出恰好一条样本"
    s = samples[0]
    assert set(s) >= {"context", "action", "outcome"}
    assert s["action"]["name"] == "commerce.pricing.set"
    assert s["action"]["version"] == 1, "版本必须随样本走"
    assert s["action"]["args"]["price_cents"] == 1899
    assert s["outcome"]["output"] == "ok"
    assert s["outcome"]["verdict"] is None, "未结算样本要如实标 None"
    assert s["context"]["model"] == "deepseek-chat"


def test_rebuild_skips_steps_without_action():
    """没有动作的终局 step 不能成样本——拿它训练等于教模型不做动作。"""
    steps = [
        {"run_id": "r", "step": 1, "tool_call": None, "role": "final",
         "messages": [{"role": "assistant", "content": "done"}]},
    ]
    assert rebuild.samples_from_steps(steps) == []


# ================================================================
# 三期 3A0-6 · P2 context_digest 回填
# ================================================================

def _memory_search_events(run_id: str, *, call_id: str, seq_start: int,
                          hit_ids: list[str]) -> list[tuple[str, dict]]:
    """一次 memory_search 工具调用 + 结果的事件对，output 按真实生产形状
    编码（``agent/runtime/tools.py::memory_search`` 返回的列表被
    ``ToolRegistry.execute()`` json.dumps 成字符串，见 trajectory_archive
    模块 docstring）。"""
    return [
        ("tool.call", {"id": call_id, "name": "memory_search",
                       "args": {"query": "pricing history"}}),
        ("tool.result", {"id": call_id, "name": "memory_search",
                         "output": json.dumps(
                             [{"id": mid, "scope": "workspace"}
                              for mid in hit_ids])}),
    ]


def test_build_steps_memory_ids_accumulate_after_retrieval():
    """memory_ids 按事件时间序累计：检索之前的 step 看不到，检索发生的那一
    步与之后的 step 都能看到（模块 docstring「memory_ids 条」）。"""
    run = Run(id="run-mem-1", tenant_id="t-mem", session_id="sess-mem",
              user_id="u-1", status=RunStatus.completed,
              agent_config={"name": "pricing-agent"}, usage={})
    events: list[RunEvent] = []
    seq = 1
    for etype, payload in [
        ("tool.call", {"id": "c1", "name": "commerce.pricing.set",
                       "args": {"sku": "SKU-1"}}),
        ("tool.result", {"id": "c1", "name": "commerce.pricing.set",
                         "output": "ok"}),
        *_memory_search_events(run.id, call_id="m1", seq_start=seq,
                               hit_ids=["mem-1", "mem-2"]),
        ("tool.call", {"id": "c2", "name": "commerce.pricing.set",
                       "args": {"sku": "SKU-2"}}),
        ("tool.result", {"id": "c2", "name": "commerce.pricing.set",
                         "output": "ok2"}),
    ]:
        events.append(RunEvent(tenant_id="t-mem", run_id=run.id, seq=seq,
                               type=etype, payload=payload,
                               created_at=datetime(2026, 8, 17, 0, 0, seq)))
        seq += 1

    steps = build_steps(run, events)
    by_call_id = [s for s in steps if s["tool_call"]]

    first_price_step = by_call_id[0]
    memory_step = by_call_id[1]
    second_price_step = by_call_id[2]

    assert first_price_step["context_digest"]["memory_ids"] == [], (
        "检索发生之前的 step 不该看到还没检索到的记忆")
    assert memory_step["context_digest"]["memory_ids"] == ["mem-1", "mem-2"]
    assert second_price_step["context_digest"]["memory_ids"] == \
        ["mem-1", "mem-2"], "检索之后的 step 应携带累计的记忆 id"


def test_build_steps_signals_passthrough_from_decision_snapshot():
    """``signals`` 由调用方（``archive_run``）查好传入；``build_steps``
    本身保持纯函数、不查库——这里直接验证透传，不依赖任何 DB 状态。"""
    run = Run(id="run-sig-1", tenant_id="t-sig", session_id="sess-sig",
              user_id="u-1", status=RunStatus.completed,
              agent_config={"name": "pricing-agent"}, usage={})
    events = [RunEvent(tenant_id="t-sig", run_id=run.id, seq=1,
                       type="tool.call",
                       payload={"id": "c1", "name": "commerce.pricing.set",
                               "args": {}},
                       created_at=datetime(2026, 8, 17))]

    steps = build_steps(run, events, signals={"margin_rate": 0.31})
    assert steps[0]["context_digest"]["signals"] == {"margin_rate": 0.31}
    # objective_id 未接通（见模块 docstring），必须如实留空，不能编一个值
    assert steps[0]["context_digest"]["objective_id"] == ""


@pytest.mark.asyncio
async def test_archive_run_wires_real_decision_signals_and_memory_ids(
        db_session, db_engine, monkeypatch):
    """端到端：真实 AgentDecision.snapshot_json.signals + 真实
    memory_search tool.result 都要能在归档产物里看到，不只是「查询代码
    存在」，而是「查出来的值是对的」。

    AgentDecision 属 CATALOG 逻辑库，``archive_run`` 通过 Catalog RPC 读取
    DTO；测试用 fake RPC 隔离传输，同时保留真实归档组装断言。
    """
    from thor_platform import db as db_mod

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    async def fake_put(key, data, mime="application/octet-stream", bucket=None):
        return None

    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", fake_put)

    tenant, run_id = "t-wire", "run-wire-1"
    db_session.add(Tenant(id=tenant, name="wire", slug="wire"))
    db_session.add(Session(id="sess-wire", tenant_id=tenant,
                           workspace_id="ws-wire", user_id="u-1"))
    run = Run(id=run_id, tenant_id=tenant, session_id="sess-wire",
             user_id="u-1", status=RunStatus.completed,
             agent_config={"name": "pricing-agent"}, usage={},
             finished_at=datetime(2026, 8, 17, 3, 0, 0))
    db_session.add(run)
    seq = 1
    for etype, payload in [
        ("model.provider", {"provider": "deepseek", "model": "deepseek-chat"}),
        *_memory_search_events(run_id, call_id="m1", seq_start=seq,
                               hit_ids=["mem-9"]),
        ("tool.call", {"id": "c1", "name": "commerce.pricing.set",
                       "args": {"sku": "SKU-1", "price_cents": 1899}}),
        ("tool.result", {"id": "c1", "name": "commerce.pricing.set",
                         "output": "ok"}),
    ]:
        db_session.add(RunEvent(tenant_id=tenant, run_id=run_id, seq=seq,
                                type=etype, payload=payload,
                                created_at=datetime(2026, 8, 17, 3, 0, seq)))
        seq += 1
    await db_session.commit()

    # AgentDecision 通过独立会话写（同引擎，模拟真实的 CATALOG 会话），
    # 与真实生产的会话拓扑一致（agent_decisions 与 runs 不同库）。
    decision_id = "decision-wire-1"
    async with factory() as cdb:
        cdb.add(AgentDecision(
            id=decision_id, tenant_id=tenant, env="prod", domain="commerce",
            agent_type="pricing-agent", source="engine", run_id=run_id,
            snapshot_json={"signals": {"margin_rate": 0.31}}))
        await cdb.commit()

    from thor.platform.infra.catalog_decision_client import catalog_decision_client
    async def fake_context(**kwargs):
        assert kwargs == {"tenant_id": tenant, "run_id": run_id}
        return {"decision_id": decision_id,
                "signals": {"margin_rate": 0.31}}
    monkeypatch.setattr(catalog_decision_client, "context_for_run",
                        fake_context)

    assert await archive_run(db_session, run) is True
    await db_session.commit()

    row = await db_session.scalar(select(AgentTrajectory).where(
        AgentTrajectory.run_id == run_id))
    assert row is not None
    assert row.decision_id == decision_id, (
        "归档必须落 decision_id，否则结算器按 decision_id 反查这一行时找不到")
    price_step = next(s for s in row.turns if s["tool_call"]
                      and s["tool_call"]["name"] == "commerce.pricing.set")
    assert price_step["context_digest"]["signals"] == {"margin_rate": 0.31}
    assert price_step["context_digest"]["memory_ids"] == ["mem-9"]
    assert price_step["context_digest"]["objective_id"] == ""


@pytest.mark.asyncio
async def test_archive_then_settle_backfills_the_same_trajectory_row(
        db_session, db_engine, monkeypatch):
    """打回项修复的端到端证据：归档器写的 ``decision_id`` 必须是 3A0-5
    结算器能找到的那把钥匙——否则两个批次各自测得全绿，拼起来学习链仍然
    是断的（这正是首轮验收报告 open questions 第一条指出的缺口）。

    流程与两个交付原样对齐，不抄近道：
    1. ``archive_run`` 产出一行 ``AgentTrajectory``（``decision_id`` 由
       ``_decision_context`` 查出来的真实 AgentDecision.id 填入）；
    2. 真实跑一遍 ``OutcomeSettler.run_once()``（只把域 Resolver 换成受控
       的 fake，隔离 EventSignalFeed 的内部时序，与
       ``test_outcome_settler.py`` 同一手法）——这一步内部会调用
       ``settler.py::_backfill_trajectory``，也就是「settler 的回填逻辑」；
    3. 断言 (a) 结算真的写出了 ``DecisionOutcome.feeds_rsi``（证明 P5 那侧
       没问题）(b) **归档器写的那同一行** ``AgentTrajectory.outcome_verdict``
       被回填成结算结果（证明 P2 写的 decision_id 真的被 P5 用上了，不是
       另外凭空对上的）。
    """
    from thor_platform import db as db_mod

    settler_mod._reset_exogenous_shocks_for_tests()

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    async def fake_put(key, data, mime="application/octet-stream", bucket=None):
        return None

    from thor_platform import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", fake_put)

    tenant, run_id, decision_id = "t-e2e", "run-e2e-1", "decision-e2e-1"
    db_session.add(Tenant(id=tenant, name="e2e", slug="e2e"))
    db_session.add(Session(id="sess-e2e", tenant_id=tenant,
                           workspace_id="ws-e2e", user_id="u-1"))
    run = Run(id=run_id, tenant_id=tenant, session_id="sess-e2e",
             user_id="u-1", status=RunStatus.completed,
             agent_config={"name": "pricing-agent"}, usage={},
             finished_at=datetime(2026, 8, 17, 4, 0, 0))
    db_session.add(run)
    for seq, (etype, payload) in enumerate([
        ("tool.call", {"id": "c1", "name": "commerce.pricing.set",
                       "args": {"sku": "SKU-1", "price_cents": 1899}}),
        ("tool.result", {"id": "c1", "name": "commerce.pricing.set",
                         "output": "ok"}),
    ], start=1):
        db_session.add(RunEvent(tenant_id=tenant, run_id=run_id, seq=seq,
                                type=etype, payload=payload,
                                created_at=datetime(2026, 8, 17, 4, 0, seq)))
    await db_session.commit()

    # acted_at 早于结算 now、且 activation_lag+observation_window 很短，
    # 保证 settler 判它「已到期」；snapshot_json.signals 提供反事实基线。
    acted_at = datetime(2026, 8, 17, 3, 0, 0)
    async with factory() as cdb:
        cdb.add(AgentDecision(
            id=decision_id, tenant_id=tenant, env="prod", domain="commerce",
            agent_type="pricing-agent", source="engine", run_id=run_id,
            playbook_id="commerce.pricing", attribution_method="holdout",
            hypothesis="h", action="commerce.pricing.set", status="executed",
            expected_signal="margin_rate", expected_direction="up",
            expected_min_delta=0.01, activation_lag_sec=0,
            observation_window_sec=60, acted_at=acted_at,
            snapshot_json={"signals": {"margin_rate": 0.20}}))
        await cdb.commit()

    from thor.platform.infra.catalog_decision_client import catalog_decision_client
    async def fake_context(**kwargs):
        assert kwargs == {"tenant_id": tenant, "run_id": run_id}
        return {"decision_id": decision_id,
                "signals": {"margin_rate": 0.20}}
    monkeypatch.setattr(catalog_decision_client, "context_for_run",
                        fake_context)

    # 步骤 1：归档 —— 这是本次打回要修的那条链路。
    assert await archive_run(db_session, run) is True
    await db_session.commit()

    row = await db_session.scalar(select(AgentTrajectory).where(
        AgentTrajectory.run_id == run_id))
    assert row.decision_id == decision_id
    assert row.outcome_verdict == "", "结算前如实留空"

    # 步骤 2：真实跑结算器（fake resolver 隔离真实信号源，判定逻辑不隔离）。
    class _FakeCommerceResolver:
        domain = "commerce"

        async def observe(self, decision, *, now):
            return ResolvedSignal(value=0.30, spec=None)   # 0.20→0.30，命中

    settler = OutcomeSettler(resolvers={"commerce": _FakeCommerceResolver()})
    result = await settler.run_once(now=datetime(2026, 8, 17, 5, 0, 0))
    assert [s.decision_id for s in result.settled] == [decision_id]
    assert result.settled[0].verdict == "hit"

    # 断言 (a)：P5 那侧——DecisionOutcome.feeds_rsi 真的被结算器写出。
    outcome = await db_session.scalar(select(DecisionOutcome).where(
        DecisionOutcome.decision_id == decision_id))
    assert outcome is not None
    assert outcome.feeds_rsi is True, "verdict=hit 必须置 feeds_rsi=True"

    # 断言 (b)：P2 那侧——归档器写的同一行被结算器用 decision_id 找到并回填。
    await db_session.refresh(row)
    assert row.outcome_verdict == "hit", (
        "settler._backfill_trajectory 通过 decision_id 找到了归档器写的这"
        "一行，两个批次的交付在这个联结点是通的")
