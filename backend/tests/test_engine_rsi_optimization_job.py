"""engine/rsi/optimization_job.py：OptimizationJob 统一接口契约（3C0-1）。

覆盖任务书 Tests First 清单里属于纯契约层的条目：

1. Job 不可绕过 ``gate_change()`` 直接 apply（拦截测试）——``mark_applied``
   没有「已批准的 ChangeGateReport」就抛 ``RSIPermissionError``，包括
   report 缺失、approved=False、descriptor 与 candidate 不匹配（防拿别的
   改动的批文来顶替）三种绕闸姿势；
2. SearchSpace 越界候选**构造期**报错（不是入 Job 时、更不是 apply 时）；
3. Eval 失败的 candidate 记 failed 不进 ranking、不静默丢弃；
4. 状态机非法迁移拒绝（created→searching→evaluated→ranked→closed 线性，
   外加 evaluated→closed 的全败收尾例外，见 ADR-12 草案）；
5. human_confirmed 审计三要素（谁/何时/身份）构造期强制非空——裸布尔
   到不了留痕层（转-4）。

落库断言在 test_optimization_models.py；L-A/L-B 迁入行为在
test_engine_rsi_optimization_adapters.py。
"""
import pytest

from agent.engine.contracts import ContractError
from agent.engine.eval.change_gate import (ChangeDescriptor, ChangeGateReport,
                                         ChangeType)
from agent.engine.rsi.guard import RSIPermissionError
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import (CandidateEvaluation,
                                             HumanConfirmation, JobStateError,
                                             JobStatus, OptimizationCandidate,
                                             OptimizationJob,
                                             OptimizationObjective,
                                             SearchSpace)


def _space() -> SearchSpace:
    return SearchSpace(bounds={"threshold": (0.1, 0.9)})


def _descriptor(target: str = "alpha.play.one") -> ChangeDescriptor:
    return ChangeDescriptor(change_type=ChangeType.PLAYBOOK,
                            rsi_level=SelfImproveLevel.L_A,
                            target=target, description="tighten threshold")


def _candidate(cid: str = "c1", threshold: float = 0.35,
               space: SearchSpace | None = None,
               experiment_id: str | None = None) -> OptimizationCandidate:
    return OptimizationCandidate(
        candidate_id=cid, descriptor=_descriptor(),
        search_space=space or _space(), params={"threshold": threshold},
        experiment_id=experiment_id)


def _objective() -> OptimizationObjective:
    return OptimizationObjective(metric="eval_pass_rate",
                                 direction="maximize")


def _job() -> OptimizationJob:
    return OptimizationJob(job_id="job-1", kind="l_a_threshold",
                           objective=_objective(), search_space=_space())


def _approved_report(target: str = "alpha.play.one") -> ChangeGateReport:
    return ChangeGateReport(approved=True, reason="approved",
                            descriptor=_descriptor(target), eval_report=None)


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="ops@example.com",
                             confirmed_at="2026-08-17T10:00:00+00:00",
                             actor_role="tenant_admin")


# ------------------------------------------------------------- 生命周期主线


def test_full_lifecycle_happy_path():
    job = _job()
    assert job.status is JobStatus.CREATED

    job.start_search()
    c1, c2 = _candidate("c1", 0.35), _candidate("c2", 0.5)
    job.add_candidate(c1)
    job.add_candidate(c2)

    job.record_evaluation("c1", CandidateEvaluation(score=0.8, reward=0.1))
    job.record_evaluation("c2", CandidateEvaluation(score=0.9, reward=-0.3))
    job.mark_evaluated()
    job.rank()

    # Ranking 依据 = Score + Reward：c1 = 0.9 > c2 = 0.6
    ranked = job.ranking
    assert [c.candidate_id for c, _ in ranked] == ["c1", "c2"]

    job.mark_applied("c1", gate_report=_approved_report(),
                     confirmation=_confirmation())
    job.close()
    assert job.status is JobStatus.CLOSED

    record = job.applied_record("c1")
    assert record is not None
    assert record.gate_report.approved is True
    assert record.confirmation.confirmed_by == "ops@example.com"
    assert record.confirmation.actor_role == "tenant_admin"


