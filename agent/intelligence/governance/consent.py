"""Training Consent：三态读取服务 + 共享数据集准入硬闸（3A0-6，P3，ADR-20）。

核心裁决照抄输入文档（plan.md §15.1）：**「某租户的 Agent 数据是否允许训练
共享模型必须是明确 Policy，而不是默认行为」**——``TenantPolicy.
training_consent`` 默认 ``none``；consent 过滤是 Dataset 构建期硬闸（违规=
构建失败，有拦截测试），不是可以悄悄绕过的软过滤器。

两个函数分工不同、**不要互相替代**：

- ``consent_scope_for``：查*租户当前*的 consent 设置。给「现在要不要把这个
  租户新产出的样本标记成什么 consent_scope」这类**前瞻**场景用（3E Dataset
  Factory 采样落库时调用一次，把返回值原样刻进 ``SampleMeta.consent_scope``）。
- ``assert_may_enter_shared_dataset``：判*样本自带*的 consent_scope（采集
  当时刻下的值），不重新查 TenantPolicy。这是刻意设计——租户后来改了
  consent 设置，不能让早前采集、当时明确是 none 的样本因为「现在租户同意
  了」而追溯性地变得可训练；同理，即使租户现在 consent=shared_models，
  历史上没有 consent 记录、被显式标记 ``absent`` 的样本也永远拒绝
  （batch3A-plan.md §2.4「consent 默认 none；历史无 consent 数据显式标记
  consent_scope=absent，不做追溯认定」）。**这是本模块唯一的合规底线，
  任何调用方都不能绕过它去现查 TenantPolicy 给历史样本"补认定"。**
"""
from __future__ import annotations

from sqlalchemy import select

from agent.domain.models import TenantPolicy

# TenantPolicy.training_consent 的合法取值（domain/models.py 列默认 "none"）。
CONSENT_NONE = "none"
CONSENT_OWN_MODELS = "own_models"
CONSENT_SHARED_MODELS = "shared_models"
VALID_TENANT_CONSENT_SCOPES = frozenset(
    {CONSENT_NONE, CONSENT_OWN_MODELS, CONSENT_SHARED_MODELS})

# 第四态：只会出现在 SampleMeta.consent_scope 上，绝不是 TenantPolicy 的
# 合法值——它标记「这条样本采集于 consent 追踪机制存在之前，没有对应的
# 租户 consent 记录可查」，与「租户明确选了 none」是两回事，但两者的
# 判定结果相同（都不能进共享数据集），见 assert_may_enter_shared_dataset。
CONSENT_ABSENT = "absent"


class ConsentViolation(Exception):
    """样本不满足进入共享训练数据集所需的 consent 前置条件。

    构建期抛出，不是过滤条件——3E Dataset Factory 的拦截测试断言的就是
    这个异常类型（不是「样本被静默剔除」，是「构建直接失败」）。
    """


async def consent_scope_for(db, tenant_id: str) -> str:
    """读取租户*当前*的训练 consent 设置。

    没有 TenantPolicy 行的租户视同 ``none``——默认必须是最严格的那一档，
    不能因为「还没配置」就悄悄放宽（同上方模块 docstring 的核心裁决）。
    不像 ``PolicyService.get`` 那样在缺行时插入一条默认策略行：consent
    读取是只读查询，不该有副作用地在别的调用路径上悄悄产生新的
    tenant_policies 行。
    """
    policy = (await db.execute(select(TenantPolicy).where(
        TenantPolicy.tenant_id == tenant_id))).scalar_one_or_none()
    if policy is None:
        return CONSENT_NONE
    return policy.training_consent or CONSENT_NONE


def assert_may_enter_shared_dataset(sample_meta) -> None:
    """3E Dataset Factory 的硬闸：consent_scope 非 ``shared_models`` 一律拒绝。

    ``sample_meta`` 接受任意带 ``consent_scope``/``sample_id``/``tenant_id``
    属性的对象（typing 上不强绑 ``SampleMeta``，方便未来 3E 建表后传 ORM
    行而不必先转换成 dataclass），但生产调用方应传
    ``agent.intelligence.governance.sample_meta.SampleMeta``。

    判定只有一条规则，好记：**只有 shared_models 放行，其余一律拒绝**——
    包括 none、own_models，也包括 absent（历史数据不追溯认定）。不单独对
    absent 做"更宽松"或"更严格"的特殊分支，是为了不给未来的读者留下
    「absent 是不是可以配置成放行」的错觉：它在判定逻辑里就是"不等于
    shared_models"的普通一员，只是错误信息里多解释一句原因。
    """
    scope = sample_meta.consent_scope
    if scope == CONSENT_SHARED_MODELS:
        return
    if scope == CONSENT_ABSENT:
        reason = "历史数据无 consent 记录（absent），不做追溯认定，永远拒绝"
    else:
        reason = f"consent_scope={scope!r} != {CONSENT_SHARED_MODELS!r}"
    raise ConsentViolation(
        f"sample {sample_meta.sample_id!r}（tenant="
        f"{sample_meta.tenant_id!r}）不满足共享数据集训练前置条件：{reason}")
