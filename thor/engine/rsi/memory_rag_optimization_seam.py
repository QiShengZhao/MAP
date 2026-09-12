"""Scoped, offline-only 3C5 Memory/RAG optimization seam.

This adapter deliberately stops at a human-approved *shadow* receipt.  Runner
already accepts an injected ``ContextStrategy`` but has no safe dynamic
retrieval-k/threshold authority; this module must not invent one or alter live
traffic.  It instead translates the existing ``retrieval.result`` signal shape
into strict, secret-free evidence, evaluates the established offline optimizers,
and produces an auditable draft that a separate deployment authority may later
consume.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from numbers import Real
from typing import Any, Mapping

from thor.engine.harness.context import ContextMaterial, MemoryItem
from thor.engine.rsi.context_optimizer import ContextOptimizer, ContextReplay
from thor.engine.rsi.memory_rag_optimizer import MemoryRAGOptimizer, RetrievalReplay
from thor.engine.contracts import EvalSuite
from thor.engine.eval.change_gate import (ChangeDescriptor, ChangeGateReport,
                                           ChangeType, gate_change)
from thor.engine.eval.runner import Decider
from thor.engine.rsi.levels import SelfImproveLevel


class MemoryRAGOptimizationError(ValueError):
    """Stable, secret-free error at the offline optimization boundary."""


_RANKING = "pinned_confidence_recency_v1"
# Phase 4: relax the single ranking constant to a whitelist so the gate
# can govern a strategy swap (lexical → semantica).  The lexical ranking
# sorts by pinned/confidence/recency; the semantica ranking sorts by
# embedding similarity score descending.
_RANKING_WHITELIST = frozenset({
    "pinned_confidence_recency_v1",
    "semantica_similarity_v1",
})
_STRATEGY_WHITELIST = frozenset({
    "lexical_v1",
    "semantica_v1",
})
_ROLES = frozenset({"memory_rag_reviewer"})
_IDENTITY_LIMIT = 128
_HEX = frozenset("0123456789abcdef")
_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")
_RUNNER_RETRIEVAL_FIELDS = frozenset({
    "tool_call_id", "query", "scope", "cached", "count", "memory_ids", "scores",
})
_REVIEW_MAX_AGE_SECONDS = 3600
_REVIEW_FUTURE_SKEW_SECONDS = 60


def _identity(value: Any, name: str, *, limit: int = _IDENTITY_LIMIT) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise MemoryRAGOptimizationError(f"{name} is invalid")
    lowered = value.lower()
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise MemoryRAGOptimizationError(f"{name} is invalid")
    return value


def _finite(value: Any, name: str, *, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(float(value)):
        raise MemoryRAGOptimizationError(f"{name} is invalid")
    number = float(value)
    if number < low or number > high:
        raise MemoryRAGOptimizationError(f"{name} is invalid")
    return number


def _aware(value: Any, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise MemoryRAGOptimizationError(f"{name} is invalid")
    return value.astimezone(timezone.utc)


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise MemoryRAGOptimizationError("optimization evidence is invalid") from None


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RetrievalPolicy:
    k: int
    threshold: float
    context_budget_tokens: int
    ranking: str = _RANKING
    strategy: str = "lexical_v1"

    def __post_init__(self) -> None:
        if type(self.k) is not int or not 1 <= self.k <= 64:
            raise MemoryRAGOptimizationError("retrieval k is invalid")
        object.__setattr__(self, "threshold", _finite(self.threshold, "retrieval threshold", low=0, high=1))
        if type(self.context_budget_tokens) is not int or not 128 <= self.context_budget_tokens <= 32768:
            raise MemoryRAGOptimizationError("context budget is invalid")
        if self.ranking not in _RANKING_WHITELIST:
            raise MemoryRAGOptimizationError("retrieval ranking is invalid")
        if self.strategy not in _STRATEGY_WHITELIST:
            raise MemoryRAGOptimizationError("retrieval strategy is invalid")


@dataclass(frozen=True)
class RetrievalEvidenceReceipt:
    """Secret-free projection of Runner's current ``retrieval.result`` event."""

    tenant_id: str
    env: str
    run_id: str
    event_id: str
    tool_call_id: str
    query_sha256: str
    scope_sha256: str
    memory_ids: tuple[str, ...]
    scores: tuple[float, ...]
    cached: bool
    source_fingerprint: str
    observed_at: datetime

    def __post_init__(self) -> None:
        for name in ("tenant_id", "run_id", "event_id", "tool_call_id"):
            object.__setattr__(self, name, _identity(getattr(self, name), name))
        if self.env not in {"sim", "prod"}:
            raise MemoryRAGOptimizationError("evidence scope is invalid")
        for name in ("query_sha256", "scope_sha256", "source_fingerprint"):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) != 64 or any(char not in _HEX for char in value):
                raise MemoryRAGOptimizationError("evidence is invalid")
        if type(self.memory_ids) is not tuple or not self.memory_ids:
            raise MemoryRAGOptimizationError("evidence is invalid")
        ids = tuple(_identity(value, "memory id") for value in self.memory_ids)
        if len(set(ids)) != len(ids):
            raise MemoryRAGOptimizationError("evidence is invalid")
        if type(self.scores) is not tuple or len(self.scores) != len(ids):
            raise MemoryRAGOptimizationError("evidence is invalid")
        scores = tuple(_finite(value, "evidence score", low=0, high=1) for value in self.scores)
        if type(self.cached) is not bool:
            raise MemoryRAGOptimizationError("evidence is invalid")
        object.__setattr__(self, "memory_ids", ids)
        object.__setattr__(self, "scores", scores)
        expected_source = _digest({
            "tool_call_id": self.tool_call_id, "query_sha256": self.query_sha256,
            "scope_sha256": self.scope_sha256, "cached": self.cached,
            "memory_ids": self.memory_ids, "scores": self.scores,
        })
        if self.source_fingerprint != expected_source:
            raise MemoryRAGOptimizationError("evidence is invalid")
        object.__setattr__(self, "observed_at", _aware(self.observed_at, "evidence time"))

    @classmethod
    def from_runner_event(cls, *, tenant_id: str, env: str, run_id: str,
                          event_id: str, payload: Mapping[str, Any],
                          observed_at: datetime) -> "RetrievalEvidenceReceipt":
        if type(payload) is not dict or frozenset(payload) != _RUNNER_RETRIEVAL_FIELDS:
            raise MemoryRAGOptimizationError("evidence is invalid")
        query = payload.get("query")
        if not isinstance(query, str) or not query or len(query) > 4096:
            raise MemoryRAGOptimizationError("evidence is invalid")
        if type(payload["cached"]) is not bool or type(payload["count"]) is not int:
            raise MemoryRAGOptimizationError("evidence is invalid")
        if (type(payload["memory_ids"]) is not list or type(payload["scores"]) is not list or
                payload["count"] != len(payload["memory_ids"]) or
                len(payload["memory_ids"]) != len(payload["scores"])):
            raise MemoryRAGOptimizationError("evidence is invalid")
        # scope and query can reveal user context.  Bind their hashes only.
        return cls(
            tenant_id=tenant_id, env=env, run_id=run_id, event_id=event_id,
            tool_call_id=payload["tool_call_id"], query_sha256=_sha(query),
            scope_sha256=_sha(repr(payload["scope"])),
            memory_ids=tuple(payload["memory_ids"]), scores=tuple(payload["scores"]),
            cached=payload["cached"], source_fingerprint=_digest({
                "tool_call_id": payload["tool_call_id"], "query_sha256": _sha(query),
                "scope_sha256": _sha(repr(payload["scope"])), "cached": payload["cached"],
                "memory_ids": payload["memory_ids"], "scores": payload["scores"],
            }), observed_at=observed_at)