def test_ranking_reward_can_flip_score_order():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("hi-score", 0.35))
    job.add_candidate(_candidate("hi-reward", 0.5))
    job.record_evaluation("hi-score",
                          CandidateEvaluation(score=0.95, reward=-0.5))
    job.record_evaluation("hi-reward",
                          CandidateEvaluation(score=0.7, reward=0.2))
    job.mark_evaluated()
    job.rank()
    assert [c.candidate_id for c, _ in job.ranking] == ["hi-reward", "hi-score"]


def test_ranking_is_deterministic_on_ties():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("b", 0.35))
    job.add_candidate(_candidate("a", 0.5))
    same = CandidateEvaluation(score=0.5, reward=0.0)
    job.record_evaluation("b", same)
    job.record_evaluation("a", same)
    job.mark_evaluated()
    job.rank()
    assert [c.candidate_id for c, _ in job.ranking] == ["a", "b"]


def test_minimize_direction_ranks_ascending():
    job = OptimizationJob(
        job_id="job-min", kind="l_a_threshold",
        objective=OptimizationObjective(metric="latency_ms",
                                        direction="minimize"),
        search_space=_space())
    job.start_search()
    job.add_candidate(_candidate("slow", 0.35))
    job.add_candidate(_candidate("fast", 0.5))
    job.record_evaluation("slow", CandidateEvaluation(score=0.9, reward=0.0))
    job.record_evaluation("fast", CandidateEvaluation(score=0.2, reward=0.0))
    job.mark_evaluated()
    job.rank()
    assert [c.candidate_id for c, _ in job.ranking] == ["fast", "slow"]


# ------------------------------------------------- 域规则：gate 是唯一 apply 通路


def test_apply_without_gate_report_is_refused():
    job = _ranked_single_candidate_job()
    with pytest.raises(RSIPermissionError, match="gate_change"):
        job.mark_applied("c1", gate_report=None,
                         confirmation=_confirmation())


def test_apply_with_rejected_gate_report_is_refused():
    job = _ranked_single_candidate_job()
    rejected = ChangeGateReport(approved=False, reason="eval_gate_failed",
                                descriptor=_descriptor(), eval_report=None)
    with pytest.raises(RSIPermissionError, match="gate_change"):
        job.mark_applied("c1", gate_report=rejected,
                         confirmation=_confirmation())


def test_apply_with_mismatched_gate_report_is_refused():
    # 拿「别的改动」的批文来顶替本 candidate——必须拦
    job = _ranked_single_candidate_job()
    with pytest.raises(RSIPermissionError, match="does not match"):
        job.mark_applied("c1", gate_report=_approved_report("other.play"),
                         confirmation=_confirmation())


def test_apply_outside_ranked_status_is_refused():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1"))
    with pytest.raises(JobStateError):
        job.mark_applied("c1", gate_report=_approved_report(),
                         confirmation=_confirmation())


def test_apply_failed_candidate_is_refused_even_with_approved_report():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1", 0.35))
    job.add_candidate(_candidate("c2", 0.5))
    job.record_evaluation("c1", CandidateEvaluation(score=0.5, reward=0.0))
    job.record_failure("c2", "eval_gate_failed")
    job.mark_evaluated()
    job.rank()
    with pytest.raises(ContractError, match="failed"):
        job.mark_applied("c2", gate_report=_approved_report(),
                         confirmation=_confirmation())


def test_bare_bool_confirmation_is_refused():
    # 转-4 的字面测试化：裸布尔 human_confirmed 不再是合法的留痕形态
    job = _ranked_single_candidate_job()
    with pytest.raises(ContractError, match="HumanConfirmation"):
        job.mark_applied("c1", gate_report=_approved_report(),
                         confirmation=True)


