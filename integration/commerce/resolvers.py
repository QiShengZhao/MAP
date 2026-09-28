"""Commerce outcome adapter kept outside the Thor application package."""
from __future__ import annotations

from datetime import datetime

from thor.domain.models import AgentDecision
from thor.engine.contracts import SignalSpec
from thor.intelligence.outcome.resolvers import ResolvedSignal, ResolverError
from integration.commerce.signal_feed import (
    build_event_signals, get_event_signal_feed,
)


class CommerceOutcomeResolver:
    """Resolve the three Commerce tenant-level signals from its event feed."""

    domain = "commerce"

    def __init__(self, feed=None):
        self._feed = feed if feed is not None else get_event_signal_feed()
        self._specs: dict[str, SignalSpec] = {
            signal.name: signal for signal in build_event_signals()
        }

    async def observe(self, decision: AgentDecision, *, now: datetime) -> ResolvedSignal:
        if decision.env != "prod":
            raise ResolverError(
                f"commerce resolver only supports prod: decision={decision.id} "
                f"env={decision.env!r}"
            )
        signal_name = decision.expected_signal
        spec = self._specs.get(signal_name)
        if spec is None:
            raise ResolverError(
                f"unknown commerce signal {signal_name!r} for decision {decision.id}"
            )
        values = self._feed.signals(decision.tenant_id, now=now)
        if signal_name not in values:
            raise ResolverError(
                f"signal {signal_name!r} not present for tenant {decision.tenant_id!r}"
            )
        return ResolvedSignal(value=float(values[signal_name]), spec=spec)