@dataclass(frozen=True)
class RetrievalReplayLabel:
    evidence_id: str
    tenant_id: str
    env: str
    run_id: str
    relevant_ids: frozenset[str]
    reward: float
    label_authority: str
    labeled_at: datetime

    def __post_init__(self) -> None:
        for name in ("evidence_id", "tenant_id", "run_id", "label_authority"):
            object.__setattr__(self, name, _identity(getattr(self, name), name))
        if self.env not in {"sim", "prod"} or type(self.relevant_ids) is not frozenset or not self.relevant_ids:
            raise MemoryRAGOptimizationError("replay label is invalid")
        object.__setattr__(self, "relevant_ids",
                           frozenset(_identity(value, "relevant id") for value in self.relevant_ids))
        object.__setattr__(self, "reward", _finite(self.reward, "replay reward", low=-1, high=1))
        object.__setattr__(self, "labeled_at", _aware(self.labeled_at, "label time"))


def _context_digest(replay: ContextReplay) -> str:
    if type(replay) is not ContextReplay or type(replay.material) is not ContextMaterial:
        raise MemoryRAGOptimizationError("context evidence is invalid")
    material = replay.material
    if type(material.memory_items) is not tuple or any(type(item) is not MemoryItem for item in material.memory_items):
        raise MemoryRAGOptimizationError("context evidence is invalid")
    if type(replay.expected_memory_ids) is not tuple:
        raise MemoryRAGOptimizationError("context evidence is invalid")
    return _digest({
        "system_sha256": _sha(material.system_prompt),
        "objective": material.objective, "signals": material.signals,
        "memories": [{"id": item.id, "content_sha256": _sha(item.content),
                      "confidence": item.confidence, "pinned": item.pinned,
                      "recency_rank": item.recency_rank} for item in material.memory_items],
        "expected_ids": replay.expected_memory_ids, "reward": replay.reward,
    })


