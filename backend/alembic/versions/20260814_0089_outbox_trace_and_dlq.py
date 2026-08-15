"""二期批次 B · B8-2/B8-6：事件信封补关联标识，重试耗尽进死信。

信封此前只有 ``{id, tenant_id, type, aggregate_type, aggregate_id, payload}``：
没有时间戳（下游只能拿收到的时刻当发生的时刻）、没有版本号（改字段含义时消费
方只能靠 try/except 猜）、没有关联标识（排查只能靠时间对齐日志，一个租户并发
下十单就再也分不清哪条事件属于哪一单）。

``ts`` 与 ``schema_version`` 由既有列算得出来，只有 ``trace_id`` 要落库：

- ``trace_id``：引发这件事的 HTTP 请求。空 = 无关联记录（后台任务、存量行）。
  **存量不回填**——那些事件当初就没有关联信息，编一个等于伪造证据。

死信（``status='dead'``）不需要改表结构：``status`` 本就是自由字符串。这里一并
说明口径——重试耗尽的行此前永久停在 ``failed``，既不再被选中（``WHERE attempts
< max_attempts``）也没有任何告警，事件无声无息地不见了。分出独立终态之后，
``dead_letter_events`` 查得到、``replay_event`` 重投得了。

Revision ID: 0089
Revises: 0088
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0089"
down_revision: Union[str, None] = "0088"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "erp_outbox_events"
_COLUMN = "trace_id"


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return                  # 0001 用 create_all 的环境，表由模型直接建
    if _COLUMN not in {c["name"] for c in insp.get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(64),
                                        nullable=False, server_default=""))


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    # 降级前把死信放回队列：'dead' 是本次引入的状态值，降级后没有任何代码认得
    # 它，那些行会永久滞留且不再被任何查询选中。放回队列至少还会被重试。
    bind.execute(sa.text(
        f"UPDATE {_TABLE} SET status='failed', attempts=0 "
        "WHERE status='dead'"))
    if _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}:
        op.drop_column(_TABLE, _COLUMN)