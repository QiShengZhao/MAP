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

from app.domain.models import (AgentTrajectory, Run, RunEvent, RunStatus,
                               Session, Tenant)
from app.platform_services.trajectory_archive import (archive_finished_runs,
                                                      archive_run, build_steps,
                                                      trajectory_key)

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

    async def fake_put(key, data, mime="application/octet-stream"):
        captured["key"], captured["data"], captured["mime"] = key, data, mime

    from app.infra import object_storage as os_mod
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
    from app.infra import object_storage as os_mod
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

    from app.infra import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", boom)

    run = await _seed_run(db_session)
    assert await archive_run(db_session, run) is True
    await db_session.commit()
    row = await db_session.scalar(select(AgentTrajectory).where(
        AgentTrajectory.run_id == run.id))
    assert row is not None and row.turns, "S3 失败不应连轨迹一起丢"


@pytest.mark.asyncio
async def test_unfinished_runs_are_not_archived(db_session, monkeypatch):
    from app.infra import object_storage as os_mod
    monkeypatch.setattr(os_mod.object_storage, "put", lambda *a, **kw: _noop())

    await _seed_run(db_session, run_id="run-running-1",
                    status=RunStatus.running)
    assert await archive_finished_runs(db_session) == 0


@pytest.mark.asyncio
async def test_rebuild_script_produces_training_samples(db_session,
                                                        monkeypatch):
    """出口验收 #6：从归档重建出 (context, action, outcome) 三元组。"""
    blob = {}

    async def fake_put(key, data, mime="application/octet-stream"):
        blob["data"] = data

    from app.infra import object_storage as os_mod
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
