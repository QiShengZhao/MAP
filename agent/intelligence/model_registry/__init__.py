"""Model Registry admission and deployment control plane (3E3-3/3E3-4)."""

from .service import (
    BenchmarkEvidence,
    DeploymentService,
    ModelRegistryService,
    admit_model_version,
    ModelAdmissionError,
    ModelAdmissionService,
    ModelDeploymentService,
    OpenAICompatibilityError,
    validate_openai_compatible_endpoint,
)
from .artifact_admission import (
    ModelArtifactAdmissionReceipt,
    ModelRegistryArtifactAdmissionService,
)

__all__ = [
    "BenchmarkEvidence",
    "DeploymentService",
    "ModelAdmissionError",
    "ModelAdmissionService",
    "ModelDeploymentService",
    "ModelRegistryService",
    "OpenAICompatibilityError",
    "validate_openai_compatible_endpoint",
    "admit_model_version",
    "ModelArtifactAdmissionReceipt", "ModelRegistryArtifactAdmissionService",
]
