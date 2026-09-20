"""Training orchestration and reproducibility contracts (3E4-2)."""

from .reproducibility import (
    ReproducibilityError,
    ReproducibilityResult,
    ReproducibleTrainingRun,
    ReproducibilityService,
    TrainingOrchestrator,
    TrainingSpec,
    TrainerOutput,
    compare_metrics,
    compare_reproducibility,
    reproducibility_test,
    spec_fingerprint,
)
from .lineage import (
    FullLineageError,
    LineageWriteReport,
    model_datasets,
    model_samples,
    model_trajectories,
    record_full_lineage,
    sample_models,
    trajectory_models,
)
from .submission_service import TrainingSubmissionError, TrainingSubmissionService

__all__ = [
    "ReproducibilityError", "ReproducibilityResult",
    "ReproducibleTrainingRun", "ReproducibilityService",
    "TrainingOrchestrator", "TrainingSpec", "TrainerOutput",
    "compare_metrics", "compare_reproducibility",
    "reproducibility_test", "spec_fingerprint",
    "FullLineageError", "LineageWriteReport", "record_full_lineage",
    "model_datasets", "model_samples", "model_trajectories", "sample_models",
    "trajectory_models",
    "TrainingSubmissionError", "TrainingSubmissionService",
]
