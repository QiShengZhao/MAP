"""Controlled L4 promotion orchestration (3G3-1/3G3-2).

This module is intentionally an adapter boundary.  It does not create a
registry, experiment store, scheduler, or production client.  Policy inputs,
scope authorization, promotion, rollback, downgrade, and human recovery are
all injected.  L5 is represented as a closed policy value but can never be
enabled by this service.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from numbers import Real
from typing import Any, Awaitable, Callable, Mapping


VALID_ENVS = frozenset({"sim", "prod"})
VALID_LEVELS = frozenset({"L4", "L5"})
VALID_ROLES = frozenset({"human_reviewer", "merchant_admin", "release_manager"})
L5_ENABLED = False


class PromotionError(ValueError):
    """Invalid promotion input or unavailable authority."""


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PromotionError(f"{name} is required")
    return value.strip()


def _utc(value: datetime | None = None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        raise PromotionError("timestamp must be a datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _positive(value: Any, name: str) -> float:
    if (isinstance(value, bool) or not isinstance(value, Real) or
            not math.isfinite(float(value)) or float(value) <= 0):
        raise PromotionError(f"{name} must be positive")
    return float(value)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in sorted(value.items(), key=lambda x: str(x[0]))}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


_SECRET_MARKERS = ("token", "password", "secret", "credential", "authorization", "api_key")


def _safe(value: Any) -> Any:
    value = _jsonable(value)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key).lower().replace("-", "_")
            result[key] = "[REDACTED]" if any(marker in key_text for marker in _SECRET_MARKERS) else _safe(item)
        return result
    if isinstance(value, list):
        return [_safe(item) for item in value]
    if isinstance(value, str) and any(marker in value.lower() for marker in _SECRET_MARKERS):
        return "[REDACTED]"
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class PromotionRequest:
    """Complete, replayable input to the L4 decision."""

    trigger_id: str
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    candidate_id: str
    candidate_version: str
    experiment_id: str
    experiment_version: str
    gate_id: str
    gate_version: str
    experiment_passed: bool
    guardrails_passed: bool
    pacing_allowed: bool
    suite_frozen: bool
    authorization_ref: str
    observation_window: float
    policy_level: str = "L4"
    automatic: bool = True
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        for value, name in (
            (self.trigger_id, "trigger_id"), (self.tenant_id, "tenant_id"),
            (self.suite_key, "suite_key"), (self.candidate_id, "candidate_id"),
            (self.candidate_version, "candidate_version"), (self.experiment_id, "experiment_id"),
            (self.experiment_version, "experiment_version"), (self.gate_id, "gate_id"),
            (self.gate_version, "gate_version"), (self.authorization_ref, "authorization_ref"),
        ):
            _required(value, name)
        if self.env not in VALID_ENVS:
            raise PromotionError(f"unknown env: {self.env!r}")
        if self.policy_level not in VALID_LEVELS:
            raise PromotionError(f"unknown policy level: {self.policy_level!r}")
        if isinstance(self.suite_version, bool) or not isinstance(self.suite_version, int) or self.suite_version < 1:
            raise PromotionError("suite_version must be positive")
        for value, name in ((self.experiment_passed, "experiment_passed"),
                            (self.guardrails_passed, "guardrails_passed"),
                            (self.pacing_allowed, "pacing_allowed"),
                            (self.suite_frozen, "suite_frozen"),
                            (self.automatic, "automatic")):
            if not isinstance(value, bool):
                raise PromotionError(f"{name} must be boolean")
        _positive(self.observation_window, "observation_window")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at))

    @property
    def scope(self) -> tuple[str, str, str, int]:
        return self.tenant_id, self.env, self.suite_key, self.suite_version

    def lineage(self) -> dict[str, Any]:
        return {
            "trigger_id": self.trigger_id,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "suite_key": self.suite_key,
            "suite_version": self.suite_version,
            "candidate_id": self.candidate_id,
            "candidate_version": self.candidate_version,
            "experiment_id": self.experiment_id,
            "experiment_version": self.experiment_version,
            "gate_id": self.gate_id,
            "gate_version": self.gate_version,
        }


@dataclass(frozen=True)
class HumanApproval:
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    candidate_id: str
    candidate_version: str
    approved_by: str
    role: str
    approval_ref: str
    granted: bool = True

    def __post_init__(self) -> None:
        for value, name in ((self.tenant_id, "approval tenant_id"),
                            (self.suite_key, "approval suite_key"),
                            (self.candidate_id, "approval candidate_id"),
                            (self.candidate_version, "approval candidate_version"),
                            (self.approved_by, "approved_by"),
                            (self.approval_ref, "approval_ref")):
            _required(value, name)
        if self.env not in VALID_ENVS:
            raise PromotionError("approval env is unsupported")
        if isinstance(self.suite_version, bool) or not isinstance(self.suite_version, int) or self.suite_version < 1:
            raise PromotionError("approval suite_version must be positive")
        if self.role not in VALID_ROLES:
            raise PromotionError("approval role is not authorized")
        if not isinstance(self.granted, bool) or not self.granted:
            raise PromotionError("approval must be granted")

    def as_dict(self) -> dict[str, Any]:
        return _safe(self.__dict__)


@dataclass(frozen=True)
class Observation:
    promotion_id: str
    tenant_id: str
    env: str
    suite_key: str
    suite_version: int
    candidate_id: str
    candidate_version: str
    guardrails_passed: bool
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        for value, name in ((self.promotion_id, "promotion_id"), (self.tenant_id, "tenant_id"),
                            (self.suite_key, "suite_key"), (self.candidate_id, "candidate_id"),
                            (self.candidate_version, "candidate_version")):
            _required(value, name)
        if self.env not in VALID_ENVS:
            raise PromotionError("unknown observation env")
        if isinstance(self.suite_version, bool) or not isinstance(self.suite_version, int) or self.suite_version < 1:
            raise PromotionError("observation suite_version must be positive")
        if not isinstance(self.guardrails_passed, bool):
            raise PromotionError("observation guardrails_passed must be boolean")
        object.__setattr__(self, "occurred_at", _utc(self.occurred_at))


@dataclass(frozen=True)
class PromotionReceipt:
    """Authoritative promotion adapter receipt; arbitrary output is invalid."""

    accepted: bool
    promotion_id: str
    tenant_id: str
    env: str
    candidate_id: str
    candidate_version: str

    def __post_init__(self) -> None:
        _required(self.promotion_id, "promotion_id")
        _required(self.tenant_id, "receipt tenant_id")
        _required(self.candidate_id, "receipt candidate_id")
        _required(self.candidate_version, "receipt candidate_version")
        if self.env not in VALID_ENVS:
            raise PromotionError("receipt env is unsupported")
        if not isinstance(self.accepted, bool):
            raise PromotionError("receipt accepted must be boolean")


@dataclass(frozen=True)
class RollbackReceipt:
    """Authoritative rollback adapter receipt."""

    rolled_back: bool
    promotion_id: str
    tenant_id: str
    env: str
    candidate_id: str
    candidate_version: str

    def __post_init__(self) -> None:
        _required(self.promotion_id, "rollback promotion_id")
        _required(self.tenant_id, "rollback tenant_id")
        _required(self.candidate_id, "rollback candidate_id")
        _required(self.candidate_version, "rollback candidate_version")
        if self.env not in VALID_ENVS:
            raise PromotionError("rollback env is unsupported")
        if not isinstance(self.rolled_back, bool):
            raise PromotionError("rollback rolled_back must be boolean")


@dataclass(frozen=True)
class DowngradeReceipt:
    """Authoritative L3 downgrade adapter receipt."""

    downgraded: bool
    target_level: str
    promotion_id: str
    tenant_id: str
    env: str
    candidate_id: str
    candidate_version: str

    def __post_init__(self) -> None:
        _required(self.promotion_id, "downgrade promotion_id")
        _required(self.tenant_id, "downgrade tenant_id")
        _required(self.candidate_id, "downgrade candidate_id")
        _required(self.candidate_version, "downgrade candidate_version")
        if self.env not in VALID_ENVS:
            raise PromotionError("downgrade env is unsupported")
        if not isinstance(self.downgraded, bool):
            raise PromotionError("downgrade downgraded must be boolean")
        _required(self.target_level, "downgrade target_level")


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    decision: str
    reason: str
    automatic: bool
    created_at: datetime
    lineage: Mapping[str, Any]
    inputs: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return _safe({**self.__dict__, "created_at": self.created_at.isoformat()})


@dataclass(frozen=True)
class PromotionResult:
    status: str
    promotion_id: str | None
    evidence: EvidenceRecord
    error_code: str | None = None
    output: Any = None

    @property
    def fail_closed(self) -> bool:
        return self.status not in {"promoted", "observed", "rolled_back", "recovered"}

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "promotion_id": self.promotion_id,
            "evidence": self.evidence.as_dict(), "error_code": self.error_code,
            "output": _safe(self.output),
        }


async def _invoke(fn: Callable[..., Any], values: Mapping[str, Any]) -> Any:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()):
        result = fn(**values)
    elif params:
        kwargs = {name: values[name] for name in values if name in params}
        result = fn(**kwargs) if kwargs else fn(next(iter(values.values())))
    else:
        result = fn(next(iter(values.values())))
    return await result if inspect.isawaitable(result) else result


class ControlledPromotionService:
    """L4 decision and rollback coordinator with no implicit authorities."""

    def __init__(self, *, experiment_checker: Callable[..., Any],
                 guardrail_checker: Callable[..., Any],
                 pacing_checker: Callable[..., Any],
                 suite_freeze_checker: Callable[..., Any],
                 scope_authorizer: Callable[..., Any],
                 promotion_adapter: Callable[..., Any],
                 rollback_adapter: Callable[..., Any],
                 downgrade_adapter: Callable[..., Any],
                 human_approval_checker: Callable[..., Any],
                 enabled: bool = False, weekly_quota: int = 1,
                 clock: Callable[[], datetime] | None = None,
                 allow_prod_auto: bool = False,
                 merchant_authorizer: Callable[..., Any] | None = None,
                 prod_policy_checker: Callable[..., Any] | None = None) -> None:
        adapters = {
            "experiment_checker": experiment_checker,
            "guardrail_checker": guardrail_checker,
            "pacing_checker": pacing_checker,
            "suite_freeze_checker": suite_freeze_checker,
            "scope_authorizer": scope_authorizer,
            "promotion_adapter": promotion_adapter,
            "rollback_adapter": rollback_adapter,
            "downgrade_adapter": downgrade_adapter,
            "human_approval_checker": human_approval_checker,
        }
        if any(not callable(value) for value in adapters.values()):
            raise PromotionError("all promotion authorities/adapters are required")
        if isinstance(weekly_quota, bool) or not isinstance(weekly_quota, int) or weekly_quota < 1:
            raise PromotionError("weekly_quota must be positive")
        if clock is not None and not callable(clock):
            raise PromotionError("clock must be callable")
        if allow_prod_auto and (not callable(merchant_authorizer) or
                                not callable(prod_policy_checker)):
            raise PromotionError(
                "prod auto promotion requires merchant authorization and independent prod policy")
        self.__dict__.update(adapters)
        self.enabled = bool(enabled)
        self.weekly_quota = weekly_quota
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.allow_prod_auto = bool(allow_prod_auto)
        self.merchant_authorizer = merchant_authorizer
        self.prod_policy_checker = prod_policy_checker
        self._recent: dict[tuple[str, str, str, int], list[datetime]] = {}
        self._active: dict[str, dict[str, Any]] = {}
        self._blocked: set[tuple[str, str, str, int, str, str]] = set()

    def _now(self) -> datetime:
        return _utc(self.clock())

    @staticmethod
    def _candidate_key(request: PromotionRequest) -> tuple[str, str, str, int, str, str]:
        return (*request.scope, request.candidate_id, request.candidate_version)

    @staticmethod
    def _receipt_matches(receipt: Any, request: PromotionRequest,
                         promotion_id: str) -> bool:
        return (
            isinstance(receipt, (PromotionReceipt, RollbackReceipt, DowngradeReceipt))
            and receipt.promotion_id == promotion_id
            and receipt.tenant_id == request.tenant_id
            and receipt.env == request.env
            and receipt.candidate_id == request.candidate_id
            and receipt.candidate_version == request.candidate_version
        )

    def _evidence(self, request: PromotionRequest, *, decision: str,
                  reason: str, now: datetime, inputs: Mapping[str, Any] | None = None,
                  automatic: bool | None = None) -> EvidenceRecord:
        return EvidenceRecord(
            evidence_id="promotion-evidence:" + _digest((request.lineage(), decision, now.isoformat())),
            decision=decision, reason=reason, automatic=request.automatic if automatic is None else automatic,
            created_at=now, lineage={**request.lineage(), "promotion_decision": decision},
            inputs=_safe(inputs or {}))

    def _result(self, request: PromotionRequest, *, status: str, reason: str,
                now: datetime, error_code: str | None = None, output: Any = None,
                decision: str = "deny", inputs: Mapping[str, Any] | None = None,
                promotion_id: str | None = None, automatic: bool | None = None) -> PromotionResult:
        return PromotionResult(status=status, promotion_id=promotion_id,
                                evidence=self._evidence(request, decision=decision,
                                                         reason=reason, now=now,
                                                         inputs=inputs, automatic=automatic),
                                error_code=error_code, output=_safe(output))

    async def promote(self, request: PromotionRequest) -> PromotionResult:
        if not isinstance(request, PromotionRequest):
            raise PromotionError("promote requires PromotionRequest")
        now = self._now()
        if request.occurred_at > now + timedelta(minutes=5):
            raise PromotionError("occurred_at is unreasonably in the future")
        key = self._candidate_key(request)
        if request.policy_level == "L5":
            return self._result(request, status="rejected", reason="L5 policy is disabled",
                                error_code="l_x_policy_disabled", now=now)
        if not self.enabled:
            return self._result(request, status="disabled", reason="promotion automation is disabled",
                                error_code="promotion_disabled", now=now)
        if key in self._blocked:
            return self._result(request, status="manual_review", reason="candidate requires human recovery",
                                error_code="recovery_required", now=now)
        if not request.automatic:
            return self._result(request, status="manual_review", reason="automatic flag is not set",
                                error_code="automatic_required", now=now, automatic=False)
        if (not request.experiment_passed or not request.guardrails_passed or
                not request.pacing_allowed or request.suite_frozen):
            return self._result(request, status="rejected", reason="policy input did not pass",
                                error_code="suite_frozen" if request.suite_frozen else "policy_input_failed",
                                now=now)
        try:
            experiment_ok = await _invoke(self.experiment_checker, {"request": request})
            guardrails_ok = await _invoke(self.guardrail_checker, {"request": request})
            pacing_ok = await _invoke(self.pacing_checker, {"request": request, "now": now})
            frozen = await _invoke(self.suite_freeze_checker, {"request": request})
        except Exception:
            return self._result(request, status="rejected", reason="policy authority unavailable",
                                error_code="policy_authority_failed", now=now)
        if experiment_ok is not True:
            return self._result(request, status="rejected", reason="experiment did not pass",
                                error_code="experiment_not_passed", now=now)
        if guardrails_ok is not True:
            return self._result(request, status="rejected", reason="guardrails are not green",
                                error_code="guardrail_not_green", now=now)
        if pacing_ok is not True:
            return self._result(request, status="rejected", reason="pacing is not allowed",
                                error_code="pacing_denied", now=now)
        if frozen is not False:
            return self._result(request, status="rejected", reason="suite is frozen",
                                error_code="suite_frozen" if frozen is True else "suite_state_invalid",
                                now=now)
        history = self._recent.get(request.scope, [])
        history = [stamp for stamp in history if now - stamp <= timedelta(days=7)]
        self._recent[request.scope] = history
        if len(history) >= self.weekly_quota:
            return self._result(request, status="rejected", reason="weekly promotion quota exceeded",
                                error_code="weekly_quota_exceeded", now=now)
        if history and now - max(history) < timedelta(seconds=2 * request.observation_window):
            return self._result(request, status="rejected", reason="promotion pacing window is not ready",
                                error_code="pacing_interval_not_ready", now=now)
        try:
            authorized = await _invoke(self.scope_authorizer, {"request": request, "now": now})
        except Exception:
            return self._result(request, status="manual_review", reason="scope authority unavailable",
                                error_code="scope_authority_failed", now=now)
        if authorized is not True:
            return self._result(request, status="manual_review", reason="tenant is not explicitly authorized",
                                error_code="scope_not_authorized", now=now)
        if request.env == "prod":
            if not self.allow_prod_auto:
                return self._result(request, status="manual_review",
                                    reason="production auto promotion is disabled",
                                    error_code="prod_auto_disabled", now=now)
            try:
                merchant_ok = await _invoke(self.merchant_authorizer, {
                    "request": request, "now": now,
                })
                prod_policy_ok = await _invoke(self.prod_policy_checker, {
                    "request": request, "now": now,
                })
            except Exception:
                return self._result(request, status="manual_review",
                                    reason="production policy authority unavailable",
                                    error_code="prod_policy_authority_failed", now=now)
            if merchant_ok is not True:
                return self._result(request, status="manual_review",
                                    reason="merchant authorization is not valid",
                                    error_code="merchant_authorization_failed", now=now)
            if prod_policy_ok is not True:
                return self._result(request, status="manual_review",
                                    reason="independent production policy denied",
                                    error_code="prod_policy_denied", now=now)
        promotion_id = "promotion:" + _digest((request.lineage(), now.isoformat()))
        try:
            output = await _invoke(self.promotion_adapter, {
                "request": request, "promotion_id": promotion_id, "now": now,
            })
        except Exception:
            return self._result(request, status="rejected", reason="promotion adapter failed",
                                error_code="promotion_adapter_failed", now=now,
                                promotion_id=promotion_id)
        if (not isinstance(output, PromotionReceipt) or
                output.accepted is not True or
                not self._receipt_matches(output, request, promotion_id)):
            return self._result(request, status="rejected", reason="invalid promotion receipt",
                                error_code="promotion_receipt_invalid", now=now,
                                promotion_id=promotion_id)
        self._recent[request.scope].append(now)
        self._active[promotion_id] = {
            "request": request, "started_at": now, "level": "L4", "status": "promoted",
        }
        return self._result(request, status="promoted", reason="L4 policy passed",
                            decision="allow", now=now, promotion_id=promotion_id,
                            output=output,
                            inputs={"experiment_passed": experiment_ok,
                                    "guardrails_passed": guardrails_ok,
                                    "pacing_allowed": pacing_ok,
                                    "suite_frozen": frozen,
                                    "scope_authorized": authorized})

    async def observe(self, observation: Observation) -> PromotionResult:
        if not isinstance(observation, Observation):
            raise PromotionError("observe requires Observation")
        now = self._now()
        if observation.occurred_at > now + timedelta(minutes=5):
            raise PromotionError("occurred_at is unreasonably in the future")
        active = self._active.get(observation.promotion_id)
        request = active["request"] if active else None
        if request is None:
            raise PromotionError("unknown promotion")
        if (observation.tenant_id, observation.env, observation.suite_key,
                observation.suite_version, observation.candidate_id,
                observation.candidate_version) != (
                    request.tenant_id, request.env, request.suite_key,
                    request.suite_version, request.candidate_id,
                    request.candidate_version):
            return self._result(request, status="rejected", reason="observation scope mismatch",
                                error_code="observation_scope_mismatch", now=now,
                                promotion_id=observation.promotion_id)
        if active["level"] == "L3":
            return self._result(request, status="rolled_back", reason="promotion already downgraded to L3",
                                decision="observe", now=now, promotion_id=observation.promotion_id)
        within_first_window = now - active["started_at"] <= timedelta(seconds=request.observation_window)
        pending = active["status"] in {"degradation_detected", "rollback_pending", "downgrade_pending"}
        if pending and observation.guardrails_passed:
            return self._result(request, status="manual_review",
                                reason="degradation recovery is pending human-safe completion",
                                error_code=active["status"], now=now,
                                promotion_id=observation.promotion_id)
        if not pending and (observation.guardrails_passed or not within_first_window):
            status = "observed" if observation.guardrails_passed else "manual_review"
            return self._result(request, status=status,
                                reason="guardrails stable" if observation.guardrails_passed else "degradation requires review",
                                decision="observe", now=now, promotion_id=observation.promotion_id)
        key = self._candidate_key(request)
        self._blocked.add(key)
        prior_status = active["status"]
        active["status"] = "degradation_detected"
        rollback = active.get("rollback_receipt")
        if prior_status != "downgrade_pending":
            try:
                rollback = await _invoke(self.rollback_adapter, {
                    "request": request, "observation": observation,
                    "promotion_id": observation.promotion_id, "now": now,
                })
            except Exception:
                active["status"] = "rollback_pending"
                return self._result(request, status="rollback_failed", reason="rollback adapter failed",
                                    error_code="rollback_adapter_failed", now=now,
                                    promotion_id=observation.promotion_id)
            if (not isinstance(rollback, RollbackReceipt) or
                    rollback.rolled_back is not True or
                    not self._receipt_matches(rollback, request, observation.promotion_id)):
                active["status"] = "rollback_pending"
                return self._result(request, status="rollback_failed", reason="invalid rollback receipt",
                                    error_code="rollback_receipt_invalid", now=now,
                                    promotion_id=observation.promotion_id)
            active["rollback_receipt"] = rollback
            active["status"] = "downgrade_pending"
        try:
            downgrade = await _invoke(self.downgrade_adapter, {
                "request": request, "observation": observation,
                "promotion_id": observation.promotion_id, "target_level": "L3", "now": now,
            })
        except Exception:
            active["status"] = "downgrade_pending"
            return self._result(request, status="downgrade_failed", reason="L3 downgrade adapter failed",
                                error_code="downgrade_adapter_failed", now=now,
                                output=rollback, promotion_id=observation.promotion_id)
        if (not isinstance(downgrade, DowngradeReceipt) or
                downgrade.downgraded is not True or downgrade.target_level != "L3" or
                not self._receipt_matches(downgrade, request, observation.promotion_id)):
            active["status"] = "downgrade_pending"
            return self._result(request, status="downgrade_failed", reason="invalid L3 downgrade receipt",
                                error_code="downgrade_receipt_invalid", now=now,
                                output=rollback, promotion_id=observation.promotion_id)
        active["level"] = "L3"
        active["status"] = "rolled_back"
        self._blocked.add((*request.scope, request.candidate_id, request.candidate_version))
        return self._result(request, status="rolled_back", reason="first-window guardrail degradation",
                            decision="rollback", now=now, output={"rollback": rollback, "downgrade": downgrade},
                            promotion_id=observation.promotion_id)

    async def recover(self, *, promotion_id: str, approval: HumanApproval) -> PromotionResult:
        if not isinstance(approval, HumanApproval):
            raise PromotionError("recover requires HumanApproval")
        active = self._active.get(promotion_id)
        if active is None:
            raise PromotionError("unknown promotion")
        request: PromotionRequest = active["request"]
        now = self._now()
        if (approval.tenant_id, approval.env, approval.suite_key, approval.suite_version,
                approval.candidate_id, approval.candidate_version) != (
                    request.tenant_id, request.env, request.suite_key,
                    request.suite_version, request.candidate_id,
                    request.candidate_version):
            return self._result(request, status="recovery_rejected", reason="approval scope mismatch",
                                error_code="approval_scope_mismatch", now=now,
                                promotion_id=promotion_id, automatic=False)
        if active["level"] != "L3":
            return self._result(request, status="recovery_rejected", reason="promotion is not downgraded",
                                error_code="recovery_not_required", now=now,
                                promotion_id=promotion_id, automatic=False)
        try:
            authorized = await _invoke(self.human_approval_checker, {
                "request": request, "approval": approval, "promotion_id": promotion_id,
                "now": now,
            })
        except Exception:
            authorized = False
        if authorized is not True:
            return self._result(request, status="recovery_rejected", reason="human approval authority denied",
                                error_code="human_approval_denied", now=now,
                                promotion_id=promotion_id, automatic=False)
        active["level"] = "L4"
        active["status"] = "recovered"
        self._blocked.discard((*request.scope, request.candidate_id, request.candidate_version))
        return self._result(request, status="recovered", reason="external human approval accepted",
                            decision="recover", now=now, promotion_id=promotion_id,
                            output=approval.as_dict(), automatic=False)


__all__ = [
    "ControlledPromotionService", "DowngradeReceipt", "EvidenceRecord",
    "HumanApproval", "L5_ENABLED", "Observation", "PromotionError",
    "PromotionReceipt", "PromotionRequest", "PromotionResult",
    "RollbackReceipt", "VALID_ENVS", "VALID_LEVELS", "VALID_ROLES",
]
