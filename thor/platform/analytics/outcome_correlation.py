"""Exact DecisionOutcome correlation contract.

Decision outcomes and CommerceSignals live in different authorities.  This
module deliberately refuses temporal/user heuristics: a signal is linked only
when its durable id and tenant/environment exactly match the outcome scope.
Metric identity is resolved through the existing Metric Registry snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from thor.data.analytics.metrics.registry import canonical_metric_name


OUTCOME_CORRELATION_VERSION = 1


class OutcomeCorrelationError(ValueError):
    """A purported outcome correlation violates an authority boundary."""


@dataclass(frozen=True)
class OutcomeCorrelation:
    version: int
    decision_id: str
    tenant_id: str
    env: str
    metric_name: str
    metric_version: int
    source_signal_id: str
    status: str
    reason: str = ""


def explain_outcome(*, decision: Any, outcome: Any, metric: Any | None,
                   metric_version_row: Any | None = None,
                   signal: Any | None = None) -> OutcomeCorrelation:
    """Explain an outcome using exact persisted identities only.

    ``metric`` is a row from the platform Metric Registry and
    ``metric_version_row`` is the immutable version snapshot when explaining a
    historical outcome. ``signal`` is an optional row from the ORDER
    CommerceSignal authority. A missing identity is an explicit non-match,
    never an inferred association.
    """
    if outcome.decision_id != decision.id:
        raise OutcomeCorrelationError("outcome decision_id does not match")
    if outcome.tenant_id != decision.tenant_id or outcome.env != decision.env:
        raise OutcomeCorrelationError("decision/outcome tenant or env mismatch")

    expected = canonical_metric_name(str(decision.expected_signal or ""))
    metric_name = str(getattr(outcome, "metric_name", "") or "")
    metric_version = int(getattr(outcome, "metric_version", 0) or 0)
    if metric is None or not expected or not metric_name or metric_version < 1:
        return OutcomeCorrelation(
            version=0, decision_id=decision.id, tenant_id=decision.tenant_id,
            env=decision.env, metric_name="", metric_version=0,
            source_signal_id="", status="unmatched",
            reason="metric_registry_identity_missing")
    if str(metric.name) != metric_name or metric_name != expected:
        raise OutcomeCorrelationError("metric identity does not match decision")
    if str(getattr(metric, "status", "active")) != "active":
        return OutcomeCorrelation(
            version=0, decision_id=decision.id, tenant_id=decision.tenant_id,
            env=decision.env, metric_name="", metric_version=0,
            source_signal_id="", status="unmatched", reason="metric_inactive")
    if metric_version_row is not None:
        if (str(getattr(metric_version_row, "spec_id", "")) !=
                str(getattr(metric, "id", "")) or
                int(getattr(metric_version_row, "version", 0) or 0) != metric_version):
            return OutcomeCorrelation(
                version=0, decision_id=decision.id, tenant_id=decision.tenant_id,
                env=decision.env, metric_name="", metric_version=0,
                source_signal_id="", status="unmatched",
                reason="metric_version_not_available")
    elif int(getattr(metric, "current_version", 0) or 0) != metric_version:
        return OutcomeCorrelation(
            version=0, decision_id=decision.id, tenant_id=decision.tenant_id,
            env=decision.env, metric_name="", metric_version=0,
            source_signal_id="", status="unmatched",
            reason="metric_version_not_current")

    source_signal_id = str(getattr(outcome, "source_signal_id", "") or "")
    if source_signal_id:
        if signal is None:
            return OutcomeCorrelation(
                version=OUTCOME_CORRELATION_VERSION,
                decision_id=decision.id, tenant_id=decision.tenant_id,
                env=decision.env, metric_name=metric_name,
                metric_version=metric_version, source_signal_id="",
                status="unmatched", reason="signal_authority_not_loaded")
        if (str(signal.id) != source_signal_id or
                str(signal.tenant_id) != decision.tenant_id or
                str(signal.env) != decision.env):
            raise OutcomeCorrelationError("source signal scope or id mismatch")
        return OutcomeCorrelation(
            version=OUTCOME_CORRELATION_VERSION,
            decision_id=decision.id, tenant_id=decision.tenant_id,
            env=decision.env, metric_name=metric_name,
            metric_version=metric_version, source_signal_id=source_signal_id,
            status="signal_linked")

    # Metric linkage is real and auditable; absence of a source signal is not
    # permission to manufacture one from time, user, session, or payload.
    return OutcomeCorrelation(
        version=OUTCOME_CORRELATION_VERSION,
        decision_id=decision.id, tenant_id=decision.tenant_id,
        env=decision.env, metric_name=metric_name,
        metric_version=metric_version, source_signal_id="",
        status="metric_linked")


__all__ = ["OUTCOME_CORRELATION_VERSION", "OutcomeCorrelation",
           "OutcomeCorrelationError", "explain_outcome"]
