"""new-api 模型网关：billing_accounts 增加租户令牌与月度 token 配额字段

Revision ID: 0009
Revises: 0008
Create Date: 2026-08-04
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("billing_accounts", sa.Column("newapi_token_id", sa.String(64),
                                                nullable=False, server_default=""))
    op.add_column("billing_accounts", sa.Column("newapi_token_key", sa.String(128),
                                                nullable=False, server_default=""))
    op.add_column("billing_accounts", sa.Column("monthly_token_quota", sa.Integer(),
                                                nullable=False, server_default="0"))
    op.add_column("billing_accounts", sa.Column("tokens_used", sa.Integer(),
                                                nullable=False, server_default="0"))
    op.add_column("billing_accounts", sa.Column("quota_period_end", sa.DateTime(),
                                                nullable=True))


def downgrade() -> None:
    op.drop_column("billing_accounts", "quota_period_end")
    op.drop_column("billing_accounts", "tokens_used")
    op.drop_column("billing_accounts", "monthly_token_quota")
    op.drop_column("billing_accounts", "newapi_token_key")
    op.drop_column("billing_accounts", "newapi_token_id")
