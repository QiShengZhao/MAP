"""二期批次 B · B7-1：退货单行级质检记录。

``receive_return`` 此前直接按**申请数量**回补库存：买家申请退 3 件、实际寄回
1 件，库存照样加 3。不是判断错了，是质检结论根本没有落脚处——只能假设申请
即事实。

本迁移建 ``return_request_items``，并从 ``return_requests.items`` 的 JSON 快照
回填。JSON **保留不删**：它是申请当刻的快照（「买家说要退什么」），子表记的是
流程状态（「实际收到什么、能不能再卖」），职责不同。

回填口径（每一条都写在这里，不留给运行时猜）：

- ``requested_qty`` ← JSON 里的 ``qty``。
- ``received_qty``：**已收货的单据填申请量，其余填 0**。这不是「假设实收等于
  申请」，而是复述历史事实——旧代码就是按申请量回补库存的，账上那笔加库存
  确实按这个数发生过。填 0 反而会让「已回补的量」与「实收量」对不上。
- ``disposition``：``restock=True`` 的填 ``resell``（旧代码回补了库存，等价于
  判定可转售），其余留空表示**未记录**——不能推断成 scrap，那是另一个结论。

Revision ID: 0088
Revises: 0087
Create Date: 2026-08-14
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0088"
down_revision: Union[str, None] = "0087"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "return_request_items"
# 旧代码在这两个状态下已经回补过库存
_RECEIVED_STATES = ("received", "refunded")


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if insp.has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("return_request_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("order_item_id", sa.String(36), nullable=False, index=True),
        sa.Column("requested_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("received_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("condition", sa.String(16), nullable=False,
                  server_default=""),
        sa.Column("disposition", sa.String(16), nullable=False,
                  server_default=""),
        sa.Column("refund_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("note", sa.String(255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    if insp.has_table("return_requests"):
        _backfill(bind)


def _backfill(bind) -> None:
    """从 JSON 快照回填子表。

    逐条插入而非批量：存量退货单数量以千计，可读性比这点性能重要得多。
    """
    import uuid
    from datetime import datetime

    rows = bind.execute(sa.text(
        "SELECT id, tenant_id, items, status, restock FROM return_requests"
    )).fetchall()
    now = datetime.utcnow()
    ins = sa.text(
        f"INSERT INTO {_TABLE} (id, tenant_id, return_request_id, "
        "order_item_id, requested_qty, received_qty, condition, disposition, "
        "refund_cents, note, created_at) VALUES (:id, :tid, :rid, :oid, "
        ":req, :recv, '', :disp, 0, '', :ts)")
    for rid, tid, items, status, restock in rows:
        try:
            lines = json.loads(items) if isinstance(items, str) else (items or [])
        except (TypeError, ValueError):
            continue                    # 快照坏了就跳过，不猜内容
        received = str(status or "") in _RECEIVED_STATES
        for line in lines or []:
            oid = (line or {}).get("order_item_id") or ""
            qty = int((line or {}).get("qty") or 0)
            if not oid or qty <= 0:
                continue
            bind.execute(ins, {
                "id": str(uuid.uuid4()), "tid": tid or "", "rid": rid,
                "oid": oid, "req": qty,
                "recv": qty if received else 0,
                "disp": "resell" if (received and restock) else "",
                "ts": now})


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table(_TABLE):
        # 质检结论（实收/品相/处置）只存在于这张表，JSON 快照里没有。
        # 降级即永久丢失，与 0087 同理：有数据就拒绝静默丢弃。
        rows = bind.execute(sa.text(
            f"SELECT COUNT(*) FROM {_TABLE} WHERE received_qty > 0 "
            "OR disposition <> ''")).scalar()
        if rows:
            raise RuntimeError(
                f"{_TABLE} 有 {rows} 条质检记录，降级会永久丢失（JSON 快照里"
                "没有实收与处置）。确认要丢弃请先手工导出。")
        op.drop_table(_TABLE)
