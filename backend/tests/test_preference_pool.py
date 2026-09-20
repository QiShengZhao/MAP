"""Preference Pool 两条入池通路（三期批次 3B5-3，docs/phase3/batch3B-plan.md
§7）。

覆盖交付物 #4 要求的四条：
1. 两通路幂等（``ingest_rejection``/``ingest_annotation_pair`` 重复调用
   落回同一行，不新增）；
2. rejected-only 合法 / chosen-only 非法（``validate_pair_shape`` 的形状
   规则，以及两条 ingest 函数各自对"该通路不该产出的形状"的拒绝）；
3. §34 治理字段（``consent_scope``/``source``/``tenant_id``）落值正确，
   含 ``ingest_annotation_pair`` 默认继承 ``AnnotationTask.consent_scope``
   与显式覆盖两种路径；
4. 载荷映射正确（``EvalRegistryCase``/直接参数 → rejected 侧；
   ``AnnotationTask.submission_payload`` → chosen/rejected 两侧，含 extras
   合并进两侧快照）。

两条通路都从各自真实上游产出物摄入（``capture.capture_rejection_case``/
``annotation_repo`` 的 create→claim→submit 全流程），不是绕过上游直接拼
``EvalRegistryCase``/``AnnotationTask`` 行——这样才是真的在测"从上游形态
生成记录"，而不是测一个脱离上游契约的假想输入。
"""
import pytest
from sqlalchemy import func, select

# 顶层显式导入——保证 Base.metadata 在 conftest.db_engine 的 create_all
# 跑之前已经收到 preference_pairs/eval_registry_*/annotation_tasks 三张表
# 定义，与 test_reward_registry.py/test_annotation_api.py 同一写法。
from thor.domain.annotation_models import AnnotationTask  # noqa: F401
from thor.domain.eval_models import EvalRegistryCase  # noqa: F401
from thor.domain.preference_models import (PreferencePair, PreferencePairError,
                                          validate_pair_shape)
from thor.governance import annotation_repo
from thor.intelligence.eval_registry.capture import capture_rejection_case
from thor.intelligence.preference.ingest import (annotation_pair_key,
                                                ingest_annotation_pair,
                                                ingest_rejection,
                                                rejection_pair_key)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-preference-pool"


async def _submitted_preference_pair_task(
        session, *, chosen: str, rejected: str, consent_scope: str = "none",
        notes: str = "") -> AnnotationTask:
    """走完整的 3B5-1 create -> claim -> submit 流程，产出一个真实的已提交
    ``preference_pair`` 任务——不是手搓一行 ``AnnotationTask``，因为本任务
    要测的是"从 3B5-1 已提交任务载荷生成完整对"这条真实链路。"""
    task = await annotation_repo.create_task(
        session, tenant_id=TENANT, task_type="preference_pair",
        decision_id=rejected, consent_scope=consent_scope)
    await annotation_repo.claim_task(
        session, task_id=task.id, tenant_id=TENANT, claimed_by="annotator-1")
    payload = {"chosen": chosen, "rejected": rejected}
    if notes:
        payload["notes"] = notes
    submitted, _ = await annotation_repo.submit_task(
        session, task_id=task.id, tenant_id=TENANT,
        submitted_by="annotator-1", payload=payload)
    return submitted


# ---------------------------------------------------------- 2. 形状规则（纯函数）

def test_validate_pair_shape_accepts_rejected_only():
    validate_pair_shape(
        rejected_decision_id="decision-r", rejected_snapshot={"a": 1},
        rejected_source="production")  # 不应抛异常


def test_validate_pair_shape_accepts_full_pair():
    validate_pair_shape(
        rejected_decision_id="decision-r", rejected_snapshot={"a": 1},
        rejected_source="production", chosen_decision_id="decision-c",
        chosen_snapshot={"b": 2}, chosen_source="production")  # 不应抛异常


def test_validate_pair_shape_rejects_missing_rejected_side():
    with pytest.raises(PreferencePairError):
        validate_pair_shape(
            rejected_decision_id=None, rejected_snapshot=None,
            rejected_source=None)


def test_validate_pair_shape_rejects_chosen_only():
    """chosen 侧填得完整，但 rejected 侧缺失——rejected 是强制侧，不因为
    chosen 填了就被豁免。"""
    with pytest.raises(PreferencePairError):
        validate_pair_shape(
            rejected_decision_id=None, rejected_snapshot=None,
            rejected_source=None, chosen_decision_id="decision-c",
            chosen_snapshot={"b": 2}, chosen_source="production")


