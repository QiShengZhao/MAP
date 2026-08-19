"""三期批次 3A0-6：P3 治理——训练 consent 三态 + 共享数据集硬闸 + Sample
治理字段契约。

覆盖任务交付要求的四类：默认 none；三态判定；absent 永拒；shared 放行；
契约必填校验（batch3A-plan.md TASK 3A0-6 交付项 1）。
"""
from datetime import datetime

import pytest
from sqlalchemy import select

from app.domain.models import TenantPolicy
from agent.intelligence.governance.consent import (CONSENT_ABSENT,
                                                  CONSENT_NONE,
                                                  CONSENT_OWN_MODELS,
                                                  CONSENT_SHARED_MODELS,
                                                  VALID_TENANT_CONSENT_SCOPES,
                                                  ConsentViolation,
                                                  assert_may_enter_shared_dataset,
                                                  consent_scope_for)
from agent.intelligence.governance.sample_meta import SampleMeta, SampleMetaError


def _sample(**overrides) -> SampleMeta:
    fields = dict(
        sample_id="s-1", tenant_id="t-1", source="trajectory",
        consent_scope=CONSENT_SHARED_MODELS, trajectory_id="traj-1",
        dataset_id="", privacy_class="none", redaction_version="v1",
        label_source="outcome_settler", quality_score=0.8,
        created_at=datetime(2026, 8, 17), retention="90d")
    fields.update(overrides)
    return SampleMeta(**fields)


# ---------------------------------------------------------------- consent_scope_for

class TestConsentScopeFor:
    async def test_defaults_to_none_without_tenant_policy_row(self, db_session):
        """没有 TenantPolicy 行的租户视同 none——不能因为「还没配置」就悄悄
        放宽（plan.md §15.1 核心裁决：consent 必须是明确 Policy）。"""
        assert await consent_scope_for(db_session, "t-unconfigured") == \
            CONSENT_NONE

    async def test_model_column_default_is_none(self, db_session):
        """``TenantPolicy.training_consent`` 列自身默认 none（3A0-6 迁移
        0112 加的列），不依赖 consent_scope_for 的 fallback 逻辑兜底。"""
        db_session.add(TenantPolicy(tenant_id="t-default"))
        await db_session.commit()
        policy = await db_session.scalar(select(TenantPolicy).where(
            TenantPolicy.tenant_id == "t-default"))
        assert policy.training_consent == CONSENT_NONE

    @pytest.mark.parametrize("scope", [
        CONSENT_NONE, CONSENT_OWN_MODELS, CONSENT_SHARED_MODELS])
    async def test_reads_each_of_the_three_states(self, db_session, scope):
        """三态判定：none / own_models / shared_models 各自能被真实读回。"""
        tenant_id = f"t-{scope}"
        db_session.add(TenantPolicy(tenant_id=tenant_id,
                                    training_consent=scope))
        await db_session.commit()
        assert await consent_scope_for(db_session, tenant_id) == scope

    def test_three_states_are_exactly_the_valid_enum(self):
        assert VALID_TENANT_CONSENT_SCOPES == {
            CONSENT_NONE, CONSENT_OWN_MODELS, CONSENT_SHARED_MODELS}
        # absent 是样本级标记，不是租户策略的合法取值（见 consent.py 模块
        # docstring）——显式断言它不在这张表里，防止将来被误合并进去。
        assert CONSENT_ABSENT not in VALID_TENANT_CONSENT_SCOPES


# ---------------------------------------------------------------- assert_may_enter_shared_dataset

