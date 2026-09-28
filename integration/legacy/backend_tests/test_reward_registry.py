"""RewardSpec 持久化模型层（三期批次 3B3-1，docs/phase3/batch3B-plan.md
§5；ADR-10）。

覆盖交付物 #3 要求的四条：
1. 升版不改历史版本（append-only，与 EvalRegistrySuite 同构）；
2. 无凭据改 RewardSpec 被拦（出口验收 #6 的字面断言：「改 RewardSpec
   无人审被拦截」）；
3. RSI 对 REWARD_SPEC 资源的提案被 guard 拒绝（照
   test_engine_rsi_guard.py 的既有形态加一例）；
4. 首模板（plan.md §9.3 公式）可实例化且字段完整。
"""
from datetime import datetime

import pytest
from sqlalchemy import func, select

from thor.domain.reward_models import (DEFAULT_COMPOSITE_OBJECTIVE_EXPR,
                                      DEFAULT_COMPOSITE_SPEC_KEY,
                                      DEFAULT_COMPOSITE_TERMS,
                                      RewardApprovalCredential,
                                      RewardApprovalError,
                                      RewardRegistryError, RewardSpec,
                                      VALID_REWARD_KINDS,
                                      build_default_composite_template)
from thor.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal,
                                  assert_rsi_may_apply)
from thor.engine.rsi.levels import SelfImproveLevel
from thor.governance import reward_repo as repo

pytestmark = pytest.mark.asyncio

TENANT = "tenant-reward-registry"


def _credential(**overrides) -> RewardApprovalCredential:
    fields = dict(approved_by="reviewer-1", proposal_ref="proposal-9",
                  approved_at=datetime.utcnow(), reason="按 §9.3 公式定版")
    fields.update(overrides)
    return RewardApprovalCredential(**fields)


# --------------------------------------------------------------- 1. 升版

async def test_upgrade_appends_new_version_without_touching_history(
        db_session):
    v1 = await repo.apply_reward_update(
        db_session, spec_key="composite", tenant_id=TENANT,
        credential=_credential(), kind="scalar",
        objective_expr=DEFAULT_COMPOSITE_OBJECTIVE_EXPR,
        terms=list(DEFAULT_COMPOSITE_TERMS), description="v1")

    v2 = await repo.apply_reward_update(
        db_session, spec_key="composite", tenant_id=TENANT,
        credential=_credential(proposal_ref="proposal-10"), kind="scalar",
        objective_expr=DEFAULT_COMPOSITE_OBJECTIVE_EXPR + " - churn_risk",
        terms=[*DEFAULT_COMPOSITE_TERMS,
              {"name": "churn_risk", "weight": 1.0, "sign": "-"}],
        description="v2：加一项流失风险惩罚")

    assert v1.id != v2.id
    assert v1.version == 1
    assert v2.version == 2

    # 历史版本行没有被后续升版改动——重新查回 v1，内容原封不动。
    reloaded_v1 = (await db_session.execute(
        select(RewardSpec).where(RewardSpec.id == v1.id))).scalar_one()
    assert reloaded_v1.version == 1
    assert reloaded_v1.objective_expr == DEFAULT_COMPOSITE_OBJECTIVE_EXPR
    assert reloaded_v1.terms == list(DEFAULT_COMPOSITE_TERMS)

    all_versions = (await db_session.execute(
        select(RewardSpec.version).where(
            RewardSpec.tenant_id == TENANT,
            RewardSpec.spec_key == "composite"
        ).order_by(RewardSpec.version))).scalars().all()
    assert all_versions == [1, 2]

    count = (await db_session.execute(
        select(func.count()).select_from(RewardSpec).where(
            RewardSpec.tenant_id == TENANT,
            RewardSpec.spec_key == "composite"))).scalar_one()
    assert count == 2


# ------------------------------------------------------- 2. 无凭据改被拦

async def test_apply_without_credential_is_rejected(db_session):
    with pytest.raises(RewardApprovalError):
        await repo.apply_reward_update(
            db_session, spec_key="composite-noauth", tenant_id=TENANT,
            credential=None, kind="scalar",
            objective_expr=DEFAULT_COMPOSITE_OBJECTIVE_EXPR,
            terms=list(DEFAULT_COMPOSITE_TERMS))

    # 拒绝后不能"拒绝了但还是改了一半"——不应该有任何行落库。
    count = (await db_session.execute(
        select(func.count()).select_from(RewardSpec).where(
            RewardSpec.tenant_id == TENANT,
            RewardSpec.spec_key == "composite-noauth"))).scalar_one()
    assert count == 0


