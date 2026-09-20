"""Dataset construction services (phase 3E)."""

from .factory import (
    DatasetApprovalError,
    DatasetFactory,
    DatasetFrozenError,
    DatasetLeakageError,
    DatasetRepository,
    FactoryResult,
    LeakageReport,
    LakeManifestStore,
    PreparedSample,
    RawSample,
    StageManifest,
    UnknownPIIType,
    assert_dataset_leakage_free,
    assert_no_dataset_leakage,
)
from .types import (
    DATASET_SCHEMA_REGISTRY,
    DatasetSchemaError,
    DatasetSchemaTemplate,
    get_dataset_schema,
    validate_dataset_payload,
)
from .lineage import record_dataset_trajectory_lineage
from .materializers import (
    DatasetMaterializer,
    MaterializationError,
    MaterializedSample,
    PREFERENCE_SOURCES,
    materialize_distillation,
    materialize_preference,
    materialize_regression,
    materialize_sft,
)
from .metadata import (
    DatasetMetadataAuthorizationError,
    DatasetMetadataDiff,
    DatasetMetadataError,
    DatasetMetadataExport,
    DatasetMetadataExportError,
    DatasetMetadataScopeError,
    DatasetMetadataService,
    DatasetMetadataView,
    MetadataExportRequest,
)
from .parquet import (
    GovernedParquetPublisher,
    ObjectStorageSampleContentResolver,
    ParquetAuthorizationError,
    ParquetAuthorizationReceipt,
    ParquetExportRequest,
    ParquetFrozenError,
    ParquetPublishError,
    ParquetPublishResult,
    ParquetScopeError,
    ParquetSerializationError,
    ParquetStorageError,
    SampleContentResolver,
)
from .publication import (
    DatasetBuildPublicationError,
    DatasetBuildPublicationReceipt,
    DatasetBuildPublicationRequest,
    DatasetBuildPublicationService,
)

__all__ = [
    "DatasetApprovalError", "DatasetFactory", "DatasetFrozenError",
    "DatasetRepository", "FactoryResult", "DatasetLeakageError", "LeakageReport",
    "LakeManifestStore",
    "PreparedSample", "RawSample", "StageManifest", "UnknownPIIType",
    "assert_dataset_leakage_free", "assert_no_dataset_leakage",
    "DATASET_SCHEMA_REGISTRY", "DatasetSchemaError",
    "DatasetSchemaTemplate", "get_dataset_schema", "validate_dataset_payload",
    "record_dataset_trajectory_lineage",
    "DatasetMaterializer", "MaterializationError", "MaterializedSample",
    "PREFERENCE_SOURCES", "materialize_distillation", "materialize_preference",
    "materialize_regression", "materialize_sft",
    "DatasetMetadataAuthorizationError", "DatasetMetadataDiff",
    "DatasetMetadataError", "DatasetMetadataExport", "DatasetMetadataExportError",
    "DatasetMetadataScopeError", "DatasetMetadataService", "DatasetMetadataView",
    "MetadataExportRequest",
    "GovernedParquetPublisher", "ParquetAuthorizationError", "ParquetAuthorizationReceipt",
    "ObjectStorageSampleContentResolver", "SampleContentResolver",
    "ParquetExportRequest", "ParquetFrozenError", "ParquetPublishError",
    "ParquetPublishResult", "ParquetScopeError", "ParquetSerializationError",
    "ParquetStorageError",
    "DatasetBuildPublicationError", "DatasetBuildPublicationReceipt",
    "DatasetBuildPublicationRequest", "DatasetBuildPublicationService",
]
