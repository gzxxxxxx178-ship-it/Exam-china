"""Local candidate profile, subscriptions and alerts."""
from alembic import op
import sqlalchemy as sa

revision = "74c851e137ab"
down_revision = "3d24c402fabe"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("candidate_profile",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("data", sa.JSON(), nullable=False))
    op.create_table("subscription",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(50), nullable=False, unique=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("baseline", sa.Integer(), nullable=False))
    op.create_table("job_alert",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("subscription_id", sa.Integer(), sa.ForeignKey("subscription.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position_id", sa.Integer(), sa.ForeignKey("position.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("event_at", sa.DateTime(), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("subscription_id", "position_id", "kind", "event_at"),
        sqlite_autoincrement=True)


def downgrade():
    op.drop_table("job_alert")
    op.drop_table("subscription")
    op.drop_table("candidate_profile")