class TestAssertMayEnterSharedDataset:
    def test_shared_models_is_admitted(self):
        """唯一放行的路径：显式 shared_models。"""
        assert_may_enter_shared_dataset(
            _sample(consent_scope=CONSENT_SHARED_MODELS)) is None

    @pytest.mark.parametrize("scope", [CONSENT_NONE, CONSENT_OWN_MODELS])
    def test_non_shared_scope_is_rejected(self, scope):
        with pytest.raises(ConsentViolation):
            assert_may_enter_shared_dataset(_sample(consent_scope=scope))

    def test_absent_is_always_rejected_even_if_it_looked_recoverable(self):
        """历史无 consent 记录的样本永远拒绝，不做追溯认定——即便调用方后来
        把租户当前策略改成了 shared_models，样本自己携带的 absent 标记也
        不会被现查的 TenantPolicy 覆盖（batch3A-plan.md §2.4 关键约定）。"""
        with pytest.raises(ConsentViolation) as exc:
            assert_may_enter_shared_dataset(
                _sample(consent_scope=CONSENT_ABSENT))
        assert "不做追溯认定" in str(exc.value)

    def test_violation_message_names_the_sample_and_tenant(self):
        with pytest.raises(ConsentViolation) as exc:
            assert_may_enter_shared_dataset(
                _sample(sample_id="s-77", tenant_id="t-77",
                       consent_scope=CONSENT_NONE))
        msg = str(exc.value)
        assert "s-77" in msg and "t-77" in msg


# ---------------------------------------------------------------- SampleMeta 契约

class TestSampleMetaContract:
    def test_valid_construction_succeeds(self):
        s = _sample()
        assert s.sample_id == "s-1"
        assert s.consent_scope == CONSENT_SHARED_MODELS

    def test_missing_field_is_a_construction_time_error(self):
        """十二字段全部无默认值——漏传任意一个直接 TypeError，构造时就炸，
        不会先造出一个残缺对象再流入下游。"""
        with pytest.raises(TypeError):
            SampleMeta(sample_id="s-1")  # 只传一个字段

    @pytest.mark.parametrize("field", [
        "sample_id", "tenant_id", "source", "privacy_class",
        "redaction_version", "label_source", "retention"])
    def test_required_string_fields_reject_empty(self, field):
        with pytest.raises(SampleMetaError):
            _sample(**{field: ""})

    @pytest.mark.parametrize("field", ["trajectory_id", "dataset_id"])
    def test_trajectory_and_dataset_id_allow_empty(self, field):
        """显式允许为空：不是所有样本来自轨迹（synthetic），也不是所有样本
        产出时就已分配 Dataset（见 sample_meta.py 字段级 docstring）。"""
        s = _sample(**{field: ""})
        assert getattr(s, field) == ""

    def test_invalid_consent_scope_is_rejected(self):
        with pytest.raises(SampleMetaError):
            _sample(consent_scope="maybe")

    @pytest.mark.parametrize("scope", [
        CONSENT_NONE, CONSENT_OWN_MODELS, CONSENT_SHARED_MODELS,
        CONSENT_ABSENT])
    def test_all_four_sample_consent_scopes_are_valid_shapes(self, scope):
        """构造期只校验「形状」（是否落在四态枚举内），不在这里做 consent
        放行判定——判定是 assert_may_enter_shared_dataset 的职责，两者不
        混在一起。"""
        assert _sample(consent_scope=scope).consent_scope == scope

    def test_created_at_must_be_datetime(self):
        with pytest.raises(SampleMetaError):
            _sample(created_at="2026-08-17")  # 字符串不是 datetime

    @pytest.mark.parametrize("bad_score", [-0.1, 1.1, 2, -1])
    def test_quality_score_out_of_range_is_rejected(self, bad_score):
        with pytest.raises(SampleMetaError):
            _sample(quality_score=bad_score)

    @pytest.mark.parametrize("ok_score", [0.0, 1.0, 0.5])
    def test_quality_score_boundary_values_are_accepted(self, ok_score):
        assert _sample(quality_score=ok_score).quality_score == ok_score

    def test_dataclass_is_frozen(self):
        """治理元数据一旦构造不可变——防止某处代码在样本流转过程中偷偷改写
        consent_scope 之类的合规字段。"""
        s = _sample()
        with pytest.raises(Exception):
            s.consent_scope = CONSENT_NONE
