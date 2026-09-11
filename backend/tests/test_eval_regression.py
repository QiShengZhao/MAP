"""回归基线检测（三期批次 3B2-2，docs/phase3/batch3B-plan.md §4）。

覆盖交付物要求的四条：
1. 三态（regressed / no_regression / insufficient_baseline）各至少一例；
2. None 率被排除出比较——有 None 的 run 既不参与基线，也不作为被检对象
   对应维度的判定输入（该维度必须报 insufficient_baseline，不当 0/1）；
3. 基线随新 gate-pass run 增长（insufficient_baseline → 有判定结论）；
4. API 端点鉴权与响应形态（``GET /v1/eval/suites/{suite_key}/regression``）。
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from thor.domain.eval_models import EvalRegistryCase
from thor.governance import eval_registry_repo as repo
from thor.intelligence.eval_registry import regression as regr

pytestmark = pytest.mark.asyncio

TENANT = "tenant-eval-regression"


# ---------------------------------------------------------------- 构造辅助

async def _make_case(db_session, case_key="case-1", version=1, **overrides):
    case = EvalRegistryCase(
        tenant_id=TENANT, case_key=case_key, version=version,
        dataset_key="seed", source="seed", domain="commerce",
        scoring_fn="default_scoring", **overrides)
    db_session.add(case)
    await db_session.flush()
    return case


async def _make_suite(db_session, suite_key, case_key="case-1", version=1):
    return await repo.create_suite_version(
        db_session, suite_key=suite_key, version=version,
        case_refs=[(case_key, 1)], tenant_id=TENANT, domain="commerce",
        description="regression test suite")


async def _make_run(db_session, suite, *, run_key, gate_passed, pass_rate,
                    visible_pass_rate=None, held_out_pass_rate=None,
                    started_at=None):
    return await repo.persist_run(
        db_session, suite_id=suite.id, run_key=run_key, tenant_id=TENANT,
        trigger="ci", gate_passed=gate_passed, pass_rate=pass_rate,
        visible_pass_rate=(visible_pass_rate if visible_pass_rate is not None
                           else pass_rate),
        held_out_pass_rate=held_out_pass_rate, started_at=started_at)


def _times(n, *, base=None, step_minutes=10):
    base = base or datetime(2026, 1, 1, 0, 0, 0)
    return [base + timedelta(minutes=step_minutes * i) for i in range(n)]


# ---------------------------------------------------------------- 1a. insufficient_baseline（样本不足）

async def test_insufficient_baseline_when_fewer_than_min_samples(db_session):
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-insufficient")
    times = _times(4)
    for i, t in enumerate(times[:-1]):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=0.9, started_at=t)
    candidate = await _make_run(db_session, suite, run_key="candidate",
                                gate_passed=True, pass_rate=0.9,
                                started_at=times[-1])

    verdict = await regr.detect_regression(
        db_session, suite_key="suite-insufficient", tenant_id=TENANT,
        candidate_run_id=candidate.id)

    assert verdict.status == regr.STATUS_INSUFFICIENT_BASELINE
    pr = verdict.metrics["pass_rate"]
    assert pr.status == regr.STATUS_INSUFFICIENT_BASELINE
    assert pr.baseline_n == 3   # 只有 base-0..2 早于 candidate 的时间戳
    assert pr.candidate_value == 0.9
    # 样本不足必须显式报"样本不足"，不是伪装成"无回退"。
    assert pr.status != regr.STATUS_NO_REGRESSION


# ---------------------------------------------------------------- 1b. no_regression

async def test_no_regression_when_candidate_within_baseline_band(db_session):
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-stable")
    times = _times(6)
    # 三率都给足值——这条用例要看的是「整体没有回退」这条汇总结论，不是
    # None 语义（那条另有专门用例覆盖），三率保持一致才能让汇总真正落到
    # no_regression 而不是被某个恒为 None 的率拖成 insufficient_baseline。
    for i, t in enumerate(times[:-1]):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=0.90,
                        held_out_pass_rate=0.90, started_at=t)
    candidate = await _make_run(db_session, suite, run_key="candidate",
                                gate_passed=True, pass_rate=0.90,
                                held_out_pass_rate=0.90, started_at=times[-1])

    verdict = await regr.detect_regression(
        db_session, suite_key="suite-stable", tenant_id=TENANT,
        candidate_run_id=candidate.id)

    assert verdict.status == regr.STATUS_NO_REGRESSION
    pr = verdict.metrics["pass_rate"]
    assert pr.status == regr.STATUS_NO_REGRESSION
    assert pr.baseline_n == 5
    assert pr.baseline_mean == pytest.approx(0.90)
    assert pr.baseline_std == pytest.approx(0.0)
    assert pr.cutoff == pytest.approx(0.90)


# ---------------------------------------------------------------- 1c. regressed

async def test_regressed_when_candidate_drops_below_cutoff(db_session):
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-dropped")
    times = _times(6)
    # 基线围绕 0.90 小幅波动。
    baseline_scores = [0.90, 0.92, 0.88, 0.91, 0.89]
    for i, (t, score) in enumerate(zip(times[:-1], baseline_scores)):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=score, started_at=t)
    # 候选大幅跌到 0.40——远低于任何合理的 mean-k*std 截断。
    candidate = await _make_run(db_session, suite, run_key="candidate",
                                gate_passed=True, pass_rate=0.40,
                                started_at=times[-1])

    verdict = await regr.detect_regression(
        db_session, suite_key="suite-dropped", tenant_id=TENANT,
        candidate_run_id=candidate.id)

    assert verdict.status == regr.STATUS_REGRESSED
    pr = verdict.metrics["pass_rate"]
    assert pr.status == regr.STATUS_REGRESSED
    assert pr.candidate_value == 0.40
    assert pr.cutoff is not None and pr.candidate_value < pr.cutoff


# ---------------------------------------------------------------- 2. None 率被排除出比较

async def test_none_rate_excluded_from_baseline_and_from_candidate_dimension(
        db_session):
    """held_out_pass_rate 全程 None（比如 held_out_ratio=0 的合法 suite）
    ——这些 None 值的历史 run 不该被算进 held_out_pass_rate 的基线，
    候选 run 的 held_out_pass_rate=None 也不该被当 0 或 1 去跟基线比较，
    该维度必须独立报 insufficient_baseline，同时不能连累 pass_rate 这个
    维度（pass_rate 全程都有值，应该能正常判定）。"""
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-none-rate")
    times = _times(6)
    for i, t in enumerate(times[:-1]):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=0.9,
                        held_out_pass_rate=None, started_at=t)
    candidate = await _make_run(db_session, suite, run_key="candidate",
                                gate_passed=True, pass_rate=0.9,
                                held_out_pass_rate=None, started_at=times[-1])

    verdict = await regr.detect_regression(
        db_session, suite_key="suite-none-rate", tenant_id=TENANT,
        candidate_run_id=candidate.id)

    hop = verdict.metrics["held_out_pass_rate"]
    assert hop.status == regr.STATUS_INSUFFICIENT_BASELINE
    assert hop.candidate_value is None
    assert hop.baseline_n == 0     # 没有任何 held_out_pass_rate 非空的历史行
    assert hop.baseline_mean is None
    assert hop.baseline_std is None

    # pass_rate 维度不受连累，独立判出 no_regression。
    pr = verdict.metrics["pass_rate"]
    assert pr.status == regr.STATUS_NO_REGRESSION
    assert pr.baseline_n == 5

    # 整体聚合报 insufficient_baseline（不确定性不能被其它维度掩盖）。
    assert verdict.status == regr.STATUS_INSUFFICIENT_BASELINE


async def test_gate_failed_runs_never_enter_baseline_even_with_high_score(
        db_session):
    """基线只取 gate_passed=True 的行——一个高分但 gate 没过的 run 不该
    被算进基线（哪怕它的 pass_rate 数值本身很高）。"""
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-gate-filter")
    times = _times(6)
    for i, t in enumerate(times[:-1]):
        # gate_passed=False，即使 pass_rate 很高也不该进基线。
        await _make_run(db_session, suite, run_key=f"failed-{i}",
                        gate_passed=False, pass_rate=0.99, started_at=t)
    candidate = await _make_run(db_session, suite, run_key="candidate",
                                gate_passed=True, pass_rate=0.5,
                                started_at=times[-1])

    verdict = await regr.detect_regression(
        db_session, suite_key="suite-gate-filter", tenant_id=TENANT,
        candidate_run_id=candidate.id)

    pr = verdict.metrics["pass_rate"]
    assert pr.baseline_n == 0
    assert pr.status == regr.STATUS_INSUFFICIENT_BASELINE


# ---------------------------------------------------------------- 3. 基线随新 gate-pass run 增长

async def test_baseline_grows_with_new_gate_pass_runs(db_session):
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-growing")
    times = _times(8)

    # 只有 2 个基线样本时——样本不足。三率同值,避免 held_out 维度的
    # None 语义干扰这条用例要看的"基线随时间增长"这件事。
    for i in range(2):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=0.9,
                        held_out_pass_rate=0.9, started_at=times[i])
    candidate = await _make_run(db_session, suite, run_key="candidate-early",
                                gate_passed=True, pass_rate=0.9,
                                held_out_pass_rate=0.9, started_at=times[2])
    early_verdict = await regr.detect_regression(
        db_session, suite_key="suite-growing", tenant_id=TENANT,
        candidate_run_id=candidate.id)
    assert early_verdict.metrics["pass_rate"].baseline_n == 2
    assert early_verdict.status == regr.STATUS_INSUFFICIENT_BASELINE

    # 追加更多 gate 通过的 run，基线样本数应随之增长——注意
    # "candidate-early" 本身已经落库成一条 gate_passed=True 的 run，
    # 它自然会成为后续判定的历史基线的一部分（这正是"基线随时间自然
    # 累积"的题中之义,不是需要规避的重复计数)：此时基线 = base-0,1
    # + candidate-early + base-2,3,4,5 = 7 条。
    for i in range(2, 6):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=0.9,
                        held_out_pass_rate=0.9, started_at=times[i])
    later_candidate = await _make_run(
        db_session, suite, run_key="candidate-later", gate_passed=True,
        pass_rate=0.9, held_out_pass_rate=0.9, started_at=times[7])
    later_verdict = await regr.detect_regression(
        db_session, suite_key="suite-growing", tenant_id=TENANT,
        candidate_run_id=later_candidate.id)

    assert later_verdict.metrics["pass_rate"].baseline_n == 7
    assert later_verdict.metrics["pass_rate"].baseline_n > \
        early_verdict.metrics["pass_rate"].baseline_n
    assert later_verdict.status == regr.STATUS_NO_REGRESSION


# ---------------------------------------------------------------- candidate_scores 路径 / 输入校验

async def test_candidate_scores_path_does_not_require_a_persisted_run(
        db_session):
    await _make_case(db_session)
    suite = await _make_suite(db_session, "suite-scores-path")
    times = _times(6)
    for i, t in enumerate(times[:-1]):
        await _make_run(db_session, suite, run_key=f"base-{i}",
                        gate_passed=True, pass_rate=0.9, started_at=t)

    verdict = await regr.detect_regression(
        db_session, suite_key="suite-scores-path", tenant_id=TENANT,
        candidate_scores={"pass_rate": 0.2, "visible_pass_rate": None,
                          "held_out_pass_rate": None})
    assert verdict.run_id is None
    assert verdict.metrics["pass_rate"].status == regr.STATUS_REGRESSED
    assert verdict.metrics["visible_pass_rate"].status == \
        regr.STATUS_INSUFFICIENT_BASELINE


async def test_detect_regression_requires_exactly_one_candidate_input(
        db_session):
    await _make_case(db_session)
    await _make_suite(db_session, "suite-bad-input")

    with pytest.raises(regr.RegressionInputError):
        await regr.detect_regression(
            db_session, suite_key="suite-bad-input", tenant_id=TENANT)

    with pytest.raises(regr.RegressionInputError):
        await regr.detect_regression(
            db_session, suite_key="suite-bad-input", tenant_id=TENANT,
            candidate_run_id="some-id", candidate_scores={"pass_rate": 0.9})


async def test_detect_regression_rejects_run_from_other_suite(db_session):
    await _make_case(db_session, case_key="case-a")
    await _make_case(db_session, case_key="case-b")
    suite_a = await _make_suite(db_session, "suite-a", case_key="case-a")
    await _make_suite(db_session, "suite-b", case_key="case-b")
    run = await _make_run(db_session, suite_a, run_key="run-a",
                          gate_passed=True, pass_rate=0.9)

    with pytest.raises(regr.RegressionNotFoundError):
        await regr.detect_regression(
            db_session, suite_key="suite-b", tenant_id=TENANT,
            candidate_run_id=run.id)


# ================================================================== API 端点

async def _make_admin(client, db_session, email="regr-admin@x.com"):
    from thor.domain.models import User

    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "regr-desk"})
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


async def _api_create_suite(client, headers, suite_key, case_refs):
    r = await client.post("/v1/eval/suites", headers=headers, json={
        "suite_key": suite_key, "domain": "commerce",
        "description": "regression api test suite", "case_refs": case_refs})
    assert r.status_code == 201, r.text
    return r.json()


async def test_regression_endpoint_requires_auth(client):
    r = await client.get("/v1/eval/suites/whatever/regression")
    assert r.status_code == 401


async def test_regression_endpoint_rejects_non_platform_admin(client):
    h = await _register(client, "regr-regular@x.com", "regr-regular-tenant")
    r = await client.get("/v1/eval/suites/whatever/regression", headers=h)
    assert r.status_code == 403


async def test_regression_endpoint_404_when_suite_missing(client, db_session):
    h = await _make_admin(client, db_session)
    r = await client.get("/v1/eval/suites/no-such-suite/regression",
                         headers=h)
    assert r.status_code == 404


async def test_regression_endpoint_404_when_no_runs_yet(client, db_session):
    h = await _make_admin(client, db_session, "regr-admin-2@x.com")
    await _api_create_case(client, h, "case-api-1")
    await _api_create_suite(client, h, "suite-api-norun",
                            [{"case_key": "case-api-1", "version": 1}])
    r = await client.get("/v1/eval/suites/suite-api-norun/regression",
                         headers=h)
    assert r.status_code == 404


async def test_regression_endpoint_returns_verdict_shape_for_latest_run(
        client, db_session):
    h = await _make_admin(client, db_session, "regr-admin-3@x.com")
    await _api_create_case(client, h, "case-api-2")
    await _api_create_suite(client, h, "suite-api-shape",
                            [{"case_key": "case-api-2", "version": 1}])
    run = await client.post("/v1/eval/suites/suite-api-shape/runs",
                            headers=h, json={"trigger": "manual"})
    assert run.status_code == 201, run.text

    r = await client.get("/v1/eval/suites/suite-api-shape/regression",
                         headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["suite_key"] == "suite-api-shape"
    assert body["run_id"] == run.json()["id"]
    assert body["status"] in {regr.STATUS_REGRESSED, regr.STATUS_NO_REGRESSION,
                              regr.STATUS_INSUFFICIENT_BASELINE}
    # 只有 1 个（自己）gate-passed run，且候选自身被排除出基线 —— 必然样本不足。
    assert body["status"] == regr.STATUS_INSUFFICIENT_BASELINE
    for metric in ("pass_rate", "visible_pass_rate", "held_out_pass_rate"):
        assert metric in body["metrics"]
        assert body["metrics"][metric]["status"] in regr.VALID_STATUSES


async def test_regression_endpoint_accepts_tuning_query_params(
        client, db_session):
    h = await _make_admin(client, db_session, "regr-admin-4@x.com")
    await _api_create_case(client, h, "case-api-3")
    await _api_create_suite(client, h, "suite-api-tuning",
                            [{"case_key": "case-api-3", "version": 1}])
    run = await client.post("/v1/eval/suites/suite-api-tuning/runs",
                            headers=h, json={"trigger": "manual"})
    assert run.status_code == 201, run.text

    # min_baseline_samples 端点下限是 2（``Query(..., ge=2)``）——用最小
    # 合法值验证参数确实被传递生效且响应体透传了实际生效的参数值。
    r = await client.get(
        "/v1/eval/suites/suite-api-tuning/regression", headers=h,
        params={"min_baseline_samples": 2, "k": 3.0})
    assert r.status_code == 200, r.text
    assert r.json()["min_baseline_samples"] == 2
    assert r.json()["k"] == 3.0

    # 越界值必须被 Pydantic/FastAPI 层拒成 422，不静默 clamp。
    bad = await client.get(
        "/v1/eval/suites/suite-api-tuning/regression", headers=h,
        params={"min_baseline_samples": 1})
    assert bad.status_code == 422, bad.text