@dataclass(frozen=True)
class ContextReplayEvidence:
    evidence_id: str
    tenant_id: str
    env: str
    replay: ContextReplay
    authority: str
    observed_at: datetime

    def __post_init__(self) -> None:
        for name in ("evidence_id", "tenant_id", "authority"):
            object.__setattr__(self, name, _identity(getattr(self, name), name))
        if self.env not in {"sim", "prod"}:
            raise MemoryRAGOptimizationError("context evidence scope is invalid")
        _context_digest(self.replay)
        object.__setattr__(self, "observed_at", _aware(self.observed_at, "context evidence time"))


@dataclass(frozen=True)
class EvidenceVerificationReceipt:
    """Result from an independently injected offline-evidence authority."""

    tenant_id: str
    env: str
    evidence_fingerprint: str
    authority: str
    authority_version: str
    verified: bool
    verified_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id, "evidence tenant"))
        if self.env not in {"sim", "prod"} or self.verified is not True:
            raise MemoryRAGOptimizationError("evidence authority is invalid")
        for name in ("evidence_fingerprint",):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) != 64 or any(char not in _HEX for char in value):
                raise MemoryRAGOptimizationError("evidence authority is invalid")
        for name in ("authority", "authority_version"):
            object.__setattr__(self, name, _identity(getattr(self, name), name))
        object.__setattr__(self, "verified_at", _aware(self.verified_at, "evidence verification time"))


@dataclass(frozen=True)
class MemoryRAGOptimizationRequest:
    request_id: str
    tenant_id: str
    env: str
    baseline: RetrievalPolicy
    ks: tuple[int, ...]
    thresholds: tuple[float, ...]
    context_budgets: tuple[int, ...]
    retrieval_evidence: tuple[RetrievalEvidenceReceipt, ...]
    replay_labels: tuple[RetrievalReplayLabel, ...]
    context_evidence: tuple[ContextReplayEvidence, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _identity(self.request_id, "request id"))
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id, "tenant id"))
        if self.env not in {"sim", "prod"} or type(self.baseline) is not RetrievalPolicy:
            raise MemoryRAGOptimizationError("optimization scope is invalid")
        for values, name in ((self.ks, "retrieval k"), (self.thresholds, "retrieval threshold"),
                             (self.context_budgets, "context budget")):
            if type(values) is not tuple or not values:
                raise MemoryRAGOptimizationError(f"{name} is invalid")
        object.__setattr__(self, "ks", tuple(RetrievalPolicy(k=value, threshold=0,
                               context_budget_tokens=128).k for value in self.ks))
        object.__setattr__(self, "thresholds", tuple(_finite(value, "retrieval threshold", low=0, high=1)
                                                       for value in self.thresholds))
        object.__setattr__(self, "context_budgets", tuple(RetrievalPolicy(
            k=1, threshold=0, context_budget_tokens=value).context_budget_tokens
            for value in self.context_budgets))
        for values, expected, name in ((self.retrieval_evidence, RetrievalEvidenceReceipt, "evidence"),
                                       (self.replay_labels, RetrievalReplayLabel, "replay label"),
                                       (self.context_evidence, ContextReplayEvidence, "context evidence")):
            if type(values) is not tuple or not values or any(type(value) is not expected for value in values):
                raise MemoryRAGOptimizationError(f"{name} is required")


