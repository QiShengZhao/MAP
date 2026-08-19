"""Canary/progressive rollout state machine (batch 3D2-2)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable


ROLLOUT_STAGES: tuple[str, ...] = ("sim", "prod_shadow", "canary", "full")


class RolloutStage(str, Enum):
    SIM = "sim"
    PROD_SHADOW = "prod_shadow"
    CANARY = "canary"
    FULL = "full"


class RolloutStatus(str, Enum):
    ACTIVE = "active"
    STOPPED = "stopped"
    COMPLETED = "completed"
    FAILED = "failed"


class RolloutError(ValueError):
    pass


class RolloutTransitionError(RolloutError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_dt(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class RolloutGate:
    """The three independent inputs required for every promotion."""

    gate_passed: bool
    experiment_passed: bool
    pacing_ready: bool
    reason: str = ""

    @property
    def passed(self) -> bool:
        return self.gate_passed and self.experiment_passed and self.pacing_ready


@dataclass(frozen=True)
class RolloutEvent:
    rollout_id: str
    candidate_id: str
    from_stage: str
    to_stage: str | None
    status: str
    occurred_at: str
    reason: str = ""
    gate: dict[str, Any] | None = None


@dataclass(frozen=True)
class RolloutSnapshot:
    rollout_id: str
    candidate_id: str
    stage: str
    status: str
    env: str
    canary_percent: float
    observation_window_sec: float
    last_transition_at: str | None
    events: tuple[RolloutEvent, ...]

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["events"] = [asdict(event) for event in self.events]
        return value


class RolloutStateMachine:
    """Hard-coded, no-skip rollout progression.

    ``pacing_ready`` is calculated as at least 2 × observation window since
    the prior deployment by default.  Callers may additionally pass a gate
    with ``pacing_ready=False`` when the scheduler has not observed enough
    traffic; there is no override for this rule on the production path.
    """

    def __init__(self, *, rollout_id: str, candidate_id: str,
                 observation_window_sec: float, canary_percent: float = 0.1,
                 env: str = "sim", now: Callable[[], datetime] = _now,
                 sink: Callable[[dict[str, Any]], None] | None = None):
        if not rollout_id or not candidate_id:
            raise RolloutError("rollout_id and candidate_id are required")
        if env not in {"sim", "prod"}:
            raise RolloutError("env must be sim or prod")
        if observation_window_sec <= 0:
            raise RolloutError("observation_window_sec must be positive")
        if not 0 < canary_percent <= 1:
            raise RolloutError("canary_percent must be in (0, 1]")
        self.rollout_id = rollout_id
        self.candidate_id = candidate_id
        self.env = env
        self.observation_window_sec = float(observation_window_sec)
        self.canary_percent = float(canary_percent)
        self.stage = RolloutStage.SIM.value
        self.status = RolloutStatus.ACTIVE.value
        self.last_transition_at: datetime | None = None
        self.events: list[RolloutEvent] = []
        self._now = now
        self._sink = sink

    @property
    def next_stage(self) -> str | None:
        try:
            index = ROLLOUT_STAGES.index(self.stage)
        except ValueError as exc:
            raise RolloutError(f"unknown rollout stage: {self.stage!r}") from exc
        return ROLLOUT_STAGES[index + 1] if index + 1 < len(ROLLOUT_STAGES) else None

    def pacing_ready(self, *, at: datetime | None = None) -> bool:
        if self.last_transition_at is None:
            return True
        at = _as_dt(at or self._now())
        previous = _as_dt(self.last_transition_at)
        assert at is not None and previous is not None
        elapsed = (at - previous).total_seconds()
        return elapsed >= 2 * self.observation_window_sec

    def can_advance(self, gate: RolloutGate, *, at: datetime | None = None,
                    target_stage: str | None = None) -> tuple[bool, str]:
        if self.status != RolloutStatus.ACTIVE.value:
            return False, f"rollout is {self.status}"
        expected = self.next_stage
        if expected is None:
            return False, "rollout is already full"
        if target_stage is not None and target_stage != expected:
            return False, f"cannot skip stage {self.stage!r} -> {target_stage!r}"
        if not gate.gate_passed:
            return False, gate.reason or "eval gate did not pass"
        if not gate.experiment_passed:
            return False, gate.reason or "experiment result did not pass"
        if not gate.pacing_ready:
            return False, gate.reason or "pacing window is not ready"
        if not self.pacing_ready(at=at):
            return False, "deployment interval must be at least 2x observation_window"
        return True, "ok"

    def advance(self, gate: RolloutGate | None = None, *,
                target_stage: str | None = None,
                at: datetime | None = None) -> RolloutEvent:
        gate = gate or RolloutGate(False, False, False, "gate is required")
        ok, reason = self.can_advance(gate, at=at, target_stage=target_stage)
        if not ok:
            raise RolloutTransitionError(reason)
        to_stage = self.next_stage
        assert to_stage is not None
        occurred = _as_dt(at or self._now())
        assert occurred is not None
        from_stage = self.stage
        self.stage = to_stage
        if to_stage == RolloutStage.FULL.value:
            self.status = RolloutStatus.COMPLETED.value
        self.last_transition_at = occurred
        event = RolloutEvent(self.rollout_id, self.candidate_id, from_stage,
                             to_stage, self.status, occurred.isoformat(),
                             gate=asdict(gate))
        self.events.append(event)
        if self._sink:
            self._sink({"kind": "experiment.rollout_transition", **asdict(event)})
        return event

    def stop(self, reason: str, *, failed: bool = False,
             at: datetime | None = None) -> RolloutEvent:
        if not reason.strip():
            raise RolloutError("stop reason is required")
        previous = self.stage
        self.status = RolloutStatus.FAILED.value if failed else RolloutStatus.STOPPED.value
        occurred = _as_dt(at or self._now())
        assert occurred is not None
        event = RolloutEvent(self.rollout_id, self.candidate_id, previous, None,
                             self.status, occurred.isoformat(), reason=reason)
        self.events.append(event)
        if self._sink:
            self._sink({"kind": "experiment.rollout_stop", **asdict(event)})
        return event

    def snapshot(self) -> RolloutSnapshot:
        return RolloutSnapshot(
            self.rollout_id, self.candidate_id, self.stage, self.status,
            self.env, self.canary_percent, self.observation_window_sec,
            self.last_transition_at.isoformat() if self.last_transition_at else None,
            tuple(self.events))

    def replay(self) -> tuple[RolloutEvent, ...]:
        """Return the immutable audit history for replay tooling."""
        return tuple(self.events)


# Explicit alias used by API adapters and by older RSI docs.
ProgressiveRollout = RolloutStateMachine
