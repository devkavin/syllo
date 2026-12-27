from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, false
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models.base import Base, TimestampMixin, new_id

# Paddle can send several events within one second. Plain MySQL DATETIME drops
# fractions, which would make their order impossible to tell apart.
UTC6 = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql", "mariadb")


class PaddleAccount(TimestampMixin, Base):
    """Links a user to the Paddle customer that Syllo created for them.

    subscription_id to scheduled_change are superseded by PaddleSubscription.
    They are kept so that existing data is never dropped.
    """

    __tablename__ = "paddle_accounts"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id", ondelete="CASCADE"), primary_key=True)
    customer_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    subscription_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    plan_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    paid_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_change: Mapped[str | None] = mapped_column(String(32))
    # Holds back a second billing action (double click, second tab) while one runs.
    busy_until: Mapped[datetime | None] = mapped_column(UTC6)
    synced_at: Mapped[datetime | None] = mapped_column(UTC6)
    helps_granted: Mapped[int | None] = mapped_column(Integer)  # This month, on a paid plan.


class PaddleSubscription(TimestampMixin, Base):
    """One row per Paddle subscription. Canceled is final; resubscribing adds a row."""

    __tablename__ = "paddle_subscriptions"
    __table_args__ = (
        Index("ix_paddle_subscriptions_user_status", "user_id", "status"),
        Index("ix_paddle_subscriptions_status", "status"),
    )
    subscription_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id", ondelete="CASCADE"))
    customer_id: Mapped[str | None] = mapped_column(String(64), index=True)
    plan_id: Mapped[str | None] = mapped_column(String(64))
    price_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    current_period_start: Mapped[datetime | None] = mapped_column(UTC6)
    current_period_end: Mapped[datetime | None] = mapped_column(UTC6)
    next_billed_at: Mapped[datetime | None] = mapped_column(UTC6)
    next_amount: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str | None] = mapped_column(String(3))
    scheduled_action: Mapped[str | None] = mapped_column(String(32))
    scheduled_at: Mapped[datetime | None] = mapped_column(UTC6)
    canceled_at: Mapped[datetime | None] = mapped_column(UTC6)
    last_event_at: Mapped[datetime | None] = mapped_column(UTC6)


class PaddlePayment(TimestampMixin, Base):
    """One row per Paddle transaction. Amounts are in the currency's smallest unit."""

    __tablename__ = "paddle_payments"
    __table_args__ = (Index("ix_paddle_payments_user_created", "user_id", "created_at"),)
    reference: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.user_id", ondelete="CASCADE"), index=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("plans.plan_id"))
    transaction_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    last_event_at: Mapped[datetime | None] = mapped_column(UTC6)
    subscription_id: Mapped[str | None] = mapped_column(String(64), index=True)
    origin: Mapped[str | None] = mapped_column(String(48))
    invoice_number: Mapped[str | None] = mapped_column(String(64))
    currency: Mapped[str | None] = mapped_column(String(3))
    tax: Mapped[int | None] = mapped_column(BigInteger)
    # total is the value of the invoice; charged is what was taken after any credit.
    total: Mapped[int | None] = mapped_column(BigInteger)
    charged: Mapped[int | None] = mapped_column(BigInteger)
    refunded: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    access_revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    failure_code: Mapped[str | None] = mapped_column(String(64))
    failed_at: Mapped[datetime | None] = mapped_column(UTC6)
    paid_at: Mapped[datetime | None] = mapped_column(UTC6)
    period_start: Mapped[datetime | None] = mapped_column(UTC6)
    period_end: Mapped[datetime | None] = mapped_column(UTC6)


class PaddleAdjustment(TimestampMixin, Base):
    """Refunds, credits and chargebacks. May arrive before the payment it concerns."""

    __tablename__ = "paddle_adjustments"
    adjustment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    transaction_id: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    type: Mapped[str | None] = mapped_column(String(16))
    total: Mapped[int] = mapped_column(BigInteger, default=0)
    currency: Mapped[str | None] = mapped_column(String(3))
    last_event_at: Mapped[datetime | None] = mapped_column(UTC6)


class PaddleEvent(TimestampMixin, Base):
    __tablename__ = "paddle_events"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[str | None] = mapped_column(String(64), index=True)
    user_id: Mapped[str | None] = mapped_column(String(36))
    occurred_at: Mapped[datetime | None] = mapped_column(UTC6)
    # processed, stale (older than what we hold), ignored (not ours) or rejected.
    outcome: Mapped[str] = mapped_column(String(24), default="processed", server_default="processed")
    detail: Mapped[str | None] = mapped_column(String(255))
