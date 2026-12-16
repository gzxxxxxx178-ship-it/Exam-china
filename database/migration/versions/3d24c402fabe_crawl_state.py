"""Persist per-source pagination separately from seeded settings."""
from alembic import op
import sqlalchemy as sa


revision = "3d24c402fabe"
down_revision = "f82db45ec7a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("source_registry", sa.Column("crawl_state", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("source_registry") as batch:
        batch.drop_column("crawl_state")