def _ranked_single_candidate_job() -> OptimizationJob:
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1"))
    job.record_evaluation("c1", CandidateEvaluation(score=1.0, reward=0.0))
    job.mark_evaluated()
    job.rank()
    return job


# ------------------------------------------------- SearchSpace 构造期防线


def test_out_of_bounds_candidate_fails_at_construction():
    with pytest.raises(ContractError, match="out of bounds"):
        _candidate("c1", threshold=0.95)   # 上界 0.9


def test_undeclared_param_fails_at_construction():
    with pytest.raises(ContractError, match="not declared"):
        OptimizationCandidate(
            candidate_id="c1", descriptor=_descriptor(),
            search_space=_space(),
            params={"threshold": 0.5, "sneaky_extra": 1})


def test_missing_declared_dimension_fails_at_construction():
    with pytest.raises(ContractError, match="missing"):
        OptimizationCandidate(candidate_id="c1", descriptor=_descriptor(),
                              search_space=_space(), params={})


def test_categorical_value_outside_choices_fails_at_construction():
    space = SearchSpace(choices={"variant": ("v1", "v2")})
    with pytest.raises(ContractError, match="not one of"):
        OptimizationCandidate(candidate_id="c1", descriptor=_descriptor(),
                              search_space=space, params={"variant": "v9"})


def test_search_space_inverted_bounds_rejected():
    with pytest.raises(ContractError, match="lo <= hi"):
        SearchSpace(bounds={"threshold": (0.9, 0.1)})


def test_search_space_must_have_at_least_one_dimension():
    with pytest.raises(ContractError, match="at least one"):
        SearchSpace()


def test_search_space_dimension_name_collision_rejected():
    with pytest.raises(ContractError, match="both numeric and categorical"):
        SearchSpace(bounds={"x": (0.0, 1.0)}, choices={"x": ("a",)})


def test_candidate_from_foreign_search_space_rejected_by_job():
    job = _job()
    job.start_search()
    other_space = SearchSpace(bounds={"threshold": (0.0, 100.0)})
    with pytest.raises(ContractError, match="different search space"):
        job.add_candidate(_candidate("c1", 0.35, space=other_space))


def test_duplicate_candidate_id_rejected():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1"))
    with pytest.raises(ContractError, match="duplicate"):
        job.add_candidate(_candidate("c1"))


# ------------------------------------------------- 失败 candidate：记 failed 不静默丢


def test_failed_candidate_kept_out_of_ranking_but_not_dropped():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("ok", 0.35))
    job.add_candidate(_candidate("bad", 0.5))
    job.record_evaluation("ok", CandidateEvaluation(score=0.7, reward=0.0))
    job.record_failure("bad", "eval_gate_failed")
    job.mark_evaluated()
    job.rank()

    assert [c.candidate_id for c, _ in job.ranking] == ["ok"]
    # 不静默丢弃：failed candidate 仍在 Job 里，且失败原因可查
    assert {c.candidate_id for c in job.candidates} == {"ok", "bad"}
    assert job.failure_of("bad") == "eval_gate_failed"
    assert job.evaluation_of("bad") is None


def test_record_failure_requires_a_reason():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1"))
    with pytest.raises(ContractError, match="reason"):
        job.record_failure("c1", "")


def test_all_failed_job_cannot_rank_but_can_close():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1"))
    job.record_failure("c1", "eval_gate_failed")
    job.mark_evaluated()
    with pytest.raises(JobStateError, match="failed"):
        job.rank()
    job.close()   # evaluated→closed：全败收尾的显式出口
    assert job.status is JobStatus.CLOSED


def test_double_resolution_of_a_candidate_rejected():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1"))
    job.record_evaluation("c1", CandidateEvaluation(score=0.5, reward=0.0))
    with pytest.raises(ContractError, match="already"):
        job.record_failure("c1", "late failure")
    with pytest.raises(ContractError, match="already"):
        job.record_evaluation("c1", CandidateEvaluation(score=0.6, reward=0.0))


# ------------------------------------------------------- 状态机非法迁移