@dataclass(frozen=True)
class MemoryRAGDraft:
    request_id: str
    tenant_id: str
    env: str
    baseline: RetrievalPolicy
    candidate: RetrievalPolicy
    baseline_retrieval_score: float
    candidate_retrieval_score: float
    baseline_context_score: float
    candidate_context_score: float
    replay_count: int
    candidate_fingerprint: str
    lineage_fingerprint: str
    mode: str = "draft"


@dataclass(frozen=True)
class MemoryRAGGateReceipt:
    gate_id: str
    tenant_id: str
    env: str
    candidate_fingerprint: str
    approved: bool
    canonical_reason: str
    canonical_report_fingerprint: str
    eval_suite_id: str
    held_out_included: bool
    issued_at: datetime
    # This is an object-identity capability, not an authority token.  It is
    # intentionally not serializable or comparable: the actual canonical
    # ChangeGateReport stays private in this service's in-memory record.
    _capability: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "gate_id", _identity(self.gate_id, "gate id"))
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id, "gate tenant"))
        if self.env not in {"sim", "prod"} or type(self.approved) is not bool:
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        if self.canonical_reason not in {"approved", "human_review_required", "eval_gate_failed"}:
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        for name in ("candidate_fingerprint", "canonical_report_fingerprint"):
            value = getattr(self, name)
            if not isinstance(value, str) or len(value) != 64 or any(char not in _HEX for char in value):
                raise MemoryRAGOptimizationError("canonical gate is invalid")
        object.__setattr__(self, "eval_suite_id", _identity(self.eval_suite_id, "eval suite id"))
        if self.held_out_included is not True:
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        object.__setattr__(self, "issued_at", _aware(self.issued_at, "gate time"))


@dataclass(frozen=True)
class HumanReviewReceipt:
    approval_ref: str
    reviewer_id: str
    role: str
    tenant_id: str
    env: str
    candidate_fingerprint: str
    approved: bool
    reviewed_at: datetime

    def __post_init__(self) -> None:
        for name in ("approval_ref", "reviewer_id"):
            object.__setattr__(self, name, _identity(getattr(self, name), name))
        if self.role not in _ROLES or self.env not in {"sim", "prod"} or type(self.approved) is not bool:
            raise MemoryRAGOptimizationError("review is invalid")
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id, "review tenant"))
        if (not isinstance(self.candidate_fingerprint, str) or len(self.candidate_fingerprint) != 64 or
                any(char not in _HEX for char in self.candidate_fingerprint)):
            raise MemoryRAGOptimizationError("review is invalid")
        object.__setattr__(self, "reviewed_at", _aware(self.reviewed_at, "review time"))


@dataclass(frozen=True)
class MemoryRAGShadowReceipt:
    approval_ref: str
    tenant_id: str
    env: str
    candidate_fingerprint: str
    baseline: RetrievalPolicy
    candidate: RetrievalPolicy
    mode: str = "shadow"
    applied_to_runner: bool = False


@dataclass(frozen=True)
class _CanonicalGateRecord:
    """Private binding of an issued projection to the real gate decision."""

    draft: MemoryRAGDraft
    review: HumanReviewReceipt
    receipt: MemoryRAGGateReceipt
    report: ChangeGateReport
    binding_fingerprint: str
    capability: object


@dataclass(frozen=True)
class MemoryRAGRollbackReceipt:
    rollback_id: str
    tenant_id: str
    env: str
    candidate_fingerprint: str
    restored_policy: RetrievalPolicy
    mode: str = "draft"
    applied_to_runner: bool = False


