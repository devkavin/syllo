"""Let people who were given a paid plan before Paddle billing keep it for free."""
from alembic import op
import sqlalchemy as sa

revision = "20261227_0016"
down_revision = "20261225_0015"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("kept_plan_id", sa.String(64)))
    # Plans that came from a Paddle subscription follow that subscription instead.
    op.execute("""
        UPDATE users SET kept_plan_id = plan_id
        WHERE plan_id IN ('scholar', 'deans_list')
          AND user_id NOT IN (SELECT user_id FROM paddle_subscriptions)""")


def downgrade():
    op.drop_column("users", "kept_plan_id")
