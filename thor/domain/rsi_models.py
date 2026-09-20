"""RSI 部署史落库（二期收口批次：F-20 之后补的验收缺口——``engine.rsi.
pacing`` 的部署史此前全靠调用方现造列表传入，全仓没有任何代码在 apply
成功后写记录，连续两次 apply 每次都被判「首次部署」天然放行）。

这张表是 ``agent.engine.rsi.deployment_history.DeploymentHistoryRepo`` 协议
的 SQLAlchemy 落地（见 ``app.infra.rsi_deployment_repo.SqlDeploymentHistoryRepo``），
不是引擎层的一部分——引擎只声明「需要什么形状的历史」，不知道也不该
知道它存在哪张表里。
"""
from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class RsiDeploymentRecord(Base):
    """一次 RSI 自改进部署的审计记录。

    ``resource_key`` 是这次部署挂靠的资源标识——按 ``level`` 分别是
    playbook_id（L-A/L-C）/ prompt_id（L-B）/ tool_name（L-D）/ 模型路由
    配置 target（L-A · MODEL）；本表域无关，不解释这个字符串的领域含义，
    只要求非空。

    两条索引分别服务 pacing 的两条规则：
    - ``ix_..._env_resource``：规则 1（同一资源的重部署间隔）按
      tenant_id + env + resource_key 过滤。
    - ``ix_..._env_deployed_at``：规则 2（同 env 全平台 7 天滚动窗上限）
      按 tenant_id + env + deployed_at 做范围扫描。
    """

    __tablename__ = "rsi_deployment_records"
    __table_args__ = (
        Index("ix_rsi_deployment_records_env_resource",
              "tenant_id", "env", "resource_key"),
        Index("ix_rsi_deployment_records_env_deployed_at",
              "tenant_id", "env", "deployed_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    env: Mapped[str] = mapped_column(String(16))
    resource_key: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(8), default="")
    change_summary: Mapped[str] = mapped_column(Text, default="")
    deployed_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
