"""Shadow decision evidence and aggregation (3D2-1).

Shadow is intentionally non-blocking for the production decision.  A record
contains both decisions and (when the outcome is known) the observed outcome
and a counterfactual outcome for the shadow decision.  The latter is the
source for the product's "what if we had listened to the candidate?" view.

No database model is defined here: the Experiment Service is the authority for
storage.  ``ShadowLedger`` is an in-process buffer with an injectable sink,
which makes the same code usable by production and tests.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from math import isfinite
from typing import Any
from uuid import uuid4


class ShadowContractError(ValueError):
    """The shadow evidence is missing a required isolation dimension."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | str | None) -> str:
    if value is None:
        return _utc_now().isoformat()
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if not str(value).strip():
        raise ShadowContractError("observed_at cannot be empty")
    return str(value)


def _jsonable(value: Any) -> Any:
    # Decisions are usually dicts/strings, but preserving the payload as JSON
    # is important because this evidence is written to the fact layer.
    try:
        json.dumps(value)
    except (TypeError, ValueError) as exc:
        raise ShadowContractError("decision payload must be JSON serializable") from exc
    return value


@dataclass(frozen=True)
class ShadowRecord:
    """One production-vs-shadow decision pair.

    ``counterfactual_outcome`` is optional because many decisions settle
    asynchronously.  It may be filled by a later outcome consumer by writing
    a new immutable fact (or by replacing the in-memory test record).
    """

    experiment_id: str
    tenant_id: str
    env: str
    unit_id: str
    candidate_id: str
    production_decision: Any
    shadow_decision: Any
    production_variant: str = "control"
    shadow_variant: str = "variant"
    production_outcome: float | None = None
    counterfactual_outcome: float | None = None
    observed_at: str = field(default_factory=lambda: _utc_now().isoformat())
    id: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self) -> None:
        for name in ("experiment_id", "tenant_id", "unit_id", "candidate_id"):
            if not str(getattr(self, name)).strip():
                raise ShadowContractError(f"{name} is required")
        if self.env not in {"sim", "prod"}:
            raise ShadowContractError("env must be sim or prod")
        for name in ("production_variant", "shadow_variant"):
            if not str(getattr(self, name)).strip():
                raise ShadowContractError(f"{name} is required")
        _jsonable(self.production_decision)
        _jsonable(self.shadow_decision)
        for name in ("production_outcome", "counterfactual_outcome"):
            value = getattr(self, name)
            if value is not None and not isfinite(float(value)):
                raise ShadowContractError(f"{name} must be finite when provided")
        # Validate and normalize the public constructor's timestamp contract.
        object.__setattr__(self, "observed_at", _iso(self.observed_at))

    @property
    def decision_match(self) -> bool:
        return self.production_decision == self.shadow_decision

    @property
    def counterfactual_delta(self) -> float | None:
        if self.production_outcome is None or self.counterfactual_outcome is None:
            return None
        return float(self.counterfactual_outcome) - float(self.production_outcome)

    def as_fact(self) -> dict[str, Any]:
        value = asdict(self)
        value.update({
            "kind": "experiment.shadow_decision",
            "decision_match": self.decision_match,
            "counterfactual_delta": self.counterfactual_delta,
        })
        return value


@dataclass(frozen=True)
class ShadowStats:
    experiment_id: str
    tenant_id: str
    env: str
    sample_count: int
    decision_match_count: int
    mismatch_count: int
    match_rate: float | None
    outcome_count: int
    production_outcome_mean: float | None
    counterfactual_outcome_mean: float | None
    counterfactual_delta_mean: float | None
    window_start: str | None = None
    window_end: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def aggregate_shadow(records: Iterable[ShadowRecord], *,
                     experiment_id: str | None = None,
                     tenant_id: str | None = None,
                     env: str | None = None,
                     window_start: str | None = None,
                     window_end: str | None = None) -> ShadowStats:
    """Aggregate decision agreement and counterfactual outcome deltas.

    Empty windows return ``None`` rates/means rather than zero, preserving the
    distinction between "no traffic" and a measured zero metric.
    """
    rows = [r for r in records if
            (experiment_id is None or r.experiment_id == experiment_id) and
            (tenant_id is None or r.tenant_id == tenant_id) and
            (env is None or r.env == env) and
            (window_start is None or r.observed_at >= window_start) and
            (window_end is None or r.observed_at < window_end)]
    if not rows:
        return ShadowStats(experiment_id or "", tenant_id or "", env or "",
                           0, 0, 0, None, 0, None, None, None,
                           window_start, window_end)
    prod = [r.production_outcome for r in rows if r.production_outcome is not None]
    counter = [r.counterfactual_outcome for r in rows
               if r.counterfactual_outcome is not None]
    deltas = [r.counterfactual_delta for r in rows
              if r.counterfactual_delta is not None]
    matches = sum(1 for r in rows if r.decision_match)
    return ShadowStats(
        experiment_id=experiment_id or rows[0].experiment_id,
        tenant_id=tenant_id or rows[0].tenant_id,
        env=env or rows[0].env,
        sample_count=len(rows), decision_match_count=matches,
        mismatch_count=len(rows) - matches, match_rate=matches / len(rows),
        outcome_count=len(deltas),
        production_outcome_mean=sum(prod) / len(prod) if prod else None,
        counterfactual_outcome_mean=(sum(counter) / len(counter)
                                     if counter else None),
        counterfactual_delta_mean=(sum(deltas) / len(deltas)
                                   if deltas else None),
        window_start=window_start, window_end=window_end)


class ShadowLedger:
    """Collect and publish shadow facts without affecting the live path."""

    def __init__(self, *, sink: Callable[[dict[str, Any]], None] | None = None):
        self._records: list[ShadowRecord] = []
        self._sink = sink

    @property
    def records(self) -> tuple[ShadowRecord, ...]:
        return tuple(self._records)

    def record(self, **kwargs: Any) -> ShadowRecord:
        row = ShadowRecord(**kwargs)
        self._records.append(row)
        if self._sink is not None:
            self._sink(row.as_fact())
        return row

    def append(self, row: ShadowRecord) -> ShadowRecord:
        if not isinstance(row, ShadowRecord):
            raise ShadowContractError("append expects a ShadowRecord")
        self._records.append(row)
        if self._sink is not None:
            self._sink(row.as_fact())
        return row

    def stats(self, **filters: str | None) -> ShadowStats:
        return aggregate_shadow(self._records, **filters)

    def clear(self) -> None:
        self._records.clear()


# Names used by a few callers that describe the same concept differently.
ShadowDecision = ShadowRecord
ShadowReport = ShadowStats