def test_illegal_transitions_rejected():
    job = _job()
    with pytest.raises(JobStateError):
        job.mark_evaluated()               # created → evaluated 跳级
    with pytest.raises(JobStateError):
        job.rank()                         # created → ranked 跳级
    with pytest.raises(JobStateError):
        job.close()                        # created → closed 跳级
    with pytest.raises(JobStateError):
        job.add_candidate(_candidate("c1"))   # 未开搜就塞 candidate

    job.start_search()
    with pytest.raises(JobStateError):
        job.start_search()                 # searching → searching


def test_mark_evaluated_requires_all_candidates_resolved():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("resolved", 0.35))
    job.add_candidate(_candidate("pending", 0.5))
    job.record_evaluation("resolved",
                          CandidateEvaluation(score=0.5, reward=0.0))
    with pytest.raises(JobStateError, match="pending"):
        job.mark_evaluated()


def test_mark_evaluated_with_zero_candidates_rejected():
    job = _job()
    job.start_search()
    with pytest.raises(JobStateError, match="no candidates"):
        job.mark_evaluated()


def test_closed_is_terminal():
    job = _ranked_single_candidate_job()
    job.close()
    with pytest.raises(JobStateError):
        job.close()
    with pytest.raises(JobStateError):
        job.start_search()
    with pytest.raises(JobStateError):
        job.rank()


def test_evaluation_after_mark_evaluated_rejected():
    job = _job()
    job.start_search()
    job.add_candidate(_candidate("c1", 0.35))
    job.add_candidate(_candidate("c2", 0.5))
    job.record_evaluation("c1", CandidateEvaluation(score=0.5, reward=0.0))
    job.record_evaluation("c2", CandidateEvaluation(score=0.4, reward=0.0))
    job.mark_evaluated()
    with pytest.raises(JobStateError):
        job.record_evaluation("c1",
                              CandidateEvaluation(score=0.9, reward=0.0))


# ------------------------------------------------------- 审计留痕值对象


def test_human_confirmation_requires_all_three_fields():
    with pytest.raises(ContractError, match="confirmed_by"):
        HumanConfirmation(confirmed_by="", confirmed_at="2026-08-17T10:00:00",
                          actor_role="admin")
    with pytest.raises(ContractError, match="confirmed_at"):
        HumanConfirmation(confirmed_by="ops", confirmed_at="",
                          actor_role="admin")
    with pytest.raises(ContractError, match="actor_role"):
        HumanConfirmation(confirmed_by="ops",
                          confirmed_at="2026-08-17T10:00:00", actor_role="")


def test_human_confirmation_roundtrips_losslessly():
    conf = _confirmation()
    assert HumanConfirmation.from_dict(conf.to_dict()) == conf


def test_human_confirmation_from_malformed_dict_raises():
    with pytest.raises(ContractError, match="missing field"):
        HumanConfirmation.from_dict({"confirmed_by": "ops"})


# ------------------------------------------------------- experiment_id 钩子（3D）


def test_experiment_id_defaults_to_none_and_accepts_value():
    assert _candidate("c1").experiment_id is None
    assert _candidate("c2", experiment_id="exp-42").experiment_id == "exp-42"


def test_experiment_id_empty_string_rejected():
    # 空串不是「没有实验」——那是 None 的语义；空串只会污染 3D 关联查询
    with pytest.raises(ContractError, match="experiment_id"):
        _candidate("c1", experiment_id="")


# ------------------------------------------------------- 求值值对象


def test_candidate_evaluation_rejects_non_finite_values():
    with pytest.raises(ContractError):
        CandidateEvaluation(score=float("nan"), reward=0.0)
    with pytest.raises(ContractError):
        CandidateEvaluation(score=0.5, reward=float("inf"))


def test_objective_direction_validated():
    with pytest.raises(ContractError, match="direction"):
        OptimizationObjective(metric="x", direction="sideways")
    with pytest.raises(ContractError, match="metric"):
        OptimizationObjective(metric="", direction="maximize")