@pytest.mark.parametrize("chosen_kwargs", [
    dict(chosen_decision_id="decision-c", chosen_snapshot=None,
        chosen_source="production"),
    dict(chosen_decision_id="decision-c", chosen_snapshot={"b": 2},
        chosen_source=""),
    dict(chosen_decision_id=None, chosen_snapshot={"b": 2},
        chosen_source="production"),
])
def test_validate_pair_shape_rejects_half_filled_chosen(chosen_kwargs):
    with pytest.raises(PreferencePairError):
        validate_pair_shape(
            rejected_decision_id="decision-r", rejected_snapshot={"a": 1},
            rejected_source="production", **chosen_kwargs)


# --------------------------------------------------------- 通路①：auto_rejection

async def test_ingest_rejection_from_case_maps_payload_and_governance(
        db_session):
    _, case = await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="decision-x",
        reason="policy_violation", snapshot={"foo": "bar"})

    pair = await ingest_rejection(
        db_session, tenant_id=TENANT, case=case, consent_scope="none")

    assert pair.status == "rejected_only"
    assert pair.tenant_id == TENANT
    assert pair.source == "auto_rejection"          # §34 行级 source
    assert pair.consent_scope == "none"              # §34 consent_scope
    assert pair.rejected_decision_id == "decision-x"
    assert pair.rejected_source == "production"       # eval-harness §5 来源②
    assert pair.rejected_snapshot["foo"] == "bar"
    assert pair.rejected_snapshot["legacy_decision_id"] == "decision-x"
    assert pair.rejected_snapshot["legacy_rejected_reason"] == \
        "policy_violation"
    assert pair.rejected_snapshot["rejected_reason"] == "policy_violation"
    assert pair.origin_case_id == case.id
    # chosen 侧应保持完全空缺（single-sided）。
    assert pair.chosen_decision_id is None
    assert pair.chosen_snapshot is None
    assert pair.chosen_source == ""


async def test_ingest_rejection_from_direct_params(db_session):
    pair = await ingest_rejection(
        db_session, tenant_id=TENANT, decision_id="decision-direct",
        reason="fraud_signal", snapshot={"risk_score": 0.9},
        consent_scope="own_models")

    assert pair.status == "rejected_only"
    assert pair.origin_case_id is None
    assert pair.rejected_decision_id == "decision-direct"
    assert pair.rejected_snapshot["risk_score"] == 0.9
    assert pair.rejected_snapshot["rejected_reason"] == "fraud_signal"
    assert pair.consent_scope == "own_models"
    assert "legacy_decision_id" not in pair.rejected_snapshot


async def test_ingest_rejection_rejects_non_rejection_capture_case(
        db_session):
    case = EvalRegistryCase(
        tenant_id=TENANT, case_key="seed-case", version=1,
        dataset_key="seed", source="seed", domain="commerce",
        input_snapshot={}, assertions=[], scoring_fn="", n_repeats=1,
        status="active")
    db_session.add(case)
    await db_session.flush()

    with pytest.raises(PreferencePairError):
        await ingest_rejection(db_session, tenant_id=TENANT, case=case)


async def test_ingest_rejection_requires_a_decision_id(db_session):
    with pytest.raises(PreferencePairError):
        await ingest_rejection(db_session, tenant_id=TENANT,
                               reason="x", snapshot={})


async def test_ingest_rejection_is_idempotent(db_session):
    """1. 两通路幂等——重复摄入同一次驳回（同一 decision_id）落回同一行,
    第二次的新快照真正覆盖第一次的旧值(不是撞键就跳过的伪幂等)。"""
    _, case = await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="decision-idem",
        reason="reason-v1", snapshot={"round": 1})

    first = await ingest_rejection(
        db_session, tenant_id=TENANT, case=case, consent_scope="none")

    # 同一 decision 的驳回信息在双写通路里原地更新(见 capture.py 幂等
    # 语义),这里模拟同一 case 行内容被刷新后重新摄入。
    case.input_snapshot = dict(case.input_snapshot)
    case.input_snapshot["round"] = 2
    case.input_snapshot["legacy_rejected_reason"] = "reason-v2"
    await db_session.flush()

    second = await ingest_rejection(
        db_session, tenant_id=TENANT, case=case, consent_scope="own_models")

    assert first.id == second.id
    assert second.rejected_snapshot["round"] == 2
    assert second.rejected_snapshot["rejected_reason"] == "reason-v2"
    assert second.consent_scope == "own_models"

    count = (await db_session.execute(
        select(func.count()).select_from(PreferencePair).where(
            PreferencePair.tenant_id == TENANT,
            PreferencePair.pair_key == rejection_pair_key("decision-idem"),
        ))).scalar_one()
    assert count == 1


# --------------------------------------------------------- 通路②：human_annotation

