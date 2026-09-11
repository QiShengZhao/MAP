"""二期批次 C · C4/C5/C6 收口：商品模型扩展、店铺装修 A/B、评价 UGC。

只建表和补列，不写业务数据。新表跟 catalog 走；PG 迁移后统一补 RLS 策略。
0001 按当时 ORM 元数据 create_all，新库跑到这里时表/列可能已经存在，
因此逐表逐列 has_table / has_column 守卫。

Revision ID: 0097
Revises: 0096
Create Date: 2026-08-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0097"
down_revision: Union[str, None] = "0096"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    if not inspect(bind).has_table(table):
        return False
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def _create_attribute_defs() -> None:
    if _has_table("shop_attribute_defs"):
        return
    op.create_table(
        "shop_attribute_defs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("category_id", sa.String(36), nullable=False, index=True),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("label", sa.String(128), nullable=False, server_default=""),
        sa.Column("kind", sa.String(16), nullable=False, server_default="text"),
        sa.Column("required", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False,
                  server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "category_id", "key",
                            name="uq_shop_attribute_defs_tenant_cat_key"),
    )


def _create_product_attributes() -> None:
    if _has_table("product_attributes"):
        return
    op.create_table(
        "product_attributes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("attribute_def_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "product_id", "attribute_def_id",
                            name="uq_product_attributes_tenant_product_def"),
    )


def _create_product_bundle_items() -> None:
    if _has_table("product_bundle_items"):
        return
    op.create_table(
        "product_bundle_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("parent_id", sa.String(36), nullable=False, index=True),
        sa.Column("child_id", sa.String(36), nullable=False, index=True),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "parent_id", "child_id",
                            name="uq_product_bundle_items_tenant_parent_child"),
    )


def _create_product_relations() -> None:
    if _has_table("product_relations"):
        return
    op.create_table(
        "product_relations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("from_id", sa.String(36), nullable=False, index=True),
        sa.Column("to_id", sa.String(36), nullable=False, index=True),
        sa.Column("kind", sa.String(16), nullable=False,
                  server_default="related"),
        sa.Column("sort_order", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "from_id", "to_id", "kind",
                            name="uq_product_relations_tenant_from_to_kind"),
    )


def _create_page_variants() -> None:
    if _has_table("erp_website_page_variants"):
        return
    op.create_table(
        "erp_website_page_variants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("page_id", sa.String(36), nullable=False, index=True),
        sa.Column("variant_id", sa.String(64), nullable=False),
        sa.Column("label", sa.String(128), nullable=False, server_default=""),
        sa.Column("modules", sa.JSON(), nullable=False),
        sa.Column("traffic_pct", sa.Integer(), nullable=False,
                  server_default="100"),
        sa.Column("published", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("starts_at", sa.DateTime(), nullable=True),
        sa.Column("ends_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "page_id", "variant_id",
                            name="uq_erp_website_page_variants_page_variant"),
    )


def _create_questions() -> None:
    if _has_table("product_questions"):
        return
    op.create_table(
        "product_questions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("user_id", sa.String(36), nullable=False, index=True),
        sa.Column("question", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending", index=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def _create_answers() -> None:
    if _has_table("product_answers"):
        return
    op.create_table(
        "product_answers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("question_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("user_id", sa.String(36), nullable=False, index=True),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("role", sa.String(16), nullable=False,
                  server_default="merchant"),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending", index=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "question_id", "user_id",
                            name="uq_product_answers_question_user"),
    )


def _create_review_invite_outbox() -> None:
    if _has_table("review_invite_outbox"):
        return
    op.create_table(
        "review_invite_outbox",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("order_id", sa.String(36), nullable=False, index=True),
        sa.Column("order_item_id", sa.String(36), nullable=False, index=True),
        sa.Column("user_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="pending"),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "order_item_id",
                            name="uq_review_invite_outbox_tenant_item"),
    )


def _add_model_columns() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("products") and not _has_column(
            "products", "product_kind"):
        op.add_column("products", sa.Column("product_kind", sa.String(16),
                                            nullable=False,
                                            server_default="simple"))
    if inspect(bind).has_table("product_reviews") and not _has_column(
            "product_reviews", "photos"):
        op.add_column("product_reviews", sa.Column("photos", sa.JSON(),
                                                   nullable=True))
    if inspect(bind).has_table("erp_website_sites") and not _has_column(
            "erp_website_sites", "theme"):
        op.add_column("erp_website_sites", sa.Column("theme", sa.JSON(),
                                                     nullable=True))


def upgrade() -> None:
    _create_attribute_defs()
    _create_product_attributes()
    _create_product_bundle_items()
    _create_product_relations()
    _create_page_variants()
    _create_questions()
    _create_answers()
    _create_review_invite_outbox()
    _add_model_columns()
    if op.get_bind().dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("review_invite_outbox", "product_answers", "product_questions",
                 "erp_website_page_variants", "product_relations",
                 "product_bundle_items", "product_attributes",
                 "shop_attribute_defs"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
    with op.batch_alter_table("products") as batch:
        if _has_column("products", "product_kind"):
            batch.drop_column("product_kind")
    with op.batch_alter_table("product_reviews") as batch:
        if _has_column("product_reviews", "photos"):
            batch.drop_column("photos")
    with op.batch_alter_table("erp_website_sites") as batch:
        if _has_column("erp_website_sites", "theme"):
            batch.drop_column("theme")
