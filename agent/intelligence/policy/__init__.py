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
from .signal_adapter import (
    RedisDataAPISignalAdapter,
    RedisDataAPISignalFeatureAdapter,
    RedisSignalFeatureAdapter,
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
from .shadow_adapter import (
    ExperimentAuthorityReceipt, ExperimentServiceShadowAuthority,
    ExperimentShadowAuthority, PolicyShadowAdapter, ProdShadowReviewAuthority,
    ShadowExperimentRequest, ShadowSubmissionError,
)
from .local_orchestration import (
    LocalPolicyLearningOrchestrator, LocalPolicyLearningReport,
    LocalPolicyOrchestrationConflict, LocalPolicyOrchestrationError,
    LocalPolicyPipelineFactory, PolicyLearningPacingAuthority,
    PolicyLearningPacingReceipt, PolicyLearningPacingRequest,
    RewardSignalInjection,
)

__all__ = [
    "OPEError", "OPEReport", "LoggedBanditEvent", "OffPolicyEvaluator", "ips", "snips",
    "BanditError", "BanditDecision", "BanditSnapshot", "ContextualBandit",
    "SignalFeatureAdapter",
    "RedisDataAPISignalFeatureAdapter", "RedisSignalFeatureAdapter",
    "RedisDataAPISignalAdapter",
    "HeldOutLeakageError", "PolicyDatasetError", "PolicySample",
    "factory_samples", "materialize_planning", "materialize_policy_datasets",
    "materialize_tool_use",
    "GateAdapter", "MetricComparison", "PipelineConflict",
    "PipelineDataInsufficient", "PipelineReport", "PolicyPipeline",
    "PolicyPipelineError", "ShadowAdapter",
    "ExperimentAuthorityReceipt", "ExperimentServiceShadowAuthority",
    "ExperimentShadowAuthority", "PolicyShadowAdapter", "ProdShadowReviewAuthority",
    "ShadowExperimentRequest", "ShadowSubmissionError",
    "LocalPolicyLearningOrchestrator", "LocalPolicyLearningReport",
    "LocalPolicyOrchestrationConflict", "LocalPolicyOrchestrationError",
    "LocalPolicyPipelineFactory", "PolicyLearningPacingAuthority",
    "PolicyLearningPacingReceipt", "PolicyLearningPacingRequest",
    "RewardSignalInjection",
]
