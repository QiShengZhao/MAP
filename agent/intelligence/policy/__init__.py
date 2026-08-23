"""Offline policy evaluation and contextual-bandit contracts (3F0)."""

from .ope import (
    OPEError,
    OPEReport,
    LoggedBanditEvent,
    OffPolicyEvaluator,
    ips,
    snips,
)
from .bandit import (
    BanditError,
    BanditDecision,
    BanditSnapshot,
    ContextualBandit,
    SignalFeatureAdapter,
)
from .datasets import (
    HeldOutLeakageError,
    PolicyDatasetError,
    PolicySample,
    factory_samples,
    materialize_planning,
    materialize_policy_datasets,
    materialize_tool_use,
)
from .pipeline import (
    GateAdapter, MetricComparison, PipelineConflict,
    PipelineDataInsufficient, PipelineReport, PolicyPipeline,
    PolicyPipelineError, ShadowAdapter,
)

__all__ = [
    "OPEError", "OPEReport", "LoggedBanditEvent", "OffPolicyEvaluator", "ips", "snips",
    "BanditError", "BanditDecision", "BanditSnapshot", "ContextualBandit",
    "SignalFeatureAdapter",
    "HeldOutLeakageError", "PolicyDatasetError", "PolicySample",
    "factory_samples", "materialize_planning", "materialize_policy_datasets",
    "materialize_tool_use",
    "GateAdapter", "MetricComparison", "PipelineConflict",
    "PipelineDataInsufficient", "PipelineReport", "PolicyPipeline",
    "PolicyPipelineError", "ShadowAdapter",
]
