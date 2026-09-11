"""Eval-prod 背离监控（三期批次 3B2-1，docs/phase3/batch3B-plan.md §4）。

覆盖交付物要求的全部条目：
1. 四态（diverged / aligned / insufficient_samples / not_applicable）
   各至少一例；
2. 已结算样本 < ``min_settled_samples``（默认 20）必报
   ``insufficient_samples``，不能报 ``aligned``（防"判据静默做错事"）；
3. ``diverged`` 触发 ``eval_registry_repo.freeze_gate`` 且落库后
   ``gate_status == "frozen"``，并发一次告警（去重：同一 ISO 周内重跑
   不重复告警）；
4. 解冻仍要审批凭据（``apply_threshold_update(unfreeze=True)`` 无凭据
   拒绝，即使冻结是背离监控自动触发的）；
5. 周报落库（幂等，按 ISO 周分桶，不重复插入）；
6. 定时任务已挂进 ``app.scheduling.registry``；
7. ``GET /v1/eval/suites/{suite_key}/divergence`` 端点鉴权与响应形态。

判定逻辑本身（跨库读、gap 判据、相关系数辅助诊断）全在
``agent.intelligence.eval_registry.divergence``，本文件同
``test_eval_regression.py`` 既定分工构造数据 + 断言，不重新实现判据。
"""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.eval_models import (EvalRegistryCase,
                                    EvalRegistryDivergenceReport,
                                    EvalRegistryThreshold,
                                    ThresholdApprovalCredential,
                                    ThresholdApprovalError)
from thor.domain.models import AgentDecision, DecisionOutcome
from thor.governance import eval_registry_repo as repo
from thor.intelligence.eval_registry import divergence as div

# 本文件混有同步测试（``test_job_registered_in_scheduler_registry``）——
# 不用模块级 ``pytestmark = pytest.mark.asyncio``（``pytest.ini`` 已
# ``asyncio_mode = auto``，异步测试无需任何标记即可运行），与
# ``test_outcome_settler.py`` 同一混合写法一致。

TENANT = "tenant-eval-divergence"
DOMAIN = "commerce"


# ---------------------------------------------------------------- fixtures

@pytest.fixture
async def db(db_engine, monkeypatch):
    """把 ``db_mod.SessionLocal`` 指到测试引擎——``divergence.py`` 内部
    ``db_mod.session_for(CATALOG)`` 读 ``agent_decisions``/
    ``decision_outcomes`` 需要落到与本文件构造 ``eval_registry_*`` 行
    同一个 sqlite 引擎（同 ``test_outcome_settler.py`` 的 ``db`` fixture
    套路，见该文件）。返回值是 sessionmaker，调用方用
    ``async with db() as s:`` 逐次开会话。"""
    from thor_platform import db as db_mod
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    return factory


@pytest.fixture(autouse=True)
def _redis_patch(monkeypatch):
    """默认把告警 publish 打到一个 no-op AsyncMock 上——大多数用例不关心
    告警本身，只有专门的告警测试会读取这个 mock 的调用记录（通过
    ``div.redis_client.publish`` 这同一个对象拿到）。"""
    from thor_platform.redis_client import redis_client as real_redis_client
    mock = AsyncMock(return_value=None)
    monkeypatch.setattr(real_redis_client, "publish", mock)
    return mock


# ---------------------------------------------------------------- 构造辅助

async def _make_case(factory, case_key="case-1", domain=DOMAIN, **overrides):
    async with factory() as s:
        case = EvalRegistryCase(
            tenant_id=TENANT, case_key=case_key, version=1,
            dataset_key="seed", source="seed", domain=domain,
            scoring_fn="default_scoring", **overrides)
        s.add(case)
        await s.commit()
        return case


async def _make_suite(factory, suite_key, case_key="case-1", domain=DOMAIN):
    async with factory() as s:
        suite = await repo.create_suite_version(
            s, suite_key=suite_key, version=1, case_refs=[(case_key, 1)],
            tenant_id=TENANT, domain=domain,
            description="divergence test suite")
        await s.commit()
        return suite


async def _make_run(factory, suite, *, run_key, pass_rate, started_at,
                    gate_passed=True):
    async with factory() as s:
        run = await repo.persist_run(
            s, suite_id=suite.id, run_key=run_key, tenant_id=TENANT,
            trigger="ci", gate_passed=gate_passed, pass_rate=pass_rate,
            visible_pass_rate=pass_rate, started_at=started_at)
        await s.commit()
        return run


