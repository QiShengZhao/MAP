"""标注任务 API（三期批次 3B5-1，docs/phase3/batch3B-plan.md §7）。

覆盖任务要求的六条：
1. 状态机全迁移（pending -> claimed -> submitted；claimed -> expired）；
2. 并发领取仅一人得（两次领取第二次 409）；
3. 非领取人提交被拒（403）；
4. 提交落 EvalResult 幂等（复用 eval_registry_repo.persist_result 的
   (run_id, case_id) 唯一约束——两个标注任务指向同一 (run_id, case_id) 时
   落成同一行，不是两行）；
5. 鉴权 401/403；
6. 载荷类型校验（score/label/preference_pair 各自的形状错误 422）。
"""
from sqlalchemy import select

# 顶层显式导入——保证 Base.metadata 在 conftest.db_engine 的
# ``create_all`` 跑之前已经收到 annotation_tasks 表定义（这个测试文件
# 单独运行时,thor.platform.main/routes_annotation 要到 client fixture 内部才会被
# import,晚于 create_all；与 test_reward_registry.py 顶部直接
# import reward_models 同一原因/同一写法）。
from thor.domain.annotation_models import AnnotationTask  # noqa: F401
from thor.domain.eval_models import EvalRegistryResult


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email):
    from thor.domain.models import User

    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": f"tenant-{email}"})
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _create_case_and_run(client, headers, key):
    """建一个能真的跑通的 commerce case + suite + run，拿到 run_id/case_id
    给标注任务当待标对象引用（score/label 任务的构造期校验要求这两者在
    eval_registry_* 里真实存在）。"""
    case_body = {
        "case_key": f"case-{key}", "version": 1, "domain": "commerce",
        "dataset_key": "seed", "source": "seed",
        "input_snapshot": {
            "signals": {"commerce.cart.abandoned_rate": 0.45},
            "objective_id": "commerce.growth.cart_recovery",
            "available_tools": ["commerce.coupon.issue"],
            "playbook_id": "commerce.cart.recovery", "playbook_version": 1,
            "clock": "2026-01-01T00:00:00",
        },
        "assertions": ["discount_pct >= 5", "discount_pct <= 20"],
        "scoring_fn": "", "n_repeats": 1,
    }
    case = (await client.post("/v1/eval/cases", headers=headers,
                              json=case_body)).json()
    suite = (await client.post("/v1/eval/suites", headers=headers, json={
        "suite_key": f"suite-{key}", "domain": "commerce",
        "description": "annotation test suite",
        "case_refs": [{"case_key": case["case_key"], "version": 1}],
    })).json()
    run = (await client.post(
        f"/v1/eval/suites/{suite['suite_key']}/runs", headers=headers,
        json={"trigger": "manual"})).json()
    return run["id"], case["id"]


async def _create_task(client, headers, *, task_type="score", run_id=None,
                       case_id=None, decision_id=None):
    body = {"task_type": task_type, "run_id": run_id, "case_id": case_id,
           "decision_id": decision_id}
    r = await client.post("/v1/annotation/tasks", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- 1. 状态机全迁移

async def test_state_machine_pending_to_claimed_to_submitted(
        client, db_session):
    h = await _make_admin(client, db_session, "anno-sm-1@x.com")
    run_id, case_id = await _create_case_and_run(client, h, "sm-1")
    task = await _create_task(client, h, run_id=run_id, case_id=case_id)
    assert task["status"] == "pending"

    claim = await client.post(f"/v1/annotation/tasks/{task['id']}/claim",
                              headers=h)
    assert claim.status_code == 200, claim.text
    assert claim.json()["status"] == "claimed"
    assert claim.json()["claimed_at"] is not None

    submit = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"soft_score": 0.9, "passed": True}})
    assert submit.status_code == 200, submit.text
    body = submit.json()
    assert body["status"] == "submitted"
    assert body["submitted_by"]
    assert body["eval_result"] is not None
    assert body["eval_result"]["soft_score"] == 0.9
    assert body["eval_result"]["passed"] is True


async def test_state_machine_claimed_to_expired_via_reclaim(
        client, db_session):
    h = await _make_admin(client, db_session, "anno-sm-2@x.com")
    run_id, case_id = await _create_case_and_run(client, h, "sm-2")
    task = await _create_task(client, h, run_id=run_id, case_id=case_id)
    await client.post(f"/v1/annotation/tasks/{task['id']}/claim", headers=h)

    # stale_after_seconds=0：claimed_at 刚落库即视为超时,立即可回收。
    reclaim = await client.post("/v1/annotation/tasks/reclaim-expired",
                                headers=h, json={"stale_after_seconds": 0})
    assert reclaim.status_code == 200, reclaim.text
    body = reclaim.json()
    assert body["count"] == 1
    assert body["expired"][0]["id"] == task["id"]
    assert body["expired"][0]["status"] == "expired"

    detail = (await client.get(f"/v1/annotation/tasks/{task['id']}",
                               headers=h)).json()
    assert detail["status"] == "expired"
    assert detail["expired_at"] is not None

    # 过期任务不能再提交（不是从 claimed 状态转移）。
    submit = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"soft_score": 0.5, "passed": True}})
    assert submit.status_code == 409, submit.text