async def test_ingest_annotation_pair_maps_payload_and_governance(
        db_session):
    task = await _submitted_preference_pair_task(
        db_session, chosen="decision-c-1", rejected="decision-r-1",
        consent_scope="own_models", notes="clear violation")

    pair = await ingest_annotation_pair(db_session, task=task)

    assert pair.status == "paired"
    assert pair.tenant_id == TENANT
    assert pair.source == "human_annotation"
    assert pair.chosen_decision_id == "decision-c-1"
    assert pair.chosen_source == "human_annotation"
    assert pair.chosen_snapshot == {
        "decision_id": "decision-c-1", "notes": "clear violation"}
    assert pair.rejected_decision_id == "decision-r-1"
    assert pair.rejected_source == "human_annotation"
    assert pair.rejected_snapshot == {
        "decision_id": "decision-r-1", "notes": "clear violation"}
    assert pair.origin_task_id == task.id
    # 默认继承 AnnotationTask.consent_scope（任务创建时已按 §34 精神算过）。
    assert pair.consent_scope == "own_models"


async def test_ingest_annotation_pair_consent_scope_can_be_overridden(
        db_session):
    task = await _submitted_preference_pair_task(
        db_session, chosen="decision-c-2", rejected="decision-r-2",
        consent_scope="none")

    pair = await ingest_annotation_pair(
        db_session, task=task, consent_scope="shared_models")

    assert pair.consent_scope == "shared_models"   # 显式传入覆盖任务默认值


async def test_ingest_annotation_pair_rejects_wrong_task_type(db_session):
    # 直接构造一行 task_type="label" 的任务——不走 annotation_repo.create_task
    # （那会先触发它自己的 target-ref 校验，label 需要 run_id+case_id，与本
    # 测试要验证的对象——ingest_annotation_pair 自己的 task_type 校验——
    # 无关），只为了拿到一个"类型不对"的行喂给待测函数。
    task = AnnotationTask(
        tenant_id=TENANT, task_type="label", status="submitted",
        target_decision_id="decision-label",
        submission_payload={"label": "x", "passed": True})
    db_session.add(task)
    await db_session.flush()

    with pytest.raises(PreferencePairError):
        await ingest_annotation_pair(db_session, task=task)


async def test_ingest_annotation_pair_rejects_unsubmitted_task(db_session):
    task = await annotation_repo.create_task(
        db_session, tenant_id=TENANT, task_type="preference_pair",
        decision_id="decision-pending")
    with pytest.raises(PreferencePairError):
        await ingest_annotation_pair(db_session, task=task)  # 仍是 pending


async def test_ingest_annotation_pair_is_idempotent(db_session):
    """1. 两通路幂等——同一已提交任务重复摄入落回同一行。"""
    task = await _submitted_preference_pair_task(
        db_session, chosen="decision-c-3", rejected="decision-r-3")

    first = await ingest_annotation_pair(db_session, task=task)
    second = await ingest_annotation_pair(db_session, task=task)

    assert first.id == second.id
    count = (await db_session.execute(
        select(func.count()).select_from(PreferencePair).where(
            PreferencePair.tenant_id == TENANT,
            PreferencePair.pair_key == annotation_pair_key(task.id),
        ))).scalar_one()
    assert count == 1


async def test_two_pathways_never_collide_on_pair_key(db_session):
    """两条通路各自的 pair_key 命名空间不同——即便底层恰好用了同一个字面
    decision_id 串,也不会在 (tenant_id, pair_key) 上撞车成同一行。"""
    same_id = "shared-literal-id"
    _, case = await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id=same_id,
        reason="x", snapshot={})
    rejection_pair = await ingest_rejection(
        db_session, tenant_id=TENANT, case=case)

    task = await annotation_repo.create_task(
        db_session, tenant_id=TENANT, task_type="preference_pair",
        decision_id=same_id)
    # 手动把 task.id 伪装成与上面 decision_id 相同的字面值不现实（id 是
    # uid() 生成的),这里改为验证两条通路各自的 key 前缀不同,足以证明
    # 命名空间隔离(真正的碰撞需要 decision_id 与 task_id 字面相同,由
    # rejection_pair_key/annotation_pair_key 的不同前缀保证不可能)。
    assert rejection_pair.pair_key == f"rejection:{same_id}"
    assert annotation_pair_key(task.id) == f"annotation_task:{task.id}"
    assert rejection_pair.pair_key != annotation_pair_key(task.id)


# --------------------------------------------------------- §34 治理字段落值（DB 往返）

async def test_governance_fields_land_correctly_on_reload(db_session):
    _, case = await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="decision-gov",
        reason="x", snapshot={})
    await ingest_rejection(
        db_session, tenant_id=TENANT, case=case, consent_scope="shared_models")
    await db_session.commit()

    reloaded = (await db_session.execute(
        select(PreferencePair).where(
            PreferencePair.tenant_id == TENANT,
            PreferencePair.pair_key == rejection_pair_key("decision-gov"),
        ))).scalar_one()

    assert reloaded.tenant_id == TENANT
    assert reloaded.source == "auto_rejection"
    assert reloaded.consent_scope == "shared_models"
