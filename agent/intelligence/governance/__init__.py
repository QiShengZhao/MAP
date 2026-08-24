"""P 平台线 · Governance（3A0-6，P3 不可追溯项，ADR-20）。

数据治理十二项（plan.md §15.1，输入文档 §33）里，本子包这一批只交付两块——
其余（Retention/Deletion/Right to Forget/Data Export/Dataset Approval 等）
留给各自的后续任务（见 batch3A-plan.md §9「后续批次钩子」与 3A6/3E 系列）：

- ``consent.py``：Training Consent。``TenantPolicy.training_consent`` 三态
  （none/own_models/shared_models，默认 none）的读取服务 ``consent_scope_for``
  + 共享数据集准入硬闸 ``assert_may_enter_shared_dataset``——3E Dataset
  Factory 构建训练集时必须调用的那道闸，本任务先把函数与测试落好。
- ``sample_meta.py``：Sample 治理字段（§34 十二字段全量）的契约 dataclass
  ``SampleMeta``。**只是契约，不建表**——落表是 3E Dataset Factory 的范围
  （plan.md §15.2；同一份字段定义，3E 建表时直接照抄，不重新设计治理口径）。

三期只判定 consent 的 none/shared_models 两态（own_models 是「租户自有
模型训练」的占位，见 batch3A-plan.md §9 后续批次钩子表），但 TenantPolicy
的枚举从第一天就收三态，不留将来改列的债。
"""
from agent.intelligence.governance.consent import (
    CONSENT_ABSENT, CONSENT_NONE, CONSENT_OWN_MODELS, CONSENT_SHARED_MODELS,
    VALID_TENANT_CONSENT_SCOPES, ConsentViolation,
    assert_may_enter_shared_dataset, consent_scope_for)
from agent.intelligence.governance.sample_meta import SampleMeta, SampleMetaError
from agent.intelligence.governance.local_hardening import (
    AclDrillReceipt, BackupRestoreReceipt, CHAOS_SCENARIOS,
    ChaosScenarioReceipt, HardeningScope, LoadDrillReceipt,
    LocalAclDrill, LocalBackupRestoreDrill, LocalChaosDrill,
    LocalHardeningError, LocalLoadDrill,
)

__all__ = [
    "CONSENT_ABSENT", "CONSENT_NONE", "CONSENT_OWN_MODELS",
    "CONSENT_SHARED_MODELS", "VALID_TENANT_CONSENT_SCOPES",
    "ConsentViolation", "assert_may_enter_shared_dataset",
    "consent_scope_for", "SampleMeta", "SampleMetaError",
    "AclDrillReceipt", "BackupRestoreReceipt", "CHAOS_SCENARIOS",
    "ChaosScenarioReceipt", "HardeningScope", "LoadDrillReceipt",
    "LocalAclDrill", "LocalBackupRestoreDrill", "LocalChaosDrill",
    "LocalHardeningError", "LocalLoadDrill",
]
