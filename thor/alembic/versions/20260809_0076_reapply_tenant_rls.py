"""reapply tenant RLS to tables created after 0027

0063-0075 期间新增的租户表（crm_* / erp_website_* / erp_channel_stores /
erp_purchase_* / erp_supplier_* 等）在创建时未补 RLS 策略，CI 的
check_rls.py 会因 relforcerowsecurity=false、策略数为 0 而拦截部署。
RLS_SQL 幂等（DROP POLICY IF EXISTS + CREATE），重跑即可补齐全部
带 tenant_id 的基表，与 migration 0027 同一套路。

Revision ID: 0076
Revises: 0075
Create Date: 2026-08-09
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

from thor_platform.db import RLS_SQL

revision: str = "0076"
down_revision: Union[str, None] = "0075"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    """不回滚。

    降级会把刚补上的隔离策略再撤掉，等于主动制造租户越权，
    比保留策略的风险大得多。
    """
