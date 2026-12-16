"""Keep personal favorites when importing updated position data."""

from alembic import op
import sqlalchemy as sa


revision = "f82db45ec7a1"
down_revision = "2c71858d116e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "position", sa.Column("is_favorite", sa.Boolean(), nullable=False, server_default="0")
    )


def downgrade() -> None:
    with op.batch_alter_table("position") as batch:
        batch.drop_column("is_favorite")