async def test_reclaim_does_not_touch_fresh_claims(client, db_session):
    h = await _make_admin(client, db_session, "anno-sm-3@x.com")
    run_id, case_id = await _create_case_and_run(client, h, "sm-3")
    task = await _create_task(client, h, run_id=run_id, case_id=case_id)
    await client.post(f"/v1/annotation/tasks/{task['id']}/claim", headers=h)

    # 默认 TTL 是 1 小时,不传 stale_after_seconds 时刚领取的任务不该被扫入。
    reclaim = await client.post("/v1/annotation/tasks/reclaim-expired",
                                headers=h, json={})
    assert reclaim.status_code == 200, reclaim.text
    assert reclaim.json()["count"] == 0

    detail = (await client.get(f"/v1/annotation/tasks/{task['id']}",
                               headers=h)).json()
    assert detail["status"] == "claimed"


# ---------------------------------------------------------------- 2. 并发领取仅一人得

async def test_second_claim_is_rejected_with_409(client, db_session):
    h1 = await _make_admin(client, db_session, "anno-claim-1@x.com")
    h2 = await _make_admin(client, db_session, "anno-claim-2@x.com")
    run_id, case_id = await _create_case_and_run(client, h1, "claim-1")
    task = await _create_task(client, h1, run_id=run_id, case_id=case_id)

    first = await client.post(f"/v1/annotation/tasks/{task['id']}/claim",
                              headers=h1)
    assert first.status_code == 200, first.text

    second = await client.post(f"/v1/annotation/tasks/{task['id']}/claim",
                               headers=h2)
    assert second.status_code == 409, second.text

    detail = (await client.get(f"/v1/annotation/tasks/{task['id']}",
                               headers=h1)).json()
    assert detail["status"] == "claimed"
    # claimed_by 是第一个成功领取的人,不是第二个请求的发起者。
    assert detail["claimed_by"] != ""


async def test_claim_missing_task_is_404(client, db_session):
    h = await _make_admin(client, db_session, "anno-claim-404@x.com")
    r = await client.post("/v1/annotation/tasks/does-not-exist/claim",
                          headers=h)
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------- 3. 非领取人提交被拒

async def test_non_claimant_submit_is_forbidden(client, db_session):
    h1 = await _make_admin(client, db_session, "anno-forbid-1@x.com")
    h2 = await _make_admin(client, db_session, "anno-forbid-2@x.com")
    run_id, case_id = await _create_case_and_run(client, h1, "forbid-1")
    task = await _create_task(client, h1, run_id=run_id, case_id=case_id)

    await client.post(f"/v1/annotation/tasks/{task['id']}/claim", headers=h1)

    r = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h2,
        json={"payload": {"soft_score": 0.5, "passed": True}})
    assert r.status_code == 403, r.text

    detail = (await client.get(f"/v1/annotation/tasks/{task['id']}",
                               headers=h1)).json()
    assert detail["status"] == "claimed"


async def test_submit_before_claim_is_rejected(client, db_session):
    h = await _make_admin(client, db_session, "anno-preclaim@x.com")
    run_id, case_id = await _create_case_and_run(client, h, "preclaim")
    task = await _create_task(client, h, run_id=run_id, case_id=case_id)

    r = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"soft_score": 0.5, "passed": True}})
    assert r.status_code == 409, r.text


# ---------------------------------------------------------------- 4. 提交落 EvalResult 幂等

