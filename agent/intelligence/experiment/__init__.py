"""Experiment Service authority (3D0/3D1)."""

from agent.intelligence.experiment.service import (AssignmentError,
                                                  ExperimentServiceError,
                                                  HoldoutViolation,
                                                  UnknownExperimentUnit,
                                                  GuardrailStopResult,
                                                  ExperimentService,
                                                  assert_apply_allowed,
                                                  assert_not_holdout,
                                                  create_experiment,
                                                  assign_unit,
                                                  evaluate_and_maybe_stop,
                                                  is_holdout,
                                                  record_result,
                                                  register_domain_pack)

__all__ = [
    "AssignmentError", "ExperimentServiceError", "HoldoutViolation",
    "UnknownExperimentUnit", "GuardrailStopResult", "create_experiment",
    "ExperimentService",
    "assign_unit", "evaluate_and_maybe_stop", "is_holdout",
    "assert_not_holdout", "assert_apply_allowed", "record_result",
    "register_domain_pack",
]

# 3D2 execution contracts live separately from the persistence authority.
from agent.intelligence.experiment.execution import (  # noqa: E402
    ABAnalysisReport, ABAnalyzer, MABAssignment, MABObservation, MABRouter,
    RolloutGate, RolloutStage, RolloutStateMachine, RolloutStatus,
    ShadowLedger, ShadowRecord, ShadowStats,
)

__all__ += [
    "ABAnalysisReport", "ABAnalyzer", "MABAssignment", "MABObservation",
    "MABRouter", "RolloutGate", "RolloutStage", "RolloutStateMachine",
    "RolloutStatus", "ShadowLedger", "ShadowRecord", "ShadowStats",
]