class MemoryRAGOptimizationService:
    """Offline candidate authority with canonical eval gating, never deployment."""

    def __init__(self, *, evidence_authority: Any, suite: EvalSuite, decider: Decider,
                 clock: Any = lambda: datetime.now(timezone.utc),
                 max_review_age_seconds: int = _REVIEW_MAX_AGE_SECONDS,
                 max_future_skew_seconds: int = _REVIEW_FUTURE_SKEW_SECONDS) -> None:
        if (not callable(getattr(evidence_authority, "verify", None)) or
                type(suite) is not EvalSuite or not callable(decider) or not callable(clock) or
                type(max_review_age_seconds) is not int or max_review_age_seconds < 0 or
                type(max_future_skew_seconds) is not int or max_future_skew_seconds < 0):
            raise MemoryRAGOptimizationError("optimization evidence authority is required")
        self.evidence_authority = evidence_authority
        self.suite = suite
        self.decider = decider
        self.clock = clock
        self.max_review_age_seconds = max_review_age_seconds
        self.max_future_skew_seconds = max_future_skew_seconds
        self._requests: dict[str, tuple[str, MemoryRAGDraft]] = {}
        self._gates: dict[str, _CanonicalGateRecord] = {}
        self._reviews: dict[str, tuple[object, HumanReviewReceipt, MemoryRAGShadowReceipt]] = {}
        self._rollbacks: dict[str, MemoryRAGRollbackReceipt] = {}

    @staticmethod
    def _evidence_fingerprint(request: MemoryRAGOptimizationRequest) -> str:
        return _digest({
            "tenant_id": request.tenant_id, "env": request.env,
            "retrieval": [{"event_id": item.event_id, "scope": [item.tenant_id, item.env, item.run_id],
                           "source": item.source_fingerprint} for item in request.retrieval_evidence],
            "labels": [{"event_id": item.evidence_id, "scope": [item.tenant_id, item.env, item.run_id],
                        "relevant": sorted(item.relevant_ids), "reward": item.reward,
                        "authority": item.label_authority,
                        "labeled_at": item.labeled_at.isoformat()} for item in request.replay_labels],
            "context": [{"id": item.evidence_id, "scope": [item.tenant_id, item.env],
                         "digest": _context_digest(item.replay), "authority": item.authority,
                         "observed_at": item.observed_at.isoformat()}
                        for item in request.context_evidence],
        })

    async def _verify_evidence(self, request: MemoryRAGOptimizationRequest) -> None:
        fingerprint = self._evidence_fingerprint(request)
        try:
            value = self.evidence_authority.verify(
                tenant_id=request.tenant_id, env=request.env,
                evidence_fingerprint=fingerprint)
            if inspect.isawaitable(value):
                value = await value
        except Exception:
            raise MemoryRAGOptimizationError("optimization evidence authority unavailable") from None
        if type(value) is not EvidenceVerificationReceipt or (
                value.tenant_id != request.tenant_id or value.env != request.env or
                value.evidence_fingerprint != fingerprint or value.verified is not True):
            raise MemoryRAGOptimizationError("optimization evidence authority rejected")

    @staticmethod
    def _request_fingerprint(request: MemoryRAGOptimizationRequest) -> str:
        return _digest({
            "request_id": request.request_id, "tenant_id": request.tenant_id, "env": request.env,
            "baseline": request.baseline.__dict__, "ks": request.ks, "thresholds": request.thresholds,
            "context_budgets": request.context_budgets,
            "retrieval": [{"event_id": item.event_id, "scope": [item.tenant_id, item.env, item.run_id],
                           "source": item.source_fingerprint} for item in request.retrieval_evidence],
            "labels": [{"event_id": item.evidence_id, "scope": [item.tenant_id, item.env, item.run_id],
                        "relevant": sorted(item.relevant_ids), "reward": item.reward,
                        "authority": item.label_authority} for item in request.replay_labels],
            "context": [{"id": item.evidence_id, "scope": [item.tenant_id, item.env],
                         "digest": _context_digest(item.replay), "authority": item.authority}
                        for item in request.context_evidence],
        })

    @staticmethod
    def _scoped_replays(request: MemoryRAGOptimizationRequest) -> tuple[RetrievalReplay, ...]:
        evidence_by_id = {item.event_id: item for item in request.retrieval_evidence}
        if len(evidence_by_id) != len(request.retrieval_evidence):
            raise MemoryRAGOptimizationError("evidence is invalid")
        labels_by_id = {item.evidence_id: item for item in request.replay_labels}
        if set(evidence_by_id) != set(labels_by_id):
            raise MemoryRAGOptimizationError("evidence is invalid")
        rows: list[RetrievalReplay] = []
        for evidence_id, evidence in evidence_by_id.items():
            label = labels_by_id[evidence_id]
            if ((evidence.tenant_id, evidence.env) != (request.tenant_id, request.env) or
                    (label.tenant_id, label.env, label.run_id) !=
                    (request.tenant_id, request.env, evidence.run_id) or
                    not label.relevant_ids <= set(evidence.memory_ids)):
                raise MemoryRAGOptimizationError("evidence scope is invalid")
            # Revalidate frozen instances defensively: callers can bypass dataclass
            # immutability with object.__setattr__.
            try:
                RetrievalEvidenceReceipt(**evidence.__dict__)
                RetrievalReplayLabel(**label.__dict__)
            except MemoryRAGOptimizationError:
                raise MemoryRAGOptimizationError("evidence is invalid") from None
            rows.append(RetrievalReplay(evidence.scores, label.relevant_ids,
                                        evidence.memory_ids, label.reward))
        return tuple(rows)

    @staticmethod
    def _context_replays(request: MemoryRAGOptimizationRequest) -> tuple[ContextReplay, ...]:
        rows: list[ContextReplay] = []
        for evidence in request.context_evidence:
            if (evidence.tenant_id, evidence.env) != (request.tenant_id, request.env):
                raise MemoryRAGOptimizationError("context evidence scope is invalid")
            try:
                ContextReplayEvidence(**evidence.__dict__)
            except MemoryRAGOptimizationError:
                raise MemoryRAGOptimizationError("context evidence is invalid") from None
            rows.append(evidence.replay)
        return tuple(rows)

    async def propose(self, request: MemoryRAGOptimizationRequest) -> MemoryRAGDraft:
        if type(request) is not MemoryRAGOptimizationRequest:
            raise MemoryRAGOptimizationError("optimization request is invalid")
        fingerprint = self._request_fingerprint(request)
        prior = self._requests.get(request.request_id)
        if prior is not None:
            if prior[0] != fingerprint:
                raise MemoryRAGOptimizationError("optimization request conflicts")
            return prior[1]
        retrieval_rows = self._scoped_replays(request)
        context_rows = self._context_replays(request)
        await self._verify_evidence(request)
        retrieval = MemoryRAGOptimizer().replay(
            retrieval_rows, ks=tuple(sorted(set(request.ks + (request.baseline.k,)))),
            thresholds=tuple(sorted(set(request.thresholds + (request.baseline.threshold,)))))
        context = ContextOptimizer().replay(
            context_rows, budgets=tuple(sorted(set(request.context_budgets +
                                                 (request.baseline.context_budget_tokens,)))))
        baseline_retrieval = next((item for item in retrieval
                                   if item.k == request.baseline.k and
                                   item.threshold == request.baseline.threshold), None)
        baseline_context = next((item for item in context
                                 if item.max_tokens == request.baseline.context_budget_tokens), None)
        if baseline_retrieval is None or baseline_context is None:
            raise MemoryRAGOptimizationError("baseline is invalid")
        selected_retrieval, selected_context = retrieval[0], context[0]
        candidate = RetrievalPolicy(k=selected_retrieval.k, threshold=selected_retrieval.threshold,
                                    context_budget_tokens=selected_context.max_tokens,
                                    strategy=request.baseline.strategy,
                                    ranking=request.baseline.ranking)
        lineage = _digest({"request": fingerprint, "ranking": candidate.ranking,
                           "strategy": candidate.strategy,
                           "retrieval_replays": len(retrieval_rows),
                           "context_replays": len(context_rows)})
        candidate_fingerprint = _digest({"scope": [request.tenant_id, request.env],
                                         "baseline": request.baseline.__dict__,
                                         "candidate": candidate.__dict__, "lineage": lineage})
        draft = MemoryRAGDraft(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            baseline=request.baseline, candidate=candidate,
            baseline_retrieval_score=baseline_retrieval.score,
            candidate_retrieval_score=selected_retrieval.score,
            baseline_context_score=baseline_context.score,
            candidate_context_score=selected_context.score,
            replay_count=len(retrieval_rows), candidate_fingerprint=candidate_fingerprint,
            lineage_fingerprint=lineage)
        self._requests[request.request_id] = (fingerprint, draft)
        return draft

    @staticmethod
    def _review_fingerprint(review: HumanReviewReceipt) -> str:
        return _digest({
            "approval_ref": review.approval_ref, "reviewer_id": review.reviewer_id,
            "role": review.role, "scope": [review.tenant_id, review.env],
            "candidate_fingerprint": review.candidate_fingerprint,
            "approved": review.approved, "reviewed_at": review.reviewed_at.isoformat(),
        })

    @staticmethod
    def _report_fingerprint(report: ChangeGateReport) -> str:
        """Secret-free projection of the *actual* canonical report.

        A Memory/RAG retrieval/context composition change uses ``PLAYBOOK L-C``
        for k/threshold/budget tuning, or ``RETRIEVAL_STRATEGY L-C`` for a
        strategy swap (lexical → semantica).  Both require L-C's mandatory
        independent human review.
        """
        if type(report) is not ChangeGateReport or type(report.approved) is not bool:
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        descriptor = report.descriptor
        if (type(descriptor) is not ChangeDescriptor or
                descriptor.change_type not in (
                    ChangeType.PLAYBOOK, ChangeType.RETRIEVAL_STRATEGY) or
                descriptor.rsi_level is not SelfImproveLevel.L_C):
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        eval_report = report.eval_report
        if eval_report is None:
            eval_projection: dict[str, Any] | None = None
        else:
            # Case IDs/outcomes and aggregate counts bind held-out execution
            # without retaining decisions, prompts, memory content, or tools.
            eval_projection = {
                "suite_id": eval_report.suite_id,
                "gate_passed": eval_report.gate_passed,
                "visible_count": eval_report.visible_count,
                "held_out_count": eval_report.held_out_count,
                "results": [{"case_id": item.case_id, "held_out": item.held_out,
                             "passed": item.passed} for item in eval_report.results],
            }
        return _digest({
            "approved": report.approved, "reason": report.reason,
            "descriptor": {"change_type": descriptor.change_type.value,
                           "rsi_level": descriptor.rsi_level.value,
                           "target": descriptor.target, "description": descriptor.description},
            "eval": eval_projection,
        })

    def _validate_review(self, review: HumanReviewReceipt,
                         draft: MemoryRAGDraft) -> tuple[HumanReviewReceipt, datetime]:
        if type(review) is not HumanReviewReceipt:
            raise MemoryRAGOptimizationError("review is invalid")
        try:
            # Reconstruct to detect mutations via object.__setattr__.
            HumanReviewReceipt(**review.__dict__)
        except (MemoryRAGOptimizationError, TypeError):
            raise MemoryRAGOptimizationError("review is invalid") from None
        if (review.tenant_id, review.env, review.candidate_fingerprint) != \
                (draft.tenant_id, draft.env, draft.candidate_fingerprint):
            raise MemoryRAGOptimizationError("review scope is invalid")
        now = _aware(self.clock(), "gate time")
        delta = (review.reviewed_at - now).total_seconds()
        if delta > self.max_future_skew_seconds or -delta > self.max_review_age_seconds:
            raise MemoryRAGOptimizationError("review is expired")
        return review, now

    async def gate(self, *, gate_id: str, draft: MemoryRAGDraft,
                   review: HumanReviewReceipt) -> MemoryRAGGateReceipt:
        gate_id = _identity(gate_id, "gate id")
        if type(draft) is not MemoryRAGDraft or draft.mode != "draft":
            raise MemoryRAGOptimizationError("draft is invalid")
        stored_request = self._requests.get(draft.request_id)
        if stored_request is None or stored_request[1] is not draft:
            raise MemoryRAGOptimizationError("draft is invalid")
        review, now = self._validate_review(review, draft)
        binding = _digest({"candidate_fingerprint": draft.candidate_fingerprint,
                           "review": self._review_fingerprint(review)})
        prior = self._gates.get(gate_id)
        if prior is not None:
            if prior.binding_fingerprint != binding or prior.draft is not draft:
                raise MemoryRAGOptimizationError("gate conflicts")
            return prior.receipt
        # Phase 4: a strategy swap (lexical → semantica) is a structurally
        # different change from k/threshold/budget tuning — use a distinct
        # ChangeType so the audit trail can distinguish them.
        _change_type = (ChangeType.RETRIEVAL_STRATEGY
                        if draft.candidate.strategy != draft.baseline.strategy
                        else ChangeType.PLAYBOOK)
        descriptor = ChangeDescriptor(
            change_type=_change_type, rsi_level=SelfImproveLevel.L_C,
            target=f"memory-rag:{draft.candidate_fingerprint}",
            description="Memory/RAG retrieval and context composition candidate")
        try:
            report = await gate_change(descriptor, self.suite, self.decider,
                                       human_approved=review.approved)
            report_fingerprint = self._report_fingerprint(report)
        except MemoryRAGOptimizationError:
            raise
        except Exception:
            raise MemoryRAGOptimizationError("canonical gate unavailable") from None
        if report.descriptor != descriptor or (
                report.eval_report is not None and report.eval_report.suite_id != self.suite.id):
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        # ``gate_change`` is the sole route and always asks run_suite for
        # held-out cases.  A positive L-C report without that full suite is
        # therefore structurally invalid even if a future wrapper is changed.
        if report.approved is True and (report.eval_report is None or
                                        len(report.eval_report.results) != len(self.suite.cases)):
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        capability = object()
        receipt = MemoryRAGGateReceipt(
            gate_id=gate_id, tenant_id=draft.tenant_id, env=draft.env,
            candidate_fingerprint=draft.candidate_fingerprint, approved=report.approved,
            canonical_reason=report.reason, canonical_report_fingerprint=report_fingerprint,
            eval_suite_id=self.suite.id, held_out_included=True, issued_at=now,
            _capability=capability)
        self._gates[gate_id] = _CanonicalGateRecord(
            draft=draft, review=review, receipt=receipt, report=report,
            binding_fingerprint=binding, capability=capability)
        return receipt

    async def approve(self, *, gate: MemoryRAGGateReceipt,
                      review: HumanReviewReceipt) -> MemoryRAGShadowReceipt:
        if type(gate) is not MemoryRAGGateReceipt or type(review) is not HumanReviewReceipt:
            raise MemoryRAGOptimizationError("review is invalid")
        record = self._gates.get(gate.gate_id)
        if (record is None or record.receipt is not gate or record.review is not review or
                gate._capability is not record.capability or
                gate.canonical_report_fingerprint != self._report_fingerprint(record.report)):
            raise MemoryRAGOptimizationError("canonical gate is invalid")
        if gate.approved is not True or record.report.approved is not True or review.approved is not True:
            raise MemoryRAGOptimizationError("review is not approved")
        if (review.tenant_id, review.env, review.candidate_fingerprint) != \
                (gate.tenant_id, gate.env, gate.candidate_fingerprint):
            raise MemoryRAGOptimizationError("review scope is invalid")
        draft = record.draft
        prior = self._reviews.get(review.approval_ref)
        if prior is not None:
            if prior[0] is not record.capability or prior[1] is not review:
                raise MemoryRAGOptimizationError("review conflicts")
            return prior[2]
        shadow = MemoryRAGShadowReceipt(
            approval_ref=review.approval_ref, tenant_id=gate.tenant_id, env=gate.env,
            candidate_fingerprint=gate.candidate_fingerprint, baseline=draft.baseline,
            candidate=draft.candidate)
        self._reviews[review.approval_ref] = (record.capability, review, shadow)
        return shadow

    async def rollback(self, *, rollback_id: str,
                       shadow: MemoryRAGShadowReceipt) -> MemoryRAGRollbackReceipt:
        rollback_id = _identity(rollback_id, "rollback id")
        if type(shadow) is not MemoryRAGShadowReceipt or shadow.mode != "shadow" or \
                shadow.applied_to_runner is not False:
            raise MemoryRAGOptimizationError("shadow receipt is invalid")
        stored_shadow = self._reviews.get(shadow.approval_ref)
        if stored_shadow is None or stored_shadow[2] is not shadow:
            raise MemoryRAGOptimizationError("shadow receipt is invalid")
        prior = self._rollbacks.get(rollback_id)
        if prior is not None:
            if prior.candidate_fingerprint != shadow.candidate_fingerprint:
                raise MemoryRAGOptimizationError("rollback conflicts")
            return prior
        receipt = MemoryRAGRollbackReceipt(
            rollback_id=rollback_id, tenant_id=shadow.tenant_id, env=shadow.env,
            candidate_fingerprint=shadow.candidate_fingerprint,
            restored_policy=shadow.baseline)
        self._rollbacks[rollback_id] = receipt
        return receipt


__all__ = [
    "ContextReplayEvidence", "HumanReviewReceipt", "MemoryRAGDraft",
    "EvidenceVerificationReceipt",
    "MemoryRAGGateReceipt", "MemoryRAGOptimizationError", "MemoryRAGOptimizationRequest",
    "MemoryRAGOptimizationService", "MemoryRAGRollbackReceipt", "MemoryRAGShadowReceipt",
    "RetrievalEvidenceReceipt", "RetrievalPolicy", "RetrievalReplayLabel",
]