async def _make_decision(factory, *, domain=DOMAIN, env="prod"):
    async with factory() as s:
        d = AgentDecision(tenant_id=TENANT, domain=domain, env=env)
        s.add(d)
        await s.commit()
        return d.id


async def _make_outcome(factory, *, decision_id, verdict, settled_at,
                        feeds_rsi=True, env="prod"):
    async with factory() as s:
        o = DecisionOutcome(
            decision_id=decision_id, tenant_id=TENANT, env=env,
            window="primary", settle_at=settled_at, settled_at=settled_at,
            verdict=verdict, feeds_rsi=feeds_rsi)
        s.add(o)
        await s.commit()
        return o


async def _seed_settled_batch(factory, *, n, verdict, base_time,
                              domain=DOMAIN, step_hours=1.0):
    """造 n 条 (AgentDecision, DecisionOutcome) 对，verdict 统一。"""
    for i in range(n):
        did = await _make_decision(factory, domain=domain)
        await _make_outcome(
            factory, decision_id=did, verdict=verdict,
            settled_at=base_time + timedelta(hours=step_hours * i))


# ---------------------------------------------------------------- 1. not_applicable

async def test_not_applicable_when_suite_has_no_domain(db):
    await _make_case(db, domain="")
    await _make_suite(db, "suite-no-domain", domain="")

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-no-domain", tenant_id=TENANT)

    assert verdict.status == div.STATUS_NOT_APPLICABLE
    assert "domain" in verdict.detail.lower()


async def test_not_applicable_when_domain_has_no_prod_decisions_ever(db):
    """domain 已配置，但这个 domain 在 prod 环境从未产生过任何
    AgentDecision——结构性没有对应关系，不是"窗口内样本不足"。"""
    await _make_case(db)
    await _make_suite(db, "suite-no-prod-decisions")

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-no-prod-decisions", tenant_id=TENANT)

    assert verdict.status == div.STATUS_NOT_APPLICABLE
    assert verdict.status != div.STATUS_INSUFFICIENT_SAMPLES


async def test_divergence_not_found_error_for_missing_suite(db):
    async with db() as s:
        with pytest.raises(div.DivergenceNotFoundError):
            await div.detect_divergence(
                s, suite_key="no-such-suite", tenant_id=TENANT)


# ---------------------------------------------------------------- 2. insufficient_samples

async def test_insufficient_samples_when_settled_count_below_threshold(db):
    """已结算样本(5) < min_settled_samples(20 默认) —— 必须报样本不足，
    不能报 aligned（哪怕两侧的率碰巧很接近）。"""
    await _make_case(db)
    suite = await _make_suite(db, "suite-few-samples")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.9,
                    started_at=now - timedelta(days=1))
    await _seed_settled_batch(db, n=5, verdict="hit", base_time=now - timedelta(days=2))

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-few-samples", tenant_id=TENANT, now=now)

    assert verdict.status == div.STATUS_INSUFFICIENT_SAMPLES
    assert verdict.status != div.STATUS_ALIGNED
    assert verdict.prod_settled_count == 5


async def test_insufficient_samples_when_no_eval_runs_in_window(db):
    """prod 侧已结算样本充足(25>=20)，但 suite 在窗口内一次 eval run 都
    没有——即使 prod 侧够，也不能编一个结论出来。"""
    await _make_case(db)
    await _make_suite(db, "suite-no-eval-runs")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _seed_settled_batch(db, n=25, verdict="hit", base_time=now - timedelta(days=2))

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-no-eval-runs", tenant_id=TENANT, now=now)

    assert verdict.status == div.STATUS_INSUFFICIENT_SAMPLES
    assert verdict.eval_run_count == 0


async def test_confounded_and_inconclusive_outcomes_do_not_count_as_settled(db):
    """``feeds_rsi=False``（confounded/inconclusive）不计入已结算样本
    ——与 ``outcome.settler`` 模块 docstring「宁可丢样本，不可喂噪声」
    同一取舍。20 条 feeds_rsi=False 不该凑够 min_settled_samples。"""
    await _make_case(db)
    suite = await _make_suite(db, "suite-noisy")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.9,
                    started_at=now - timedelta(days=1))
    for i in range(20):
        did = await _make_decision(db)
        await _make_outcome(
            db, decision_id=did, verdict="confounded",
            settled_at=now - timedelta(days=2, hours=-i), feeds_rsi=False)

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-noisy", tenant_id=TENANT, now=now)

    assert verdict.status == div.STATUS_INSUFFICIENT_SAMPLES
    assert verdict.prod_settled_count == 0


