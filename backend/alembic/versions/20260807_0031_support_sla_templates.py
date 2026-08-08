"""support SLA fields + reply templates

Revision ID: 0031
Revises: 0030
Create Date: 2026-08-07

跨境客服基线：工单 SLA/时区/分派字段 + 话术模板表与种子数据。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0031"
down_revision: Union[str, None] = "0030"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SEED = [
    ("en", "shipping", "Tracking update",
     "Hi, thanks for reaching out. Your shipment is in transit. "
     "You can follow live tracking on the order page. "
     "Reply here if the status stalls for more than 48 hours."),
    ("en", "returns", "Return window",
     "Hi, you can open a return from the order page within the eligible window. "
     "Once approved we will email the return label. Please keep the original packaging."),
    ("en", "invoice", "VAT / invoice",
     "Hi, we can issue a commercial invoice / VAT receipt for this order. "
     "Please reply with your company legal name, VAT ID (if any), and billing address."),
    ("en", "compliance", "Compliance documents",
     "Hi, for regulated items we can share the available certificates "
     "(e.g. CE / FCC / UN38.3) on request. Tell us which market you need them for."),
    ("ja", "shipping", "配送状況",
     "お問い合わせありがとうございます。ご注文の荷物は輸送中です。"
     "注文ページで追跡できます。48時間以上更新がない場合はご連絡ください。"),
    ("ja", "invoice", "請求書 / VAT",
     "請求書（インボイス）を発行できます。会社の正式名称・VAT番号（あれば）・"
     "請求先住所を返信ください。"),
    ("de", "shipping", "Sendungsstatus",
     "Danke für Ihre Nachricht. Ihre Sendung ist unterwegs. "
     "Den Live-Status finden Sie auf der Bestellseite."),
    ("de", "invoice", "Rechnung / USt",
     "Wir können eine Handelsrechnung ausstellen. Bitte senden Sie Firmenname, "
     "USt-IdNr. (falls vorhanden) und Rechnungsadresse."),
    ("fr", "shipping", "Suivi livraison",
     "Merci pour votre message. Votre colis est en transit. "
     "Le suivi est disponible sur la page de commande."),
    ("fr", "invoice", "Facture / TVA",
     "Nous pouvons émettre une facture. Merci d'indiquer la raison sociale, "
     "le n° de TVA (le cas échéant) et l'adresse de facturation."),
    ("es", "shipping", "Seguimiento",
     "Gracias por contactarnos. Su envío está en tránsito. "
     "Puede ver el seguimiento en la página del pedido."),
    ("es", "invoice", "Factura / IVA",
     "Podemos emitir factura. Indique el nombre legal, NIF/IVA (si aplica) "
     "y dirección de facturación."),
]


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in inspect(bind).get_columns("support_tickets")} \
        if "support_tickets" in inspect(bind).get_table_names() else set()
    adds = [
        ("timezone", sa.Column("timezone", sa.String(64), nullable=False,
                               server_default="UTC")),
        ("sla_due_at", sa.Column("sla_due_at", sa.DateTime(), nullable=True)),
        ("first_reply_at", sa.Column("first_reply_at", sa.DateTime(),
                                     nullable=True)),
        # 布尔默认值必须用 sa.false()/sa.true()：字面量 0/1 在 SQLite 能跑，
        # Postgres 会 DatatypeMismatch（本地测试全走 SQLite，CI 才暴露）
        ("sla_breached", sa.Column("sla_breached", sa.Boolean(),
                                   nullable=False, server_default=sa.false())),
        ("assignee_id", sa.Column("assignee_id", sa.String(36), nullable=True)),
    ]
    for name, col in adds:
        if name not in cols:
            op.add_column("support_tickets", col)
    indexes = {ix["name"] for ix in inspect(bind).get_indexes("support_tickets")} \
        if "support_tickets" in inspect(bind).get_table_names() else set()
    if "ix_support_tickets_sla_due" not in indexes:
        op.create_index("ix_support_tickets_sla_due", "support_tickets",
                        ["sla_due_at"])
    if "ix_support_tickets_assignee" not in indexes:
        op.create_index("ix_support_tickets_assignee", "support_tickets",
                        ["assignee_id"])

    if "support_reply_templates" not in inspect(bind).get_table_names():
        op.create_table(
            "support_reply_templates",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("locale", sa.String(16), nullable=False,
                      server_default="en"),
            sa.Column("category", sa.String(32), nullable=False,
                      server_default="shipping"),
            sa.Column("title", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_support_reply_templates_locale_cat",
                        "support_reply_templates", ["locale", "category"])

    # 种子：仅当表为空时插入，避免重复跑迁移翻倍
    conn = op.get_bind()
    count = conn.execute(
        sa.text("SELECT COUNT(*) FROM support_reply_templates")).scalar()
    if not count:
        import uuid
        from datetime import datetime
        now = datetime.utcnow()
        # active 走绑定参数：字面量 1 对 Postgres 的 boolean 列是类型错误
        insert = sa.text(
            "INSERT INTO support_reply_templates "
            "(id, locale, category, title, body, active, created_at) "
            "VALUES (:id, :locale, :category, :title, :body, :active, "
            ":created_at)"
        ).bindparams(sa.bindparam("active", type_=sa.Boolean()))
        for locale, category, title, body in _SEED:
            conn.execute(insert, {
                "id": str(uuid.uuid4()), "locale": locale,
                "category": category, "title": title, "body": body,
                "active": True, "created_at": now})


def downgrade() -> None:
    bind = op.get_bind()
    if "support_reply_templates" in inspect(bind).get_table_names():
        op.drop_table("support_reply_templates")
    cols = {c["name"] for c in inspect(bind).get_columns("support_tickets")} \
        if "support_tickets" in inspect(bind).get_table_names() else set()
    indexes = {ix["name"] for ix in inspect(bind).get_indexes("support_tickets")} \
        if "support_tickets" in inspect(bind).get_table_names() else set()
    for name in ("ix_support_tickets_assignee", "ix_support_tickets_sla_due"):
        if name in indexes:
            op.drop_index(name, table_name="support_tickets")
    for name in ("assignee_id", "sla_breached", "first_reply_at",
                 "sla_due_at", "timezone"):
        if name in cols:
            op.drop_column("support_tickets", name)
