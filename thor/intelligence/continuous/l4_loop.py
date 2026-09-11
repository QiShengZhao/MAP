"""Local, fail-closed composition for the 3G L4 simulation loop.

The existing automation and promotion services remain the authorities for
their respective decisions.  This module only binds one completed automatic
shadow experiment to one scoped L4 promotion request.  Production is never
accepted by this coordinator.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, Protocol

from .automation import AutomationResult, AutomationTrigger, ContinuousAutomation
from .promotion import ControlledPromotionService, PromotionRequest, PromotionResult


class ContinuousL4LoopError(ValueError):
    """Invalid loop input or an authority response that cannot be trusted."""


class PromotionRequestAuthority(Protocol):
    def __call__(self, *, trigger: AutomationTrigger,
                 automation: AutomationResult) -> PromotionRequest | Awaitable[PromotionRequest]: ...


def _fingerprint(trigger: AutomationTrigger) -> str:
    value = {"lineage": trigger.lineage(), "metadata": trigger.metadata}
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), default=str,
    ).encode()).hexdigest()


async def _invoke(authority: Callable[..., Any], *, trigger: AutomationTrigger,
                  automation: AutomationResult) -> Any:
    try:
        parameters = inspect.signature(authority).parameters
    except (TypeError, ValueError):
        parameters = {}
    values = {"trigger": trigger, "automation": automation}
    if any(item.kind == inspect.Parameter.VAR_KEYWORD
           for item in parameters.values()):
        result = authority(**values)
    elif parameters:
        result = authority(**{name: values[name] for name in values if name in parameters})
    else:
        result = authority(trigger, automation)
    if inspect.isawaitable(result):
        result = await result
    return result


@dataclass(frozen=True)
class ContinuousL4LoopResult:
    status: str
    trigger_id: str
    automation: AutomationResult | None = None
    promotion: PromotionResult | None = None
    reason: str = ""
    replayed: bool = False

    @property
    def fail_closed(self) -> bool:
        return self.status != "promoted"


class ContinuousL4Loop:
    """Compose automatic experiment creation with controlled sim promotion.

    Exact successful replays return the original immutable result without
    invoking either authority again.  The in-memory replay store is only a
    local default; callers that need restart durability must keep this service
    behind their existing durable trigger/automation ledger.
    """

    def __init__(self, *, automation: ContinuousAutomation,
                 promotion: ControlledPromotionService,
                 request_authority: PromotionRequestAuthority) -> None:
        if not callable(getattr(automation, "handle", None)):
            raise ContinuousL4LoopError("automation service is required")
        if not callable(getattr(promotion, "promote", None)):
            raise ContinuousL4LoopError("promotion service is required")
        if not callable(request_authority):
            raise ContinuousL4LoopError("promotion request authority is required")
        self.automation = automation
        self.promotion = promotion
        self.request_authority = request_authority
        self._completed: dict[tuple[str, str, str], tuple[str, ContinuousL4LoopResult]] = {}

    @staticmethod
    def _validate_request(trigger: AutomationTrigger, automation: AutomationResult,
                          request: Any) -> PromotionRequest:
        if not isinstance(request, PromotionRequest):
            raise ContinuousL4LoopError("promotion authority returned an invalid request")
        if trigger.env != "sim" or request.env != "sim":
            raise ContinuousL4LoopError("L4 local loop only accepts sim scope")
        if request.tenant_id != trigger.tenant_id or request.trigger_id != trigger.event_id:
            raise ContinuousL4LoopError("promotion request trigger scope mismatch")
        if request.experiment_id != automation.experiment_id:
            raise ContinuousL4LoopError("promotion request experiment mismatch")
        if len(automation.candidate_ids) != 1:
            raise ContinuousL4LoopError("L4 local loop requires one candidate")
        if request.candidate_id != automation.candidate_ids[0]:
            raise ContinuousL4LoopError("promotion request candidate mismatch")
        if request.policy_level != "L4" or request.automatic is not True:
            raise ContinuousL4LoopError("promotion request must be automatic L4")
        return request

    async def run(self, trigger: AutomationTrigger) -> ContinuousL4LoopResult:
        if not isinstance(trigger, AutomationTrigger):
            raise ContinuousL4LoopError("run requires AutomationTrigger")
        key = (trigger.tenant_id, trigger.env, trigger.event_id)
        fingerprint = _fingerprint(trigger)
        previous = self._completed.get(key)
        if previous is not None:
            if previous[0] != fingerprint:
                raise ContinuousL4LoopError("trigger replay payload conflict")
            result = previous[1]
            return ContinuousL4LoopResult(
                status=result.status, trigger_id=result.trigger_id,
                automation=result.automation, promotion=result.promotion,
                reason=result.reason, replayed=True,
            )
        if trigger.env != "sim":
            return ContinuousL4LoopResult(
                status="manual_review", trigger_id=trigger.event_id,
                reason="L4 automatic loop is restricted to sim",
            )
        automation = await self.automation.handle(trigger)
        if not isinstance(automation, AutomationResult):
            raise ContinuousL4LoopError("automation returned an invalid result")
        if automation.status != "experiment_created":
            return ContinuousL4LoopResult(
                status="automation_stopped", trigger_id=trigger.event_id,
                automation=automation, reason=automation.reason or automation.status,
            )
        try:
            request = await _invoke(
                self.request_authority, trigger=trigger, automation=automation)
            request = self._validate_request(trigger, automation, request)
        except ContinuousL4LoopError:
            raise
        except Exception as exc:
            raise ContinuousL4LoopError(
                "promotion request authority failed") from exc
        promotion = await self.promotion.promote(request)
        if not isinstance(promotion, PromotionResult):
            raise ContinuousL4LoopError("promotion returned an invalid result")
        result = ContinuousL4LoopResult(
            status=promotion.status, trigger_id=trigger.event_id,
            automation=automation, promotion=promotion,
            reason=promotion.error_code or promotion.evidence.reason,
        )
        if promotion.status == "promoted":
            self._completed[key] = (fingerprint, result)
        return result