def test_credential_rejects_empty_identity():
    with pytest.raises(RewardRegistryError):
        RewardApprovalCredential(
            approved_by="", proposal_ref="proposal-1",
            approved_at=datetime.utcnow())
    with pytest.raises(RewardRegistryError):
        RewardApprovalCredential(
            approved_by="reviewer-1", proposal_ref="",
            approved_at=datetime.utcnow())


async def test_apply_rejects_unknown_kind(db_session):
    with pytest.raises(RewardRegistryError):
        await repo.apply_reward_update(
            db_session, spec_key="composite-badkind", tenant_id=TENANT,
            credential=_credential(), kind="not_a_real_kind",
            objective_expr="x")


# --------------------------------------------------- 3. RSI 提案被 guard 拒绝

def test_reward_spec_is_protected_resource_in_guard():
    """REWARD_SPEC 已在 ProtectedResource 枚举里——本身即是回归防线：
    枚举成员被误删会让下面的 assert_rsi_may_apply 调用直接 AttributeError。
    """
    assert ProtectedResource.REWARD_SPEC.value == "reward_spec"


@pytest.mark.parametrize("change_kind", list(RSIChangeKind))
def test_rsi_proposal_touching_reward_spec_is_rejected_regardless_of_direction(
        change_kind):
    """RSI 对 REWARD_SPEC 的提案无论 tighten/loosen/neutral 一律拒绝——
    照 test_engine_rsi_guard.py::
    test_every_protected_resource_blocked_regardless_of_direction 的既有
    形态加一例（该文件对 list(ProtectedResource) 做穷举参数化，加入
    REWARD_SPEC 成员后已自动覆盖；这里额外单独断言一次，把「RSI 不得碰
    Reward 优化目标」这条 ADR-10 要求钉在本文件里，不必跳去读 guard 测试
    才能确认覆盖存在）。
    """
    proposal = RSIProposal(
        level=SelfImproveLevel.L_C.value, resource=ProtectedResource.REWARD_SPEC,
        change_kind=change_kind,
        description="RSI 提议调整 reward 公式权重")
    with pytest.raises(RSIPermissionError, match="reward_spec"):
        assert_rsi_may_apply(proposal)


# --------------------------------------------------------- 4. 首模板可实例化

def test_default_template_instantiates_with_complete_fields():
    tpl = build_default_composite_template(tenant_id=TENANT)

    assert tpl.spec_key == DEFAULT_COMPOSITE_SPEC_KEY
    assert tpl.version == 1
    assert tpl.kind in VALID_REWARD_KINDS
    assert tpl.objective_expr == DEFAULT_COMPOSITE_OBJECTIVE_EXPR
    assert tpl.terms == [dict(t) for t in DEFAULT_COMPOSITE_TERMS]
    assert tpl.description
    assert tpl.created_by
    assert tpl.tenant_id == TENANT

    # 公式字面表达与结构化 terms 的权重/符号一一对应（plan.md §9.3）。
    names = {t["name"] for t in tpl.terms}
    assert names == {"correctness", "business_value", "user_satisfaction",
                     "safety", "normalized_cost_penalty", "latency_penalty"}
    positives = {t["name"] for t in tpl.terms if t["sign"] == "+"}
    assert positives == {"correctness", "business_value",
                         "user_satisfaction", "safety"}
    negatives = {t["name"] for t in tpl.terms if t["sign"] == "-"}
    assert negatives == {"normalized_cost_penalty", "latency_penalty"}


async def test_default_template_can_be_persisted_through_the_approval_gate(
        db_session):
    """模板本身不碰会话（domain 层纯构造）；落库仍要走
    apply_reward_update 的审批闸——首模板与后续任何版本走同一条路径，
    没有"seed 数据免审批"的特例。"""
    tpl = build_default_composite_template(tenant_id=TENANT)

    persisted = await repo.apply_reward_update(
        db_session, spec_key=tpl.spec_key, tenant_id=tpl.tenant_id,
        credential=_credential(), kind=tpl.kind,
        objective_expr=tpl.objective_expr, terms=tpl.terms,
        description=tpl.description, created_by=tpl.created_by)

    assert persisted.version == 1
    assert persisted.approved_by == "reviewer-1"
    assert persisted.proposal_ref == "proposal-9"
    assert persisted.terms == [dict(t) for t in DEFAULT_COMPOSITE_TERMS]
