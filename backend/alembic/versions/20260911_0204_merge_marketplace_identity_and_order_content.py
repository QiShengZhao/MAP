"""Merge the two independent 0203 release branches without schema operations."""
from typing import Sequence, Union


revision: str = "0204"
down_revision: Union[tuple[str, str, str], None] = ("0203", "0203b", "0204s")
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
