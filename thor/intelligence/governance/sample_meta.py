"""Sample 治理字段契约（3A0-6，P3，plan.md §15.2/§34 十二字段全量）。

十二字段：``sample_id / tenant_id / source / consent_scope / trajectory_id /
dataset_id / privacy_class / redaction_version / label_source /
quality_score / created_at / retention``——「Sample 表从第一天含全字段」
（plan.md §15.2）。

本任务**只交付这份契约 dataclass + 构造期校验**，不建表：建表是 3E Dataset
Factory 的范围（batch3A-plan.md §9「后续批次钩子」——"Sample 治理字段全 12
项（含暂不消费的 label_source/redaction_version），不留则 3E 接入时改 DDL
版本"）。3E 建表时字段名/语义直接照抄这里，不用重新设计一遍治理口径；
本模块与 ``consent.py`` 是同一批交付，``assert_may_enter_shared_dataset``
消费的正是这个 dataclass 的 ``consent_scope``/``sample_id``/``tenant_id``。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

# 与 consent.py 的 VALID_TENANT_CONSENT_SCOPES 不同：这里额外允许 "absent"
# ——一条*样本*的 consent_scope 可以是"历史数据没有 consent 记录"这个第四态
# （batch3A-plan.md §2.4），而 TenantPolicy.training_consent 列本身没有这个
# 取值（租户策略要么是明确的三态之一，"absent" 只描述样本采集时的缺失状态）。
_VALID_SAMPLE_CONSENT_SCOPES = frozenset(
    {"none", "own_models", "shared_models", "absent"})


class SampleMetaError(Exception):
    """Sample 治理字段构造期校验失败。构造期抛出，不进入运行时——字段形状
    错了就不该让这条样本继续往下游流动（与 engine.contracts.ContractError
    同一纪律）。"""


def _require_nonempty(sample_id_for_error: str, field: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise SampleMetaError(
            f"sample {sample_id_for_error!r}: field {field!r} is required "
            "and cannot be empty")


@dataclass(frozen=True)
class SampleMeta:
    """一条训练/评测样本的治理元数据（不是样本内容本身——内容归 3E 的
    Sample 表另一部分列）。

    十二字段全部**没有默认值**，构造时必须逐个显式传入：省一个字段就是
    "新样本天生缺治理字段"，与本任务要修正的问题背道而驰，所以连"忘了
    传"这种情况都不该被 Python 允许静默通过（漏传直接 TypeError，不需要
    额外代码去检查"有没有传"）。

    ``__post_init__`` 在此基础上再做语义校验：

    - ``sample_id`` / ``tenant_id`` / ``source`` / ``privacy_class`` /
      ``redaction_version`` / ``label_source`` / ``retention``：必须非空
      字符串——这些字段留空没有任何合理业务含义，只可能是"忘了填"。
    - ``consent_scope``：必须落在 none/own_models/shared_models/absent
      四态之一（见上方 ``_VALID_SAMPLE_CONSENT_SCOPES`` 的注释，为什么比
      TenantPolicy 的三态多一个 absent）。
    - ``created_at``：必须是 ``datetime`` 实例。
    - ``quality_score``：必须落在 ``[0.0, 1.0]``。
    - ``trajectory_id`` / ``dataset_id``：**允许空字符串**，不做非空校验
      ——这不是遗漏，是显式设计：
      · ``trajectory_id`` 可以为空，因为不是所有样本都来自轨迹（例如 3E
        的 synthetic 样本，plan.md §15.3 六字段标记体系里没有 trajectory
        这个必需前提）；
      · ``dataset_id`` 可以为空，因为样本产出时可能还没被分配进任何
        Dataset 版本（先有样本、后建 Dataset manifest 是正常时序）。
      要求它们非空反而会逼调用方在没有真实值时编一个假 id 填进去，那才是
      "静默做错事"的又一种形态。
    """

    sample_id: str
    tenant_id: str
    source: str
    consent_scope: str
    trajectory_id: str
    dataset_id: str
    privacy_class: str
    redaction_version: str
    label_source: str
    quality_score: float
    created_at: datetime
    retention: str

    def __post_init__(self) -> None:
        _require_nonempty(self.sample_id, "sample_id", self.sample_id)
        _require_nonempty(self.sample_id, "tenant_id", self.tenant_id)
        _require_nonempty(self.sample_id, "source", self.source)
        if self.consent_scope not in _VALID_SAMPLE_CONSENT_SCOPES:
            raise SampleMetaError(
                f"sample {self.sample_id!r}: consent_scope="
                f"{self.consent_scope!r} not in "
                f"{sorted(_VALID_SAMPLE_CONSENT_SCOPES)}")
        _require_nonempty(self.sample_id, "privacy_class", self.privacy_class)
        _require_nonempty(self.sample_id, "redaction_version",
                          self.redaction_version)
        _require_nonempty(self.sample_id, "label_source", self.label_source)
        _require_nonempty(self.sample_id, "retention", self.retention)
        if not isinstance(self.created_at, datetime):
            raise SampleMetaError(
                f"sample {self.sample_id!r}: created_at must be a "
                f"datetime, got {type(self.created_at).__name__}")
        if not isinstance(self.quality_score, (int, float)) or isinstance(
                self.quality_score, bool) or not (
                0.0 <= float(self.quality_score) <= 1.0):
            raise SampleMetaError(
                f"sample {self.sample_id!r}: quality_score="
                f"{self.quality_score!r} must be a number within "
                "[0.0, 1.0]")