# ---------------------------------------------------------------- 3. aligned / diverged

async def test_aligned_when_gap_within_threshold(db):
    await _make_case(db)
    suite = await _make_suite(db, "suite-aligned")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.9,
                    started_at=now - timedelta(days=1))
    await _seed_settled_batch(db, n=20, verdict="hit", base_time=now - timedelta(days=4))
    await _seed_settled_batch(db, n=5, verdict="miss", base_time=now - timedelta(days=3))

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-aligned", tenant_id=TENANT, now=now)

    assert verdict.status == div.STATUS_ALIGNED
    assert verdict.prod_hit_rate == pytest.approx(0.8)
    assert verdict.gap == pytest.approx(0.1)


async def test_diverged_when_gap_exceeds_threshold(db):
    await _make_case(db)
    suite = await _make_suite(db, "suite-diverged")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.95,
                    started_at=now - timedelta(days=1))
    await _seed_settled_batch(db, n=5, verdict="hit", base_time=now - timedelta(days=4))
    await _seed_settled_batch(db, n=20, verdict="miss", base_time=now - timedelta(days=3))

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-diverged", tenant_id=TENANT, now=now)

    assert verdict.status == div.STATUS_DIVERGED
    assert verdict.gap is not None and verdict.gap > verdict.divergence_threshold


# ---------------------------------------------------------------- 相关系数（辅助诊断）

async def test_correlation_computed_when_enough_daily_pairs(db):
    await _make_case(db)
    suite = await _make_suite(db, "suite-correlation")
    now = datetime(2026, 3, 10, 12, 0, 0)
    days = [now - timedelta(days=8), now - timedelta(days=6),
           now - timedelta(days=4), now - timedelta(days=2)]
    pass_rates = [0.95, 0.8, 0.6, 0.3]
    verdict_mixes = [["hit"] * 5, ["hit"] * 3 + ["miss"] * 2,
                     ["hit"] * 2 + ["miss"] * 3, ["hit"] * 1 + ["miss"] * 4]
    for i, day in enumerate(days):
        await _make_run(db, suite, run_key=f"run-{i}", pass_rate=pass_rates[i],
                        started_at=day)
        for j, v in enumerate(verdict_mixes[i]):
            did = await _make_decision(db)
            await _make_outcome(db, decision_id=did, verdict=v,
                                settled_at=day + timedelta(hours=j))

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-correlation", tenant_id=TENANT, now=now)

    assert verdict.prod_settled_count == 20
    assert verdict.correlation_n_buckets >= 3
    assert verdict.correlation is not None
    # 构造数据里 pass_rate 与 hit_rate 同向递减——强正相关。
    assert verdict.correlation > 0.9


async def test_correlation_none_when_fewer_than_three_paired_days(db):
    await _make_case(db)
    suite = await _make_suite(db, "suite-corr-none")
    now = datetime(2026, 3, 1, 12, 0, 0)
    day = now - timedelta(days=2)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.9, started_at=day)
    await _seed_settled_batch(db, n=20, verdict="hit", base_time=day, step_hours=0.05)

    async with db() as s:
        verdict = await div.detect_divergence(
            s, suite_key="suite-corr-none", tenant_id=TENANT, now=now)

    assert verdict.correlation is None
    assert verdict.correlation_n_buckets < div.MIN_CORRELATION_BUCKETS


# ---------------------------------------------------------------- 4. freeze_gate + 告警 + 幂等

