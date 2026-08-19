"""Stable 3D2 execution import surface.

Kept separate from ``service.py`` so the persistence authority can evolve
without changing the runtime contracts consumed by runners and schedulers.
"""
from .analysis import (
    ABAnalysisReport, ABAnalyzer, AnalysisError, GuardrailEvaluation,
    GuardrailRule, InMemoryReportRegistry, MetricRegistryReport,
    MetricNotRegisteredError, analyze_ab,
)
from .mab import (
    MABAssignment, MABContractError, MABObservation, MABRouter,
    MultiArmedBandit,
)
from .rollout import (
    ProgressiveRollout, RolloutError, RolloutEvent, RolloutGate,
    RolloutSnapshot, RolloutStage, RolloutStateMachine, RolloutStatus,
    RolloutTransitionError, ROLLOUT_STAGES,
)
from .shadow import (
    ShadowContractError, ShadowDecision, ShadowLedger, ShadowRecord,
    ShadowReport, ShadowStats, aggregate_shadow,
)

__all__ = [
    "ABAnalysisReport", "ABAnalyzer", "AnalysisError", "GuardrailEvaluation",
    "GuardrailRule", "InMemoryReportRegistry", "MetricRegistryReport",
    "MetricNotRegisteredError", "analyze_ab", "MABAssignment", "MABContractError",
    "MABObservation", "MABRouter", "MultiArmedBandit", "ProgressiveRollout",
    "RolloutError", "RolloutEvent", "RolloutGate", "RolloutSnapshot",
    "RolloutStage", "RolloutStateMachine", "RolloutStatus",
    "RolloutTransitionError", "ROLLOUT_STAGES", "ShadowContractError",
    "ShadowDecision", "ShadowLedger", "ShadowRecord", "ShadowReport",
    "ShadowStats", "aggregate_shadow",
]
