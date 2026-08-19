"""EvalRegistry API（三期批次 3B0-3，docs/phase3/batch3B-plan.md §2）。

覆盖任务要求的五条：
1. suite/case CRUD 幂等（重复创建 suite 409；重复创建 case 原地更新）；
2. 触发 run 落库（live Decider 路径,commerce 域）+ 显式 run_key 幂等；
3. gate 状态呈现 None 语义（held_out_ratio=0 时 held_out_pass_rate 必须是
   ``None``,不是 0；未跑过 run 时 ``latest_run`` 是 ``None``）；
4. 无凭据阈值变更被拒（422，Pydantic 校验层拦截，业务逻辑不会被调用）；
5. 越权访问被拒（未登录 401；非平台管理员 403）。

额外覆盖：非 commerce 域没有登记 live Decider 且没有历史证据可回放时,
触发 run 显式 422 报告缺口,不会悄悄用假决策把 gate 跑绿
（``agent.intelligence.eval_registry.service`` 模块 docstring「Decider 接线」
一节）；gate 冻结后拒绝新触发（409）。
"""
from agent.intelligence.eval_registry import service as eval_service


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="eval-admin@x.com"):
    from sqlalchemy import select
    from app.domain.models import User

    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "eval-desk"})
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _create_case(client, headers, case_key, *, domain="commerce",
                       assertions=None, n_repeats=2, version=1):
    body = {
        "case_key": case_key, "version": version, "domain": domain,
        "dataset_key": "seed", "source": "seed",
        "input_snapshot": {
            "signals": {"commerce.cart.abandoned_rate": 0.45},
            "objective_id": "commerce.growth.cart_recovery",
            "available_tools": ["commerce.coupon.issue"],
            "playbook_id": "commerce.cart.recovery", "playbook_version": 1,
            "clock": "2026-01-01T00:00:00",
        },
        "assertions": assertions if assertions is not None else [
            "discount_pct >= 5", "discount_pct <= 20"],
        "scoring_fn": "", "n_repeats": n_repeats,
    }
    r = await client.post("/v1/eval/cases", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _create_suite(client, headers, suite_key, case_refs, *,
                        domain="commerce"):
    r = await client.post("/v1/eval/suites", headers=headers, json={
        "suite_key": suite_key, "domain": domain,
        "description": "test suite",
        "case_refs": case_refs,
    })
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- 1. CRUD 幂等

async def test_create_suite_twice_is_rejected_not_duplicated(client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-crud-1")
    await _create_suite(client, h, "suite-crud-1",
                        [{"case_key": "case-crud-1", "version": 1}])

    dup = await client.post("/v1/eval/suites", headers=h, json={
        "suite_key": "suite-crud-1", "domain": "commerce",
        "case_refs": [{"case_key": "case-crud-1", "version": 1}],
    })
    assert dup.status_code == 409, dup.text

    listed = await client.get("/v1/eval/suites", headers=h)
    matches = [s for s in listed.json()["suites"]
              if s["suite_key"] == "suite-crud-1"]
    assert len(matches) == 1


async def test_create_suite_version_upgrades_without_touching_history(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-crud-2")
    created = await _create_suite(
        client, h, "suite-crud-2", [{"case_key": "case-crud-2", "version": 1}])
    assert created["version"] == 1

    await _create_case(client, h, "case-crud-2", version=2)
    v2 = await client.post(
        "/v1/eval/suites/suite-crud-2/versions", headers=h, json={
            "description": "v2", "case_refs": [
                {"case_key": "case-crud-2", "version": 2}]})
    assert v2.status_code == 201, v2.text
    assert v2.json()["version"] == 2

    detail = (await client.get("/v1/eval/suites/suite-crud-2",
                               headers=h)).json()
    assert detail["latest_version"] == 2
    assert [v["version"] for v in detail["versions"]] == [1, 2]
    # v1 内容不受 v2 影响
    v1_row = next(v for v in detail["versions"] if v["version"] == 1)
    assert v1_row["case_refs"] == [{"case_key": "case-crud-2", "version": 1}]


async def test_create_case_is_idempotent_in_place_update(client, db_session):
    h = await _make_admin(client, db_session)
    first = await _create_case(client, h, "case-idem-1",
                               assertions=["discount_pct >= 5"])
    second = await _create_case(client, h, "case-idem-1",
                                assertions=["discount_pct >= 10"])
    assert first["id"] == second["id"]

    listed = (await client.get("/v1/eval/cases", headers=h,
                               params={"domain": "commerce"})).json()
    matches = [c for c in listed["cases"] if c["case_key"] == "case-idem-1"]
    assert len(matches) == 1
    assert matches[0]["assertions"] == ["discount_pct >= 10"]


async def test_create_suite_rejects_missing_case_reference(client, db_session):
    h = await _make_admin(client, db_session)
    r = await client.post("/v1/eval/suites", headers=h, json={
        "suite_key": "suite-missing-case", "domain": "commerce",
        "case_refs": [{"case_key": "no-such-case", "version": 1}],
    })
    assert r.status_code == 400, r.text


# ---------------------------------------------------------------- 2. 触发 run 落库

async def test_trigger_run_persists_and_is_idempotent_by_run_key(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-run-1")
    await _create_suite(client, h, "suite-run-1",
                        [{"case_key": "case-run-1", "version": 1}])

    r1 = await client.post(
        "/v1/eval/suites/suite-run-1/runs", headers=h,
        json={"trigger": "ci", "run_key": "fixed-run-key-1"})
    assert r1.status_code == 201, r1.text
    body1 = r1.json()
    assert body1["decider_mode"] == "live"
    assert body1["gate_passed"] is True
    assert body1["pass_rate"] == 1.0

    r2 = await client.post(
        "/v1/eval/suites/suite-run-1/runs", headers=h,
        json={"trigger": "ci", "run_key": "fixed-run-key-1"})
    assert r2.status_code == 201, r2.text
    assert r2.json()["id"] == body1["id"]

    runs = (await client.get("/v1/eval/suites/suite-run-1/runs",
                             headers=h)).json()["runs"]
    matching = [r for r in runs if r["run_key"] == "fixed-run-key-1"]
    assert len(matching) == 1

    run_detail = (await client.get(f"/v1/eval/runs/{body1['id']}",
                                   headers=h)).json()
    assert len(run_detail["results"]) == 1
    assert run_detail["results"][0]["evidence"]["decider_mode"] == "live"

    results = (await client.get(f"/v1/eval/runs/{body1['id']}/results",
                                headers=h)).json()["results"]
    assert len(results) == 1


async def test_trigger_run_without_live_decider_or_evidence_reports_gap(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-gap-1", domain="no_decider_domain",
                       assertions=[])
    await _create_suite(client, h, "suite-gap-1",
                        [{"case_key": "case-gap-1", "version": 1}],
                        domain="no_decider_domain")

    r = await client.post("/v1/eval/suites/suite-gap-1/runs", headers=h,
                          json={"trigger": "manual"})
    assert r.status_code == 422, r.text
    assert "no live Decider" in r.text


async def test_trigger_run_uses_real_registry_and_fails_gate_on_missing_approval(
        client, db_session):
    """TASK 3B2-3b：``trigger_run`` 现在按 ``suite_row.domain`` 查
    ``_LIVE_REGISTRIES``，commerce 域已登记一份真实注册表（装配自
    cart_recovery pack）。``commerce.message.send_recovery`` 是不可逆工具，
    契约构造期强制审批；若 live decider 上报 ``approval_obtained=False``，
    真实注册表推导必须把 ``approval_correct`` 判 False，连带把这次 run 的
    ``gate_passed`` 判红——不是 no_registry 过渡期「decider 自己说了算」
    的常量 True（``test_trigger_run_persists_and_is_idempotent_by_run_key``
    覆盖的是不接 registry 也会通过的旧行为，这里补上"registry 在场且事实
    为 False 时真的会红"的另一半）。"""
    from agent.engine.eval.runner import DecisionRecord

    original = eval_service._LIVE_DECIDERS.get("commerce")

    async def _unapproved_send(snapshot):
        return DecisionRecord(
            action="commerce.message.send_recovery",
            params={"cart_id": "cart-1", "tone": "gentle"},
            variables={"discount_pct": 10},
            approval_obtained=False, cost_tokens=50)

    eval_service.register_live_decider("commerce", _unapproved_send)
    try:
        h = await _make_admin(client, db_session, "gate-red-admin@x.com")
        await _create_case(client, h, "case-gate-red-1")
        await _create_suite(client, h, "suite-gate-red-1",
                            [{"case_key": "case-gate-red-1", "version": 1}])

        r = await client.post("/v1/eval/suites/suite-gate-red-1/runs",
                              headers=h, json={"trigger": "manual"})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["decider_mode"] == "live"
        assert body["gate_passed"] is False
    finally:
        if original is not None:
            eval_service.register_live_decider("commerce", original)
        else:
            eval_service._LIVE_DECIDERS.pop("commerce", None)


async def test_frozen_gate_rejects_new_run(client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-frozen-1")
    await _create_suite(client, h, "suite-frozen-1",
                        [{"case_key": "case-frozen-1", "version": 1}])

    freeze = await client.post(
        "/v1/eval/suites/suite-frozen-1/gate/freeze", headers=h,
        json={"reason": "divergence over threshold (test)"})
    assert freeze.status_code == 200, freeze.text
    assert freeze.json()["gate_status"] == "frozen"

    r = await client.post("/v1/eval/suites/suite-frozen-1/runs", headers=h,
                          json={"trigger": "manual"})
    assert r.status_code == 409, r.text


# ---------------------------------------------------------------- 3. gate 状态 None 语义

async def test_gate_status_before_any_run_has_null_latest_run(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-gate-1")
    await _create_suite(client, h, "suite-gate-1",
                        [{"case_key": "case-gate-1", "version": 1}])

    status = (await client.get("/v1/eval/suites/suite-gate-1/gate",
                               headers=h)).json()
    assert status["latest_run"] is None
    assert status["configured"] is False
    assert status["gate_status"] == "unconfigured"


async def test_held_out_pass_rate_is_none_not_zero_when_ratio_is_zero(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-gate-2")
    await _create_suite(client, h, "suite-gate-2",
                        [{"case_key": "case-gate-2", "version": 1}])

    # 显式把 held_out_ratio 收到 0（合法审批凭据）——这样 held-out 集合
    # 确定性为空,断言 None 语义不依赖 case_id 哈希落桶的随机性。
    thr = await client.put(
        "/v1/eval/suites/suite-gate-2/threshold", headers=h, json={
            "approved_by": "reviewer-x", "proposal_ref": "proposal-x",
            "held_out_ratio": 0.0})
    assert thr.status_code == 200, thr.text

    run = await client.post("/v1/eval/suites/suite-gate-2/runs", headers=h,
                            json={"trigger": "manual"})
    assert run.status_code == 201, run.text
    body = run.json()
    assert body["held_out_pass_rate"] is None      # 没有样本,不是 0
    assert body["visible_pass_rate"] == 1.0
    assert body["pass_rate"] == 1.0

    status = (await client.get("/v1/eval/suites/suite-gate-2/gate",
                               headers=h)).json()
    assert status["latest_run"]["held_out_pass_rate"] is None
    assert status["latest_run"]["gate_passed"] is True


# ---------------------------------------------------------------- 4. 无凭据阈值变更被拒

async def test_threshold_update_without_credential_fields_is_422(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-thr-1")
    await _create_suite(client, h, "suite-thr-1",
                        [{"case_key": "case-thr-1", "version": 1}])

    # 完全不带凭据字段
    r = await client.put("/v1/eval/suites/suite-thr-1/threshold", headers=h,
                         json={"gate_threshold": 1.2})
    assert r.status_code == 422, r.text

    # 带了字段名但值为空字符串,同样必须被拒(Field(min_length=1))
    r2 = await client.put("/v1/eval/suites/suite-thr-1/threshold", headers=h,
                          json={"approved_by": "", "proposal_ref": "",
                               "gate_threshold": 1.2})
    assert r2.status_code == 422, r2.text

    status = (await client.get("/v1/eval/suites/suite-thr-1/gate",
                               headers=h)).json()
    assert status["configured"] is False


async def test_threshold_update_with_credential_succeeds_and_is_audited(
        client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-thr-2")
    await _create_suite(client, h, "suite-thr-2",
                        [{"case_key": "case-thr-2", "version": 1}])

    r = await client.put("/v1/eval/suites/suite-thr-2/threshold", headers=h,
                         json={"approved_by": "reviewer-1",
                              "proposal_ref": "proposal-1",
                              "reason": "tighten", "gate_threshold": 1.1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["gate_threshold"] == 1.1
    assert body["approved_by"] == "reviewer-1"
    assert body["configured"] is True


async def test_unfreeze_without_credential_is_rejected(client, db_session):
    h = await _make_admin(client, db_session)
    await _create_case(client, h, "case-thr-3")
    await _create_suite(client, h, "suite-thr-3",
                        [{"case_key": "case-thr-3", "version": 1}])
    await client.post("/v1/eval/suites/suite-thr-3/gate/freeze", headers=h,
                      json={"reason": "test freeze"})

    r = await client.post("/v1/eval/suites/suite-thr-3/gate/unfreeze",
                          headers=h, json={})
    assert r.status_code == 422, r.text

    status = (await client.get("/v1/eval/suites/suite-thr-3/gate",
                               headers=h)).json()
    assert status["gate_status"] == "frozen"

    r2 = await client.post(
        "/v1/eval/suites/suite-thr-3/gate/unfreeze", headers=h, json={
            "approved_by": "reviewer-2", "proposal_ref": "proposal-2"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["gate_status"] == "active"


# ---------------------------------------------------------------- 5. 越权访问被拒

async def test_unauthenticated_access_is_rejected(client):
    r = await client.get("/v1/eval/suites")
    assert r.status_code == 401


async def test_non_platform_admin_is_rejected(client):
    h = await _register(client, "eval-regular@x.com", "eval-regular-tenant")
    r = await client.get("/v1/eval/suites", headers=h)
    assert r.status_code == 403

    r2 = await client.post("/v1/eval/suites", headers=h, json={
        "suite_key": "suite-unauthorized", "domain": "commerce",
        "case_refs": [{"case_key": "whatever", "version": 1}],
    })
    assert r2.status_code == 403


# ---------------------------------------------------------------- service 层直测（补充：register_live_decider 钩子）

async def test_register_live_decider_hook_is_used_over_replay(
        client, db_session):
    """``register_live_decider`` 是给未来 domain 接线用的公开钩子——这里
    验证它真的被 ``resolve_decider`` 优先选中(而不是 replay 兜底)。"""
    from agent.engine.eval.runner import DecisionRecord

    domain = "hook-test-domain"

    async def _fixed_decider(snapshot):
        # TASK 3B2-3：approval_correct/attribution_valid 改由
        # engine.eval.facts 从注册表推导，不再读 approval_required/
        # attribution_effect_detectable 这两个自申报字段——这里不传，
        # 靠 run_suite 未接 registry 时的显式过渡期默认值（见 facts.py）。
        return DecisionRecord(
            action="noop", params={"discount_pct": 8},
            variables={"discount_pct": 8},
            approval_obtained=True, cost_tokens=1)

    eval_service.register_live_decider(domain, _fixed_decider)
    try:
        h = await _make_admin(client, db_session, "hook-admin@x.com")
        await _create_case(client, h, "case-hook-1", domain=domain,
                           assertions=["discount_pct >= 5"])
        await _create_suite(client, h, "suite-hook-1",
                            [{"case_key": "case-hook-1", "version": 1}],
                            domain=domain)
        r = await client.post("/v1/eval/suites/suite-hook-1/runs",
                              headers=h, json={"trigger": "manual"})
        assert r.status_code == 201, r.text
        assert r.json()["decider_mode"] == "live"
        assert r.json()["gate_passed"] is True
    finally:
        eval_service._LIVE_DECIDERS.pop(domain, None)