async def test_diverged_triggers_freeze_gate_and_alert(db, _redis_patch):
    await _make_case(db)
    now = datetime(2026, 3, 1, 12, 0, 0)

    # ---- 构造：diverged 场景 ----
    real_suite = await _make_suite(db, "suite-freeze-real")
    await _make_run(db, real_suite, run_key="run-1", pass_rate=0.95,
                    started_at=now - timedelta(days=1))
    await _seed_settled_batch(db, n=5, verdict="hit", base_time=now - timedelta(days=4))
    await _seed_settled_batch(db, n=20, verdict="miss", base_time=now - timedelta(days=3))

    async with db() as s:
        result = await div.generate_and_persist_report(
            s, suite_key="suite-freeze-real", tenant_id=TENANT, now=now)

    assert result["status"] == div.STATUS_DIVERGED
    assert result["gate_frozen"] is True
    assert result["alerted"] is True
    assert result["created"] is True

    _redis_patch.assert_awaited_once()
    channel = _redis_patch.call_args.args[0]
    assert channel == div.EVAL_DIVERGENCE_ALERT_CHANNEL

    async with db() as s:
        threshold = await s.scalar(select(EvalRegistryThreshold).where(
            EvalRegistryThreshold.tenant_id == TENANT,
            EvalRegistryThreshold.suite_key == "suite-freeze-real"))
    assert threshold is not None
    assert threshold.gate_status == "frozen"

    # ---- 同一 ISO 周内重跑：幂等更新，不重复插入、不重复告警 ----
    async with db() as s:
        result2 = await div.generate_and_persist_report(
            s, suite_key="suite-freeze-real", tenant_id=TENANT,
            now=now + timedelta(hours=2))

    assert result2["created"] is False
    assert result2["alerted"] is False
    _redis_patch.assert_awaited_once()   # 仍然只调用过一次

    async with db() as s:
        rows = (await s.scalars(select(EvalRegistryDivergenceReport).where(
            EvalRegistryDivergenceReport.tenant_id == TENANT,
            EvalRegistryDivergenceReport.suite_key == "suite-freeze-real"
        ))).all()
    assert len(rows) == 1
    assert rows[0].status == div.STATUS_DIVERGED
    assert rows[0].gate_frozen is True


async def test_aligned_report_persists_without_freezing_or_alerting(db, _redis_patch):
    await _make_case(db)
    suite = await _make_suite(db, "suite-aligned-report")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.9,
                    started_at=now - timedelta(days=1))
    await _seed_settled_batch(db, n=20, verdict="hit", base_time=now - timedelta(days=4))
    await _seed_settled_batch(db, n=5, verdict="miss", base_time=now - timedelta(days=3))

    async with db() as s:
        result = await div.generate_and_persist_report(
            s, suite_key="suite-aligned-report", tenant_id=TENANT, now=now)

    assert result["status"] == div.STATUS_ALIGNED
    assert result["gate_frozen"] is False
    assert result["alerted"] is False
    _redis_patch.assert_not_awaited()

    async with db() as s:
        threshold = await s.scalar(select(EvalRegistryThreshold).where(
            EvalRegistryThreshold.tenant_id == TENANT,
            EvalRegistryThreshold.suite_key == "suite-aligned-report"))
    # aligned 不冻结——threshold 行可能压根没被创建（本模块只在 diverged
    # 时才 get_or_create），这里两种情况都要接受。
    assert threshold is None or threshold.gate_status == "active"


# ---------------------------------------------------------------- 5. 解冻仍要凭据

async def test_unfreeze_still_requires_credential_after_divergence_freeze(
        db, _redis_patch):
    await _make_case(db)
    suite = await _make_suite(db, "suite-unfreeze")
    now = datetime(2026, 3, 1, 12, 0, 0)
    await _make_run(db, suite, run_key="run-1", pass_rate=0.95,
                    started_at=now - timedelta(days=1))
    await _seed_settled_batch(db, n=5, verdict="hit", base_time=now - timedelta(days=4))
    await _seed_settled_batch(db, n=20, verdict="miss", base_time=now - timedelta(days=3))

    async with db() as s:
        await div.generate_and_persist_report(
            s, suite_key="suite-unfreeze", tenant_id=TENANT, now=now)

    async with db() as s:
        threshold = await s.scalar(select(EvalRegistryThreshold).where(
            EvalRegistryThreshold.tenant_id == TENANT,
            EvalRegistryThreshold.suite_key == "suite-unfreeze"))
        assert threshold.gate_status == "frozen"

        with pytest.raises(ThresholdApprovalError):
            await repo.apply_threshold_update(
                s, threshold, credential=None, unfreeze=True)

        credential = ThresholdApprovalCredential(
            approved_by="ops@example.com", proposal_ref="PROP-eval-1",
            approved_at=datetime.utcnow())
        updated = await repo.apply_threshold_update(
            s, threshold, credential=credential, unfreeze=True)
        await s.commit()

    assert updated.gate_status == "active"
    assert updated.frozen_reason == ""


# ---------------------------------------------------------------- 6. job 注册

def test_job_registered_in_scheduler_registry():
    from thor.scheduling import registry
    import thor.intelligence.eval_registry.divergence_job  # noqa: F401

    assert "eval_divergence_report_timer" in registry.background_job_names()


# ================================================================== API 端点

