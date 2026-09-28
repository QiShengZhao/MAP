"""二期批次 B · B2-1：运单行明细表，并解除「一单一运单」的结构性锁死。

``shipments.order_id`` 此前是 ``unique=True``——部分发货不是「没实现」，是被
DB 约束锁死的：``ship_batch`` 遇到已有 shipment 时走的是**覆写** carrier /
tracking_no（把上一个包裹的运单号直接抹掉），而不是新建第二条。

本迁移做三件事：

1. 建 ``shipment_items``（``shipment_id`` / ``order_item_id`` / ``qty``），
   让「这个包裹里装了哪几行、各几件」有地方落。
2. 把 ``shipments.order_id`` 的唯一约束降级为普通索引。
3. 给存量 shipment 回填明细。

**回填口径**：存量每条 shipment 覆盖该订单的**全部**行、每行全部 qty。这不是
猜测而是可证明的——去掉唯一约束之前，一个订单至多一条 shipment，且
``ship_batch`` 加载订单全部 OrderItem 并扣每行全部 qty，没有子集选择参数。
所以历史上「发过货」必然等于「整单全发」，与 0083 回填 ``shipped_qty`` 的口径
是同一套事实，两者必须一致，否则明细与汇总对不上账。

**降级说明**：``downgrade()`` 会尝试恢复唯一约束。若届时库里已存在一单多运单
的数据，这一步**会失败**——这是有意的。悄悄删掉多出来的运单以满足约束，等于
丢掉真实的发货记录；宁可让降级停下来由人处理。

Revision ID: 0084
Revises: 0083
Create Date: 2026-08-13
"""
import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

revision: str = "0084"
down_revision: Union[str, None] = "0083"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX = "ix_shipments_order_id"

# 只给「还没有明细」的 shipment 回填，重跑不会产生重复行。
SELECT_UNBACKFILLED = """
SELECT s.id AS shipment_id, s.tenant_id AS tenant_id,
       oi.id AS order_item_id, oi.qty AS qty
FROM shipments s
JOIN order_items oi ON oi.order_id = s.order_id
WHERE NOT EXISTS (
    SELECT 1 FROM shipment_items si WHERE si.shipment_id = s.id
)
"""

INSERT_ITEM = """
INSERT INTO shipment_items (id, tenant_id, shipment_id, order_item_id, qty)
VALUES (:id, :tenant_id, :shipment_id, :order_item_id, :qty)
"""


def backfill_shipment_items(bind) -> int:
    """给存量运单补明细；返回写入行数。

    提成模块级函数是为了让测试执行**这一份**而不是它的副本——测试环境用
    create_all 建表、根本不跑迁移，回填又恰恰是本迁移唯一有判断的部分。
    """
    rows = bind.execute(text(SELECT_UNBACKFILLED)).mappings().all()
    for row in rows:
        bind.execute(text(INSERT_ITEM), {
            "id": str(uuid.uuid4()),
            "tenant_id": row["tenant_id"],
            "shipment_id": row["shipment_id"],
            "order_item_id": row["order_item_id"],
            "qty": int(row["qty"] or 0),
        })
    return len(rows)


def _drop_unique_on_order_id(bind) -> None:
    """去掉 order_id 上的唯一性，命名约束与唯一索引两种形态都要覆盖。

    列级 ``unique=True`` 在 Postgres 上落成命名唯一约束，在 SQLite 上则可能
    表现为表 DDL 里的匿名 UNIQUE 或一条唯一索引——只处理一种就会漏。
    """
    insp = inspect(bind)
    for uc in insp.get_unique_constraints("shipments"):
        if list(uc.get("column_names") or []) == ["order_id"] and uc.get("name"):
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table("shipments") as batch:
                    batch.drop_constraint(uc["name"], type_="unique")
            else:
                op.drop_constraint(uc["name"], "shipments", type_="unique")
    for idx in inspect(bind).get_indexes("shipments"):
        if idx.get("unique") and list(idx.get("column_names") or []) == ["order_id"]:
            op.drop_index(idx["name"], table_name="shipments")


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table("shipments"):
        return                  # 0001 用 create_all 的环境，表由模型直接建

    if not insp.has_table("shipment_items"):
        op.create_table(
            "shipment_items",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("shipment_id", sa.String(36),
                      sa.ForeignKey("shipments.id"), nullable=False),
            sa.Column("order_item_id", sa.String(36),
                      sa.ForeignKey("order_items.id"), nullable=False),
            sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index("ix_shipment_items_tenant_id", "shipment_items",
                        ["tenant_id"])
        op.create_index("ix_shipment_items_shipment_id", "shipment_items",
                        ["shipment_id"])
        op.create_index("ix_shipment_items_order_item_id", "shipment_items",
                        ["order_item_id"])

    _drop_unique_on_order_id(bind)
    existing = {i["name"] for i in inspect(bind).get_indexes("shipments")}
    if _INDEX not in existing:
        op.create_index(_INDEX, "shipments", ["order_id"])

    backfill_shipment_items(bind)


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table("shipments"):
        return
    if insp.has_table("shipment_items"):
        op.drop_table("shipment_items")
    if _INDEX in {i["name"] for i in insp.get_indexes("shipments")}:
        op.drop_index(_INDEX, table_name="shipments")
    # 库里若已有一单多运单，这一步会失败——见模块 docstring，这是有意的。
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("shipments") as batch:
            batch.create_unique_constraint("uq_shipments_order_id",
                                           ["order_id"])
    else:
        op.create_unique_constraint("uq_shipments_order_id", "shipments",
                                    ["order_id"])
