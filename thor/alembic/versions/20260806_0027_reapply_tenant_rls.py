"""reapply tenant RLS to tables created after 0002

RLS 策略由 0002 一次性扫描当时存在的表建立，之后新增的租户表不会自动补上。
线上核查发现 tax_rules / product_variants / shop_categories / product_reviews /
return_requests 五张表 relrowsecurity=false、策略数为 0——租户隔离只剩应用层
的 where tenant_id=...，数据库这层是敞开的。support_tickets 落地后同样如此。

RLS_SQL 本身幂等（DROP POLICY IF EXISTS + CREATE），重跑即可把所有带
tenant_id 的表补齐。

Revision ID: 0027
Revises: 0026
Create Date: 2026-08-06
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

from thor_platform.db import RLS_SQL

revision: str = "0027"
down_revision: Union[str, None] = "0026"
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
