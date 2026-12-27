"""Paddle subscriptions, payment history, refunds and event outcomes. Additive."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = "20261225_0015"
down_revision = "20261027_0014"
branch_labels = None
depends_on = None

UTC6 = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql", "mariadb")

PAYMENT_COLUMNS = ("period_end", "period_start", "paid_at", "failed_at", "failure_code", "access_revoked", "refunded",
                   "charged", "total", "tax", "currency", "invoice_number", "origin", "subscription_id")


def timestamps():
    return [sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)]


def upgrade():
    op.add_column("paddle_accounts", sa.Column("busy_until", UTC6))
    op.add_column("paddle_accounts", sa.Column("synced_at", UTC6))
    op.add_column("paddle_accounts", sa.Column("helps_granted", sa.Integer()))
    op.add_column("users", sa.Column("token_version", sa.Integer()))
    op.create_table("paddle_subscriptions",
        sa.Column("subscription_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", sa.String(64)), sa.Column("plan_id", sa.String(64)), sa.Column("price_id", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("current_period_start", UTC6), sa.Column("current_period_end", UTC6), sa.Column("next_billed_at", UTC6),
        sa.Column("next_amount", sa.BigInteger()), sa.Column("currency", sa.String(3)),
        sa.Column("scheduled_action", sa.String(32)), sa.Column("scheduled_at", UTC6),
        sa.Column("canceled_at", UTC6), sa.Column("last_event_at", UTC6), *timestamps())
    op.create_index("ix_paddle_subscriptions_user_status", "paddle_subscriptions", ["user_id", "status"])
    op.create_index("ix_paddle_subscriptions_status", "paddle_subscriptions", ["status"])
    op.create_index("ix_paddle_subscriptions_customer_id", "paddle_subscriptions", ["customer_id"])

    for column in (sa.Column("subscription_id", sa.String(64)), sa.Column("origin", sa.String(48)),
                   sa.Column("invoice_number", sa.String(64)), sa.Column("currency", sa.String(3)),
                   sa.Column("tax", sa.BigInteger()), sa.Column("total", sa.BigInteger()), sa.Column("charged", sa.BigInteger()),
                   sa.Column("refunded", sa.BigInteger(), nullable=False, server_default="0"),
                   sa.Column("access_revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
                   sa.Column("failure_code", sa.String(64)), sa.Column("failed_at", UTC6), sa.Column("paid_at", UTC6),
                   sa.Column("period_start", UTC6), sa.Column("period_end", UTC6)):
        op.add_column("paddle_payments", column)
    op.create_index("ix_paddle_payments_subscription_id", "paddle_payments", ["subscription_id"])
    op.create_index("ix_paddle_payments_user_created", "paddle_payments", ["user_id", "created_at"])
    if op.get_bind().dialect.name in ("mysql", "mariadb"):
        op.alter_column("paddle_payments", "last_event_at", existing_type=sa.DateTime(), type_=DATETIME(fsp=6), existing_nullable=True)

    op.create_table("paddle_adjustments",
        sa.Column("adjustment_id", sa.String(64), primary_key=True), sa.Column("transaction_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False), sa.Column("status", sa.String(32), nullable=False),
        sa.Column("type", sa.String(16)), sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3)), sa.Column("last_event_at", UTC6), *timestamps())
    op.create_index("ix_paddle_adjustments_transaction_id", "paddle_adjustments", ["transaction_id"])

    op.add_column("paddle_events", sa.Column("entity_id", sa.String(64)))
    op.add_column("paddle_events", sa.Column("user_id", sa.String(36)))
    op.add_column("paddle_events", sa.Column("occurred_at", UTC6))
    op.add_column("paddle_events", sa.Column("outcome", sa.String(24), nullable=False, server_default="processed"))
    op.add_column("paddle_events", sa.Column("detail", sa.String(255)))
    op.create_index("ix_paddle_events_entity_id", "paddle_events", ["entity_id"])

    # Carry earlier sandbox subscriptions over, so verified payments keep counting.
    # The old rows never stored an amount: use the plan's price for the latest one.
    op.execute("""
        INSERT INTO paddle_subscriptions (subscription_id, user_id, customer_id, plan_id, status, current_period_end,
            scheduled_action, scheduled_at, canceled_at, last_event_at, created_at, updated_at)
        SELECT subscription_id, user_id, customer_id, plan_id, status, paid_through, scheduled_change,
            CASE WHEN scheduled_change IS NULL THEN NULL ELSE paid_through END,
            CASE WHEN status = 'canceled' THEN COALESCE(last_event_at, updated_at) ELSE NULL END,
            last_event_at, created_at, updated_at
        FROM paddle_accounts WHERE subscription_id IS NOT NULL""")
    bind = op.get_bind()
    accounts = bind.execute(sa.text(
        "SELECT user_id, subscription_id, paid_through FROM paddle_accounts WHERE subscription_id IS NOT NULL AND paid_through IS NOT NULL")).all()
    for user_id, subscription_id, paid_through in accounts:
        row = bind.execute(sa.text(
            "SELECT p.reference, plans.price_cents FROM paddle_payments p JOIN plans ON plans.plan_id = p.plan_id "
            "WHERE p.user_id = :user AND p.status = 'paid' ORDER BY p.created_at DESC, p.reference LIMIT 1"), {"user": user_id}).first()
        if row:
            bind.execute(sa.text(
                "UPDATE paddle_payments SET subscription_id = :sub, period_end = :until, paid_at = COALESCE(last_event_at, updated_at), "
                "total = :price, currency = 'USD' WHERE reference = :ref"),
                {"sub": subscription_id, "until": paid_through, "price": row[1], "ref": row[0]})


def downgrade():
    op.drop_index("ix_paddle_events_entity_id", "paddle_events")
    for name in ("detail", "outcome", "occurred_at", "user_id", "entity_id"):
        op.drop_column("paddle_events", name)
    op.drop_table("paddle_adjustments")
    op.drop_index("ix_paddle_payments_user_created", "paddle_payments")
    op.drop_index("ix_paddle_payments_subscription_id", "paddle_payments")
    if op.get_bind().dialect.name in ("mysql", "mariadb"):
        op.alter_column("paddle_payments", "last_event_at", existing_type=DATETIME(fsp=6), type_=sa.DateTime(), existing_nullable=True)
    for name in PAYMENT_COLUMNS:
        op.drop_column("paddle_payments", name)
    op.drop_table("paddle_subscriptions")
    op.drop_column("users", "token_version")
    op.drop_column("paddle_accounts", "helps_granted")
    op.drop_column("paddle_accounts", "synced_at")
    op.drop_column("paddle_accounts", "busy_until")
