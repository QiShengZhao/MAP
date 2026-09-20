"""``agent.engine.rsi.deployment_history.DeploymentHistoryRepo`` 的 SQLAlchemy
落地：真正把部署记录写进 ``rsi_deployment_records`` 表（表归属见
``app.infra.db_bindings.TABLE_DB`` —— 随 PLATFORM，RSI 是引擎/平台级
治理概念，不属于任何单一业务域）。

引擎层（``agent.engine.rsi.deployment_history``）只声明协议，本模块是它
在 infra 层的一个实现——这是 F-9 系列一贯的边界原则（引擎不写库）在
RSI 部署史这个新切片上的延伸。
"""
from __future__ import annotations

from sqlalchemy import select

from thor.domain.rsi_models import RsiDeploymentRecord
from thor.engine.rsi.pacing import DeploymentRecord
from thor_platform.db import session_for
from thor_platform.db_bindings import PLATFORM


class SqlDeploymentHistoryRepo:
    """按逻辑库落地；每次调用各自开一个会话，不跨请求持有连接。"""

    def __init__(self, db_name: str = PLATFORM) -> None:
        self._db_name = db_name

    async def history(self, *, env: str, tenant_id: str = ""
                      ) -> tuple[DeploymentRecord, ...]:
        async with session_for(self._db_name) as session:
            stmt = select(RsiDeploymentRecord).where(
                RsiDeploymentRecord.env == env,
                RsiDeploymentRecord.tenant_id == tenant_id)
            rows = (await session.scalars(stmt)).all()
        return tuple(
            DeploymentRecord(
                playbook_id=row.resource_key, env=row.env,
                deployed_at=row.deployed_at, tenant_id=row.tenant_id,
                level=row.level, change_summary=row.change_summary)
            for row in rows)

    async def record(self, record: DeploymentRecord) -> None:
        async with session_for(self._db_name) as session:
            session.add(RsiDeploymentRecord(
                tenant_id=record.tenant_id, env=record.env,
                resource_key=record.playbook_id, level=record.level,
                change_summary=record.change_summary,
                deployed_at=record.deployed_at))
            await session.commit()
