"""Versioned ERP foreign-trade document snapshots."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0182"
down_revision: Union[str, None] = "0181"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Revision 0001 creates current Base.metadata on fresh databases.  Existing
    # production databases need this revision; fresh test/install databases
    # already contain the table and must not create it twice.
    if inspect(op.get_bind()).has_table("erp_trade_documents"):
        return
    op.create_table(
        "erp_trade_documents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("document_type", sa.String(40), nullable=False),
        sa.Column("source_type", sa.String(24), nullable=False),
        sa.Column("source_id", sa.String(128), nullable=False),
        sa.Column("document_no", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("source_updated_at", sa.String(64), nullable=False, server_default=""),
        sa.Column("snapshot_digest", sa.String(64), nullable=False),
        sa.Column("snapshot_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("rendered_html", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "idempotency_key",
                            name="uq_erp_trade_documents_tenant_idempotency"),
        sa.UniqueConstraint("tenant_id", "document_type", "source_type",
                            "source_id", "version",
                            name="uq_erp_trade_documents_source_version"),
    )
    op.create_index("ix_erp_trade_documents_tenant_created",
                    "erp_trade_documents", ["tenant_id", "created_at"])
    op.create_index("ix_erp_trade_documents_tenant_source",
                    "erp_trade_documents", ["tenant_id", "source_type", "source_id"])
    op.create_index("ix_erp_trade_documents_document_type",
                    "erp_trade_documents", ["document_type"])
    op.create_index("ix_erp_trade_documents_source_type",
                    "erp_trade_documents", ["source_type"])
    op.create_index("ix_erp_trade_documents_source_id",
                    "erp_trade_documents", ["source_id"])
    op.create_index("ix_erp_trade_documents_document_no",
                    "erp_trade_documents", ["document_no"])
    op.create_index("ix_erp_trade_documents_status",
                    "erp_trade_documents", ["status"])
    op.create_index("ix_erp_trade_documents_tenant_id",
                    "erp_trade_documents", ["tenant_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
      ALTER TABLE erp_trade_documents ENABLE ROW LEVEL SECURITY;
      ALTER TABLE erp_trade_documents FORCE ROW LEVEL SECURITY;
      CREATE POLICY tenant_isolation ON erp_trade_documents
      USING (tenant_id = current_setting('app.current_tenant', true))
      WITH CHECK (tenant_id = current_setting('app.current_tenant', true));
        """)


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("erp_trade_documents"):
        op.drop_table("erp_trade_documents")
