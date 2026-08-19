"""OptimizationJob 统一接口契约（三期批次 3C0-1，ADR-12 草案）。

输入文档 §16 的接口照落：

    OptimizationJob → OptimizationObjective → SearchSpace → Candidate[]
    → Evaluation → Ranking

本模块只提供**契约与生命周期**，不提供任何搜索算法（§17 的算法分级落地
在 3C1+），也不写库（持久化面见 ``app.domain.optimization_models`` /
``app.infra.optimization_repo``，与 F-9「引擎不写库」边界一致）。

**Candidate 统一实体**：prompt 变体 / 剧本版本 / 工具 / 路由策略共用
``OptimizationCandidate`` 一个实体——「改的是哪类东西」由内嵌的
``ChangeDescriptor``（``change_gate`` 的既有类型，四类改动 → 层级映射已在
那里定案）表达，不为每类改动开一个平行实体。``experiment_id`` 可空字段是
3D 实验平台的关联钩子：现在不填（None），3D 分流落地后由实验侧填入——
不留这个字段，届时实验关联就是断链。

**状态机**（硬性，非法迁移抛 ``JobStateError``）：

    created → searching → evaluated → ranked → closed

外加一条显式例外：``evaluated → closed``——全部 candidate 都 failed 时
ranking 无从谈起（对零个成功求值排名是伪造数据），Job 必须能收尾而不是
永远卡在 evaluated。这是对 §47 线性状态机唯一的扩展，记录在 ADR-12。

**域规则（§47）**：

- Job 产出的一切 Candidate 必须经 ``gate_change()``（现有唯一通路）才可
  apply。落点在 ``mark_applied``：没有「已批准且与本 candidate 匹配的
  ``ChangeGateReport``」就抛 ``RSIPermissionError``——report 缺失、
  approved=False、descriptor 与 candidate 不符（拿别的改动的批文顶替）
  三种绕闸姿势都拦。本模块自己不调 ``gate_change``：迁入的 L-A/L-B 通路
  （``optimization_adapters``）在 wrapped 函数内部过闸，report 原样传进来。
- Ranking 依据 = Score + Reward（3B3 reward 纯函数产出的 scalar 由调用方
  传入，本模块不重算）。
- Eval 失败的 candidate 记 failed（``record_failure``，必须给原因），
  不进 ranking、不静默丢弃——failed 候选与其失败原因终身可查。

**human_confirmed 审计留痕（转-4）**：二期的 ``human_confirmed``/
``human_approved`` 是裸布尔，无留痕。本契约层把「人点确认」收敛成
``HumanConfirmation`` 值对象——谁（confirmed_by）/何时（confirmed_at，
ISO 字符串，显式传入不取 now，与 ``EvidenceRecord.created_at`` 同一理由）/
什么身份（actor_role）三要素构造期强制非空，``to_dict``/``from_dict``
往返无损（EvidenceRecord 形态）。``mark_applied`` 收到裸布尔直接拒收。

引擎层、域无关：不 import ``app.packs`` 下任何东西。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from agent.engine.contracts import ContractError
from agent.engine.eval.change_gate import ChangeDescriptor, ChangeGateReport
from agent.engine.rsi.guard import RSIPermissionError


class JobStatus(str, Enum):
    CREATED = "created"
    SEARCHING = "searching"
    EVALUATED = "evaluated"
    RANKED = "ranked"
    CLOSED = "closed"


# 合法迁移表。evaluated→closed 是唯一的非线性例外（全败收尾），见模块
# docstring 与 ADR-12。
_ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.CREATED: frozenset({JobStatus.SEARCHING}),
    JobStatus.SEARCHING: frozenset({JobStatus.EVALUATED}),
    JobStatus.EVALUATED: frozenset({JobStatus.RANKED, JobStatus.CLOSED}),
    JobStatus.RANKED: frozenset({JobStatus.CLOSED}),
    JobStatus.CLOSED: frozenset(),
}


class JobStateError(ContractError):
    """状态机非法迁移，或在错误状态下调用了生命周期操作。"""


@dataclass(frozen=True)
class OptimizationObjective:
    """优化目标（§16 OptimizationObjective）。

    ``direction`` 决定 ranking 的排序方向：maximize 越大越好（Score+Reward
    的常规语义），minimize 越小越好（如 latency/cost 类指标）。
    """

    metric: str
    direction: str
    description: str = ""

    def __post_init__(self) -> None:
        if not self.metric:
            raise ContractError("objective metric must be non-empty")
        if self.direction not in ("maximize", "minimize"):
            raise ContractError(
                f"objective direction must be 'maximize' or 'minimize', "
                f"got {self.direction!r}")


@dataclass(frozen=True)
class SearchSpace:
    """搜索空间：数值维（闭区间）+ 类别维（枚举）。

    候选合法性在**构造期**判定（``OptimizationCandidate.__post_init__``
    调 ``validate_assignment``）——越界候选根本不允许存在，而不是入 Job
    或 apply 时才发现（§47 Tests First：SearchSpace 越界候选构造期报错）。
    """

    bounds: dict[str, tuple[float, float]] = field(default_factory=dict)
    choices: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.bounds and not self.choices:
            raise ContractError(
                "search space must declare at least one dimension")
        overlap = set(self.bounds) & set(self.choices)
        if overlap:
            raise ContractError(
                f"dimension(s) {sorted(overlap)} declared both numeric and "
                "categorical — a dimension has exactly one kind")
        for name, bound in self.bounds.items():
            if not name:
                raise ContractError("numeric dimension name must be non-empty")
            try:
                lo, hi = bound
            except (TypeError, ValueError) as exc:
                raise ContractError(
                    f"numeric dimension {name!r} must be a (lo, hi) pair, "
                    f"got {bound!r}") from exc
            if not (math.isfinite(lo) and math.isfinite(hi)):
                raise ContractError(
                    f"numeric dimension {name!r} bounds must be finite, "
                    f"got ({lo!r}, {hi!r})")
            if lo > hi:
                raise ContractError(
                    f"numeric dimension {name!r} requires lo <= hi, "
                    f"got ({lo!r}, {hi!r})")
        for name, opts in self.choices.items():
            if not name:
                raise ContractError(
                    "categorical dimension name must be non-empty")
            if not opts:
                raise ContractError(
                    f"categorical dimension {name!r} must offer at least "
                    "one choice")

    def validate_assignment(self, params: dict[str, Any]) -> None:
        """完整赋值校验：维度必须全覆盖、不得夹带未声明维度、逐维在界。"""
        declared = set(self.bounds) | set(self.choices)
        unknown = set(params) - declared
        if unknown:
            raise ContractError(
                f"param(s) {sorted(unknown)} not declared in the search "
                "space — a candidate may not smuggle undeclared dimensions")
        missing = declared - set(params)
        if missing:
            raise ContractError(
                f"candidate params missing declared dimension(s) "
                f"{sorted(missing)}")
        for name, (lo, hi) in self.bounds.items():
            value = params[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ContractError(
                    f"param {name!r} must be numeric, got {value!r}")
            if not (lo <= float(value) <= hi):
                raise ContractError(
                    f"param {name!r}={value!r} is out of bounds "
                    f"[{lo}, {hi}]")
        for name, opts in self.choices.items():
            value = params[name]
            if value not in opts:
                raise ContractError(
                    f"param {name!r}={value!r} is not one of the declared "
                    f"choices {list(opts)}")


@dataclass(frozen=True)
class HumanConfirmation:
    """人点确认的审计留痕（转-4）：谁 / 何时 / 什么身份。

    ``confirmed_at`` 是 ISO 字符串且显式传入——与 ``EvidenceRecord.
    created_at`` 同一理由：默认取 now 会把「构造留痕的时刻」冒充「人点
    确认的时刻」，回填/重放场景下两者不是一回事。
    """

    confirmed_by: str
    confirmed_at: str
    actor_role: str
    note: str = ""

    def __post_init__(self) -> None:
        if not self.confirmed_by:
            raise ContractError(
                "human confirmation: confirmed_by (who) is required")
        if not self.confirmed_at:
            raise ContractError(
                "human confirmation: confirmed_at (when, ISO string) is "
                "required")
        if not self.actor_role:
            raise ContractError(
                "human confirmation: actor_role (in what capacity) is "
                "required")

    def to_dict(self) -> dict:
        return {
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
            "actor_role": self.actor_role,
            "note": self.note,
        }

    @staticmethod
    def from_dict(data: dict) -> "HumanConfirmation":
        try:
            return HumanConfirmation(
                confirmed_by=data["confirmed_by"],
                confirmed_at=data["confirmed_at"],
                actor_role=data["actor_role"],
                note=data.get("note", ""))
        except KeyError as e:
            raise ContractError(
                f"malformed human confirmation: missing field {e}") from e


@dataclass(frozen=True)
class CandidateEvaluation:
    """一次候选求值的结果。``combined`` = Score + Reward 是 ranking 的
    唯一依据（§47 域规则；reward 来自 3B3 纯函数，调用方传入不重算）。"""

    score: float
    reward: float

    def __post_init__(self) -> None:
        for label, value in (("score", self.score), ("reward", self.reward)):
            if not isinstance(value, (int, float)) \
                    or isinstance(value, bool) or not math.isfinite(value):
                raise ContractError(
                    f"evaluation {label} must be a finite number, "
                    f"got {value!r}")

    @property
    def combined(self) -> float:
        return self.score + self.reward


@dataclass(frozen=True)
class OptimizationCandidate:
    """统一候选实体：prompt 变体 / 剧本版本 / 工具 / 路由策略共用。

    ``descriptor`` 复用 ``change_gate.ChangeDescriptor``——四类改动与允许
    层级的映射已在那里定案且构造期校验，这里不重复实现。``search_space``
    内嵌在候选里（自包含，EvidenceRecord 哲学）：构造即校验，越界候选
    不允许存在。``experiment_id`` 是 3D 钩子：None = 不关联实验；空串
    既不是「没有实验」也不是合法实验号，构造期拒绝。
    """

    candidate_id: str
    descriptor: ChangeDescriptor
    search_space: SearchSpace
    params: dict[str, Any]
    payload: dict[str, Any] = field(default_factory=dict)
    experiment_id: str | None = None

    def __post_init__(self) -> None:
        if not self.candidate_id:
            raise ContractError("candidate_id must be non-empty")
        if self.experiment_id is not None and not self.experiment_id:
            raise ContractError(
                "experiment_id must be None (no experiment) or a non-empty "
                "id — an empty string is neither")
        self.search_space.validate_assignment(self.params)


@dataclass(frozen=True)
class AppliedRecord:
    """一次 apply 的完整证据：gate 批文 + 人点确认留痕（可无）。"""

    gate_report: ChangeGateReport
    confirmation: HumanConfirmation | None


class OptimizationJob:
    """一次优化任务的生命周期容器。可变对象，但每一步迁移都有硬闸。"""

    def __init__(self, *, job_id: str, kind: str,
                 objective: OptimizationObjective,
                 search_space: SearchSpace) -> None:
        if not job_id:
            raise ContractError("job_id must be non-empty")
        if not kind:
            raise ContractError(
                "job kind must be non-empty (which optimizer produced this "
                "job — e.g. l_a_threshold / l_b_prompt_variant)")
        self.job_id = job_id
        self.kind = kind
        self.objective = objective
        self.search_space = search_space
        self._status = JobStatus.CREATED
        self._candidates: dict[str, OptimizationCandidate] = {}
        self._evaluations: dict[str, CandidateEvaluation] = {}
        self._failures: dict[str, str] = {}
        self._ranking: tuple[str, ...] | None = None
        self._applied: dict[str, AppliedRecord] = {}

    # ------------------------------------------------------------- 状态机

    @property
    def status(self) -> JobStatus:
        return self._status

    def _transition(self, to: JobStatus) -> None:
        if to not in _ALLOWED_TRANSITIONS[self._status]:
            raise JobStateError(
                f"job {self.job_id!r}: illegal transition "
                f"{self._status.value} -> {to.value}")
        self._status = to

    def _require_status(self, expected: JobStatus, *, action: str) -> None:
        if self._status is not expected:
            raise JobStateError(
                f"job {self.job_id!r}: {action} requires status "
                f"{expected.value!r}, current is {self._status.value!r}")

    def start_search(self) -> None:
        self._transition(JobStatus.SEARCHING)

    def mark_evaluated(self) -> None:
        """searching → evaluated：要求至少一个 candidate 且全部已定案
        （evaluated 或 failed）——「悬着的候选」不允许被静默跳过。"""
        self._require_status(JobStatus.SEARCHING, action="mark_evaluated")
        if not self._candidates:
            raise JobStateError(
                f"job {self.job_id!r}: no candidates were produced — "
                "an empty evaluation phase is not a valid outcome")
        unresolved = [cid for cid in self._candidates
                      if cid not in self._evaluations
                      and cid not in self._failures]
        if unresolved:
            raise JobStateError(
                f"job {self.job_id!r}: candidate(s) {sorted(unresolved)} "
                "have neither an evaluation nor a recorded failure — "
                "resolve them explicitly, silent drops are forbidden")
        self._transition(JobStatus.EVALUATED)

    def rank(self) -> None:
        """evaluated → ranked。Ranking 依据 = Score + Reward；failed
        candidate 不参与。全败时拒绝排名（对零个成功求值排序是伪造
        数据），走 ``close()`` 收尾。平分时按 candidate_id 定序，保证
        确定性。"""
        self._require_status(JobStatus.EVALUATED, action="rank")
        if not self._evaluations:
            raise JobStateError(
                f"job {self.job_id!r}: every candidate failed — a ranking "
                "over zero evaluations would be fabricated; close the job "
                "instead")
        reverse = self.objective.direction == "maximize"
        self._ranking = tuple(sorted(
            self._evaluations,
            key=lambda cid: ((-self._evaluations[cid].combined
                              if reverse else
                              self._evaluations[cid].combined), cid)))
        self._transition(JobStatus.RANKED)

    def close(self) -> None:
        self._transition(JobStatus.CLOSED)

    # -------------------------------------------------------- 候选生命周期

    def add_candidate(self, candidate: OptimizationCandidate) -> None:
        self._require_status(JobStatus.SEARCHING, action="add_candidate")
        if candidate.search_space != self.search_space:
            raise ContractError(
                f"candidate {candidate.candidate_id!r} was constructed "
                "against a different search space than this job's — "
                "its construction-time bounds check proved nothing here")
        if candidate.candidate_id in self._candidates:
            raise ContractError(
                f"duplicate candidate_id {candidate.candidate_id!r}")
        self._candidates[candidate.candidate_id] = candidate

    def _known(self, candidate_id: str) -> OptimizationCandidate:
        try:
            return self._candidates[candidate_id]
        except KeyError:
            raise ContractError(
                f"job {self.job_id!r} has no candidate "
                f"{candidate_id!r}") from None

    def _require_unresolved(self, candidate_id: str) -> None:
        if candidate_id in self._evaluations or candidate_id in self._failures:
            raise ContractError(
                f"candidate {candidate_id!r} is already resolved "
                "(evaluated or failed) — outcomes are written once")

    def record_evaluation(self, candidate_id: str,
                          evaluation: CandidateEvaluation) -> None:
        self._require_status(JobStatus.SEARCHING, action="record_evaluation")
        self._known(candidate_id)
        self._require_unresolved(candidate_id)
        self._evaluations[candidate_id] = evaluation

    def record_failure(self, candidate_id: str, reason: str) -> None:
        """Eval 失败的 candidate 记 failed——必须给原因，不静默丢弃。"""
        self._require_status(JobStatus.SEARCHING, action="record_failure")
        self._known(candidate_id)
        self._require_unresolved(candidate_id)
        if not reason:
            raise ContractError(
                f"candidate {candidate_id!r}: a failure needs a reason — "
                "an unexplained failure is a silent drop with extra steps")
        self._failures[candidate_id] = reason

    # --------------------------------------------------------------- apply

    def mark_applied(self, candidate_id: str, *,
                     gate_report: ChangeGateReport | None,
                     confirmation: HumanConfirmation | None = None) -> None:
        """把一个已排名的 candidate 记为已 apply。

        唯一合法的证据是「``gate_change()`` 产出的、approved=True、且
        descriptor 与本 candidate 匹配」的 ``ChangeGateReport``——三项
        缺一即抛 ``RSIPermissionError``（绕闸是权限违规，必须响，与
        ``guard.py`` 同一失败通道）。``confirmation`` 若有必须是
        ``HumanConfirmation``——裸布尔（二期形态）在这里拒收，这是转-4
        「human_confirmed 无留痕」的修复落点。
        """
        self._require_status(JobStatus.RANKED, action="mark_applied")
        candidate = self._known(candidate_id)
        if candidate_id in self._failures:
            raise ContractError(
                f"candidate {candidate_id!r} failed evaluation "
                f"({self._failures[candidate_id]!r}) — a failed candidate "
                "cannot be applied, whatever report is presented")
        if not isinstance(gate_report, ChangeGateReport) \
                or not gate_report.approved:
            raise RSIPermissionError(
                f"candidate {candidate_id!r} may only be applied with an "
                "approved gate_change() report — gate_change() is the one "
                "and only admission path (3C0-1 domain rule), there is no "
                "direct apply")
        if gate_report.descriptor.change_type is not \
                candidate.descriptor.change_type \
                or gate_report.descriptor.target != candidate.descriptor.target:
            raise RSIPermissionError(
                f"gate report (change_type="
                f"{gate_report.descriptor.change_type.value!r}, target="
                f"{gate_report.descriptor.target!r}) does not match "
                f"candidate {candidate_id!r} (change_type="
                f"{candidate.descriptor.change_type.value!r}, target="
                f"{candidate.descriptor.target!r}) — an approval for one "
                "change is not an approval for another")
        if confirmation is not None \
                and not isinstance(confirmation, HumanConfirmation):
            raise ContractError(
                "confirmation must be a HumanConfirmation (who/when/role "
                "audit record) or None — a bare bool carries no audit "
                "trail (转-4)")
        if candidate_id in self._applied:
            raise ContractError(
                f"candidate {candidate_id!r} is already applied")
        self._applied[candidate_id] = AppliedRecord(
            gate_report=gate_report, confirmation=confirmation)

    # ------------------------------------------------------------- 只读视图

    @property
    def candidates(self) -> tuple[OptimizationCandidate, ...]:
        return tuple(self._candidates.values())

    @property
    def ranking(self) -> tuple[
            tuple[OptimizationCandidate, CandidateEvaluation], ...] | None:
        """排名（好→差）。未 rank 过为 ``None``——「还没排」与「排出来
        是空」必须可区分。"""
        if self._ranking is None:
            return None
        return tuple((self._candidates[cid], self._evaluations[cid])
                     for cid in self._ranking)

    def rank_of(self, candidate_id: str) -> int | None:
        """1 起算的名次；failed/未排名返回 ``None``。"""
        if self._ranking is None or candidate_id not in self._ranking:
            return None
        return self._ranking.index(candidate_id) + 1

    def evaluation_of(self, candidate_id: str) -> CandidateEvaluation | None:
        self._known(candidate_id)
        return self._evaluations.get(candidate_id)

    def failure_of(self, candidate_id: str) -> str | None:
        self._known(candidate_id)
        return self._failures.get(candidate_id)

    def applied_record(self, candidate_id: str) -> AppliedRecord | None:
        self._known(candidate_id)
        return self._applied.get(candidate_id)