async def test_submissions_to_same_run_case_persist_one_result_row(
        client, db_session):
    h1 = await _make_admin(client, db_session, "anno-idem-1@x.com")
    h2 = await _make_admin(client, db_session, "anno-idem-2@x.com")
    run_id, case_id = await _create_case_and_run(client, h1, "idem-1")

    task_a = await _create_task(client, h1, run_id=run_id, case_id=case_id)
    claim_a = await client.post(f"/v1/annotation/tasks/{task_a['id']}/claim",
                                headers=h1)
    submit_a = await client.post(
        f"/v1/annotation/tasks/{task_a['id']}/submit", headers=h1,
        json={"payload": {"soft_score": 0.4, "passed": False}})
    assert claim_a.status_code == 200 and submit_a.status_code == 200

    task_b = await _create_task(client, h1, run_id=run_id, case_id=case_id)
    claim_b = await client.post(f"/v1/annotation/tasks/{task_b['id']}/claim",
                                headers=h2)
    submit_b = await client.post(
        f"/v1/annotation/tasks/{task_b['id']}/submit", headers=h2,
        json={"payload": {"soft_score": 0.85, "passed": True}})
    assert claim_b.status_code == 200 and submit_b.status_code == 200

    result_id_a = submit_a.json()["eval_result"]["id"]
    result_id_b = submit_b.json()["eval_result"]["id"]
    assert result_id_a == result_id_b     # 同一 (run_id, case_id) 原地更新

    rows = (await db_session.scalars(select(EvalRegistryResult).where(
        EvalRegistryResult.run_id == run_id,
        EvalRegistryResult.case_id == case_id))).all()
    assert len(rows) == 1
    # 后一次提交的值是最终落库值——幂等更新,不是并存两行取平均之类。
    assert rows[0].soft_score == 0.85
    assert rows[0].passed is True
    assert rows[0].evidence["annotation_task_id"] == task_b["id"]


# ---------------------------------------------------------------- 5. 鉴权 401/403

async def test_unauthenticated_access_is_rejected(client):
    r = await client.get("/v1/annotation/tasks")
    assert r.status_code == 401


async def test_non_platform_admin_is_rejected(client):
    h = await _register(client, "anno-regular@x.com", "anno-regular-tenant")
    r = await client.get("/v1/annotation/tasks", headers=h)
    assert r.status_code == 403

    r2 = await client.post("/v1/annotation/tasks", headers=h, json={
        "task_type": "score", "decision_id": "dec-1"})
    assert r2.status_code == 403


# ---------------------------------------------------------------- 6. 载荷类型校验

async def test_score_payload_requires_numeric_soft_score_in_range(
        client, db_session):
    h = await _make_admin(client, db_session, "anno-payload-1@x.com")
    run_id, case_id = await _create_case_and_run(client, h, "payload-1")
    task = await _create_task(client, h, run_id=run_id, case_id=case_id)
    await client.post(f"/v1/annotation/tasks/{task['id']}/claim", headers=h)

    r = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"soft_score": 1.5, "passed": True}})
    assert r.status_code == 422, r.text

    r2 = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"passed": True}})   # 缺 soft_score
    assert r2.status_code == 422, r2.text


async def test_label_payload_requires_non_empty_label_and_bool_passed(
        client, db_session):
    h = await _make_admin(client, db_session, "anno-payload-2@x.com")
    run_id, case_id = await _create_case_and_run(client, h, "payload-2")
    task = await _create_task(client, h, task_type="label", run_id=run_id,
                              case_id=case_id)
    await client.post(f"/v1/annotation/tasks/{task['id']}/claim", headers=h)

    r = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"label": "", "passed": True}})
    assert r.status_code == 422, r.text

    r2 = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"label": "good", "passed": "yes"}})   # passed 非 bool
    assert r2.status_code == 422, r2.text

    ok = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"label": "good", "passed": True}})
    assert ok.status_code == 200, ok.text
    assert ok.json()["eval_result"]["evidence"]["label"] == "good"


async def test_preference_pair_payload_requires_chosen_and_rejected(
        client, db_session):
    h = await _make_admin(client, db_session, "anno-payload-3@x.com")
    task = await _create_task(client, h, task_type="preference_pair",
                              decision_id="decision-x")
    await client.post(f"/v1/annotation/tasks/{task['id']}/claim", headers=h)

    r = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"chosen": "decision-a"}})   # 缺 rejected
    assert r.status_code == 422, r.text

    ok = await client.post(
        f"/v1/annotation/tasks/{task['id']}/submit", headers=h,
        json={"payload": {"chosen": "decision-a", "rejected": "decision-b"}})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["status"] == "submitted"
    assert body["eval_result"] is None    # preference_pair 不落 EvalResult
    assert body["submission_payload"]["chosen"] == "decision-a"


async def test_create_task_rejects_unknown_task_type(client, db_session):
    h = await _make_admin(client, db_session, "anno-badtype@x.com")
    r = await client.post("/v1/annotation/tasks", headers=h, json={
        "task_type": "not-a-real-type", "decision_id": "dec-1"})
    assert r.status_code == 422, r.text


async def test_create_task_rejects_score_without_run_and_case(
        client, db_session):
    h = await _make_admin(client, db_session, "anno-badref@x.com")
    r = await client.post("/v1/annotation/tasks", headers=h, json={
        "task_type": "score", "decision_id": "dec-only"})
    assert r.status_code == 422, r.text
