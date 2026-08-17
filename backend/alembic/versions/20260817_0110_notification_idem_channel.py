"""二期收口批次：notification_messages 幂等键唯一约束补上 channel（B-E-1）。

修的问题：多通道 fan-out 时 enqueue_notification 对每个已启用通道插入一行，
共用同一个 idempotency_key；旧约束只有 (tenant_id, idempotency_key)，第二个
通道的行 flush 时必撞唯一键——批次 E 收口验收实测到这个 bug（同一通知发到
LINE/WhatsApp 等 ≥2 个通道会抛 IntegrityError）。改成
(tenant_id, idempotency_key, channel)，语义变成「同一事件的同一通道只发一次」，
不同通道各自独立幂等。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0110"
down_revision: Union[str, None] = "0109"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_NAME = "uq_notification_messages_tenant_idem"
_NEW_NAME = "uq_notification_messages_tenant_idem_channel"


def upgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("notification_messages"):
        return
    existing = {c["name"] for c in
                inspect(bind).get_unique_constraints("notification_messages")}
    if _NEW_NAME in existing:
        return
    with op.batch_alter_table("notification_messages") as batch:
        if _OLD_NAME in existing:
            batch.drop_constraint(_OLD_NAME, type_="unique")
        batch.create_unique_constraint(
            _NEW_NAME, ["tenant_id", "idempotency_key", "channel"])


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("notification_messages"):
        return
    existing = {c["name"] for c in
                inspect(bind).get_unique_constraints("notification_messages")}
    if _OLD_NAME in existing:
        return
    with op.batch_alter_table("notification_messages") as batch:
        if _NEW_NAME in existing:
            batch.drop_constraint(_NEW_NAME, type_="unique")
        batch.create_unique_constraint(
            _OLD_NAME, ["tenant_id", "idempotency_key"])