async def _make_admin(client, db_session, email="div-admin@x.com"):
    from thor.domain.models import User

    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "div-desk"})
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _api_create_case(client, headers, case_key, *, domain="commerce"):
    body = {
        "case_key": case_key, "version": 1, "domain": domain,
        "dataset_key": "seed", "source": "seed",
        "input_snapshot": {
            "signals": {"commerce.cart.abandoned_rate": 0.45},
            "objective_id": "commerce.growth.cart_recovery",
            "available_tools": ["commerce.coupon.issue"],
            "playbook_id": "commerce.cart.recovery", "playbook_version": 1,
            "clock": "2026-01-01T00:00:00",
        },
        "assertions": ["discount_pct >= 5", "discount_pct <= 20"],
        "scoring_fn": "", "n_repeats": 2,
    }
    r = await client.post("/v1/eval/cases", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _api_create_suite(client, headers, suite_key, case_refs, domain="commerce"):
    r = await client.post("/v1/eval/suites", headers=headers, json={
        "suite_key": suite_key, "domain": domain,
        "description": "divergence api test suite", "case_refs": case_refs})
    assert r.status_code == 201, r.text
    return r.json()


async def test_divergence_endpoint_requires_auth(client):
    r = await client.get("/v1/eval/suites/whatever/divergence")
    assert r.status_code == 401


async def test_divergence_endpoint_rejects_non_platform_admin(client):
    h = await _register(client, "div-regular@x.com", "div-regular-tenant")
    r = await client.get("/v1/eval/suites/whatever/divergence", headers=h)
    assert r.status_code == 403


async def test_divergence_endpoint_404_when_suite_missing(client, db_session):
    h = await _make_admin(client, db_session)
    r = await client.get("/v1/eval/suites/no-such-suite/divergence",
                         headers=h)
    assert r.status_code == 404


async def test_divergence_endpoint_no_report_yet(client, db_session):
    h = await _make_admin(client, db_session, "div-admin-2@x.com")
    await _api_create_case(client, h, "case-api-div-1")
    await _api_create_suite(client, h, "suite-api-noreport",
                            [{"case_key": "case-api-div-1", "version": 1}])

    r = await client.get("/v1/eval/suites/suite-api-noreport/divergence",
                         headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "no_report_yet"
    assert body["gate_status"] == "unconfigured"


async def test_divergence_endpoint_returns_latest_persisted_report(
        client, db_session):
    h = await _make_admin(client, db_session, "div-admin-3@x.com")
    await _api_create_case(client, h, "case-api-div-2")
    suite = await _api_create_suite(client, h, "suite-api-report",
                                    [{"case_key": "case-api-div-2",
                                      "version": 1}])

    now = datetime(2026, 3, 1, 12, 0, 0)
    # 直接用 divergence 模块在同一 db_session 上生成一份 aligned 报告
    # （不经 HTTP——落库路径已由上面的单测覆盖，这里只验证端点读取正确）。
    from thor.domain.eval_models import EvalRegistrySuite
    suite_row = await db_session.scalar(select(EvalRegistrySuite).where(
        EvalRegistrySuite.suite_key == "suite-api-report"))
    assert suite_row is not None

    await repo.persist_run(
        db_session, suite_id=suite_row.id, run_key="run-api-1",
        tenant_id="", trigger="manual", gate_passed=True, pass_rate=0.9,
        visible_pass_rate=0.9, started_at=now - timedelta(days=1))
    for i in range(20):
        did_row = AgentDecision(tenant_id="", domain="commerce", env="prod")
        db_session.add(did_row)
        await db_session.flush()
        db_session.add(DecisionOutcome(
            decision_id=did_row.id, tenant_id="", env="prod",
            window="primary", settle_at=now - timedelta(days=3, hours=-i),
            settled_at=now - timedelta(days=3, hours=-i), verdict="hit",
            feeds_rsi=True))
    await db_session.commit()

    result = await div.generate_and_persist_report(
        db_session, suite_key="suite-api-report", tenant_id="", now=now)
    assert result["status"] == div.STATUS_ALIGNED

    r = await client.get("/v1/eval/suites/suite-api-report/divergence",
                         headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == div.STATUS_ALIGNED
    # aligned 从不冻结 gate，本模块也只在 diverged 时才 get_or_create
    # threshold（见 generate_and_persist_report）——从没配置过阈值的
    # suite 的 threshold 行永远不存在，端点如实报 "unconfigured"，不是
    # 假装它已经是 "active" 配置好的。
    assert body["gate_status"] == "unconfigured"
    assert body["prod_settled_count"] == 20
