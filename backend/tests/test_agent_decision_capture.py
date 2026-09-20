"""二期批次 A · N2/N3：决策落库与驳回样本自动捕获。

商家点「驳回」的每一次，都是**带人类判断的高质量负样本**。一期完全没利用，
不捕获就永久丢失（docs/phase2/batch0-plan.md §3）。这里守的是那条捕获链路
本身没断，而不是 Eval Harness 的打分逻辑（那在 test_engine_eval.py）。
"""
import json

import pytest
from sqlalchemy import select

# 注册 ERP 表到 Base.metadata（conftest 的 create_all 才能建出 erp_* 表）
from MAPstore.backend.domain import erp_models  # noqa: F401
from thor.domain.models import EvalCaseRecord
from thor.domain.models import AgentDecision
from thor_platform import db as db_mod


async def _register(client, email: str, tenant: str):
    await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd", "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _awaiting_run(client, h) -> str:
    r = await client.post("/v1/erp/agent/source-import", headers=h, json={
        "source_channel": "1688",
        "external_product_id": "offer-2001",
        "offer_id": "offer-2001",
        "title": "Desk Lamp",
        "price_cents": 4999,
        "supplier_cost_cents": 1200,
        "idempotency_key": "1688:offer-2001:v1",
    })
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "awaiting_approval"
    return r.json()["run_id"]


@pytest.mark.asyncio
async def test_rejection_captures_decision_and_eval_case(client):
    h = await _register(client, "reject-cap@x.com", "reject-cap")
    run_id = await _awaiting_run(client, h)

    reason = "供货成本算错了，毛利是负的"
    r = await client.post(f"/v1/erp/agent/runs/{run_id}/reject",
                          headers=h, params={"reason": reason})
    assert r.status_code == 200, r.text

    async with db_mod.SessionLocal() as s:
        d = await s.scalar(select(AgentDecision).where(
            AgentDecision.run_id == run_id))
        assert d is not None, "驳回没有产出 AgentDecision，负样本已丢失"
        assert d.status == "rejected"
        assert d.rejected_reason == reason, "人写的驳回理由是最有价值的部分"
        # 结算三要素必须独立成列（batch0-plan §2.1 / 出口验收 #4）
        assert d.attribution_method == "holdout"
        assert d.activation_lag_sec == 0
        assert d.observation_window_sec == 0
        # 引擎前的样本要能一眼认出来
        assert d.playbook_id.startswith("legacy:")

        case = await s.scalar(select(EvalCaseRecord).where(
            EvalCaseRecord.decision_id == d.id))
        assert case is not None, "驳回没有生成 EvalCase"
        assert case.tags == ["rejected"]
        assert case.rejected_reason == reason


@pytest.mark.asyncio
async def test_eval_case_snapshot_is_self_contained(client):
    """快照反序列化后不得触发任何外部读取（batch0-plan §3.2）。

    否则同一个 case 在不同时间跑出不同结果，回归门禁就失去意义。这里用
    「JSON 往返后仍是纯数据 + 契约要求的键齐全」来断言自包含——凡是需要
    再查一次库才能解释的字段，都不该只存一个 id。
    """
    h = await _register(client, "reject-snap@x.com", "reject-snap")
    run_id = await _awaiting_run(client, h)
    await client.post(f"/v1/erp/agent/runs/{run_id}/reject",
                      headers=h, params={"reason": "先不铺这个品"})

    async with db_mod.SessionLocal() as s:
        case = await s.scalar(select(EvalCaseRecord))
        snap = case.input_snapshot

    # 纯数据往返：不含任何需要惰性加载的 ORM 对象
    restored = json.loads(json.dumps(snap))
    assert restored == snap

    for key in ("signals", "memory_hits", "objective", "available_tools",
                "playbook", "clock"):
        assert key in restored, f"快照缺少契约要求的键：{key}"
    assert restored["clock"], "没有决策时点，回放无法确定当时的时间上下文"


@pytest.mark.asyncio
async def test_rejected_decision_does_not_leak_across_tenants(client):
    """决策样本按租户隔离——负样本里含商家的成本与经营判断。"""
    h1 = await _register(client, "reject-t1@x.com", "reject-t1")
    run_id = await _awaiting_run(client, h1)
    await client.post(f"/v1/erp/agent/runs/{run_id}/reject",
                      headers=h1, params={"reason": "不做"})

    h2 = await _register(client, "reject-t2@x.com", "reject-t2")
    r = await client.post(f"/v1/erp/agent/runs/{run_id}/reject",
                          headers=h2, params={"reason": "偷看"})
    assert r.status_code == 409, "别的租户不该能操作这条 run"
