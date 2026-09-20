"""support messages table, order linkage and guest tickets

工单对话原本存在 support_tickets.messages 这个 JSON 列里，每追加一条都要
整体读改写；客户和客服同时回复时，后提交的会用自己那份旧快照覆盖对方刚写
的消息，对话直接丢一条。改成一条消息一行，追加只 INSERT。

同时补上跨境商城真正需要的两件事：
- order_id：跨境客服绝大多数问题都是「我的包裹在哪」，工单不挂订单，
  客服每次都要人工去翻
- 访客工单：访客能免登录下单，却开不了工单，报修无门

最后重跑 RLS_SQL，让新表 support_messages 也带上租户隔离策略。

Revision ID: 0028
Revises: 0027
Create Date: 2026-08-06
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0028"
down_revision: Union[str, None] = "0027"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing(bind, table: str) -> set:
    """表不存在时返回空集，调用方据此跳过——0001 会 create_all 当前模型，
    全新库上这些对象往往已经存在，无判断的 DDL 会炸掉整条迁移链。"""
    insp = inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()

    if "support_messages" not in tables:
        op.create_table(
            "support_messages",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("ticket_id", sa.String(36), nullable=False),
            sa.Column("author_kind", sa.String(16), nullable=False,
                      server_default="customer"),
            sa.Column("user_id", sa.String(36), nullable=True),
            sa.Column("author_name", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        for name, cols in (
                ("ix_support_messages_tenant_id", ["tenant_id"]),
                ("ix_support_messages_ticket_id", ["ticket_id"]),
                ("ix_support_messages_created_at", ["created_at"]),
                ("ix_support_messages_ticket_created",
                 ["ticket_id", "created_at"])):
            op.create_index(name, "support_messages", cols)

    if "support_tickets" not in tables:
        return                       # 0026 尚未建表，没有可迁移的内容

    have = _existing(bind, "support_tickets")
    for col in (
            sa.Column("order_id", sa.String(36), nullable=True),
            sa.Column("guest_email", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("message_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("last_reply_at", sa.DateTime(), nullable=True),
            sa.Column("closed_at", sa.DateTime(), nullable=True)):
        if col.name not in have:
            op.add_column("support_tickets", col)

    idx = {i["name"] for i in inspect(bind).get_indexes("support_tickets")}
    if "ix_support_tickets_order" not in idx:
        op.create_index("ix_support_tickets_order", "support_tickets",
                        ["order_id"])
    if "ix_support_tickets_tenant_status" not in idx:
        op.create_index("ix_support_tickets_tenant_status", "support_tickets",
                        ["tenant_id", "status"])

    # status 从 16 放宽到 20：pending_customer 已占 16 字符，再长一点的状态
    # 会被截断或直接报错。user_id 放开为空是给访客工单用的。
    with op.batch_alter_table("support_tickets") as batch:
        batch.alter_column("status", type_=sa.String(20),
                           existing_type=sa.String(16), existing_nullable=False)
        batch.alter_column("user_id", existing_type=sa.String(36),
                           nullable=True)

    _migrate_json_messages()

    # 访客工单的历史行没有 last_reply_at，回填成创建时间，避免排序时排到最前
    op.execute(text("UPDATE support_tickets "
                    "SET last_reply_at = created_at WHERE last_reply_at IS NULL"))

    if op.get_bind().dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def _migrate_json_messages() -> None:
    """把 0026 已上线的 JSON 对话搬进 support_messages，一条都不丢。"""
    conn = op.get_bind()
    rows = conn.execute(text(
        "SELECT id, tenant_id, messages FROM support_tickets")).fetchall()
    moved = 0
    for ticket_id, tenant_id, raw in rows:
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                raw = []
        count = 0
        for msg in raw or []:
            if not isinstance(msg, dict) or not (msg.get("body") or "").strip():
                continue
            conn.execute(text("""
                INSERT INTO support_messages
                    (id, tenant_id, ticket_id, author_kind, user_id,
                     author_name, body, created_at)
                VALUES (:id, :tid, :ticket, 'customer', :uid, '', :body,
                        COALESCE(CAST(:created AS timestamp), CURRENT_TIMESTAMP))
            """), {
                "id": msg.get("id") or f"{ticket_id}-{count}",
                "tid": tenant_id,
                "ticket": ticket_id,
                "uid": msg.get("user_id"),
                "body": msg["body"],
                "created": msg.get("created_at"),
            })
            count += 1
        if count:
            conn.execute(text(
                "UPDATE support_tickets SET message_count = :n WHERE id = :id"),
                {"n": count, "id": ticket_id})
            moved += count
    if moved:
        print(f"[0028] migrated {moved} support messages out of the JSON column")


def downgrade() -> None:
    bind = op.get_bind()
    have = _existing(bind, "support_tickets")
    if have:
        idx = {i["name"] for i in inspect(bind).get_indexes("support_tickets")}
        for name in ("ix_support_tickets_tenant_status",
                     "ix_support_tickets_order"):
            if name in idx:
                op.drop_index(name, table_name="support_tickets")
        for col in ("closed_at", "last_reply_at", "message_count",
                    "guest_email", "order_id"):
            if col in have:
                op.drop_column("support_tickets", col)
    if "support_messages" in inspect(bind).get_table_names():
        op.drop_table("support_messages")
