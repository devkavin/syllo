"""The one rule that turns verified Paddle data into a Syllo plan.

Only completed Paddle payments open paid access. Nothing the browser sends, no
checkout page and no subscription status on its own can do it. The one exception is
a plan someone already had before Paddle billing (User.kept_plan_id): see load_access.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import Settings
from backend.app.models import PaddlePayment, PaddleSubscription, User

FREE_PLAN = "freshman"
# Fixed here, not read from editable plan rows, so an admin edit can't reorder access.
PLAN_RANK = {FREE_PLAN: 0, "scholar": 1, "deans_list": 2}
# Time to fix a failed card, or for a late renewal message to arrive.
GRACE = timedelta(days=3)
CARD_UPDATE = "subscription_payment_method_change"
UPGRADE = "subscription_update"
LIVE_STATUSES = frozenset({"active", "trialing", "past_due", "paused"})


@dataclass(frozen=True)
class Entitlement:
    plan_id: str = FREE_PLAN
    until: datetime | None = None
    in_grace: bool = False
    # After an upgrade: the plan paid for before it, and how much of the billing
    # period the upgrade paid for. Only that share of the extra helps is given.
    upgraded_from: str | None = None
    share: float = 1.0


def aware(value: datetime | None) -> datetime | None:
    """SQLite and MySQL return naive datetimes; everything stored is UTC."""
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def counts_as_payment(payment: PaddlePayment) -> bool:
    return bool(payment.status == "paid" and (payment.total or 0) > 0 and payment.period_end
                and payment.subscription_id and payment.origin != CARD_UPDATE)


def paid_period(upgrade: PaddlePayment, paid) -> PaddlePayment | None:
    """The full payment that an upgrade's part payment tops up. Without one that
    still stands (it was refunded or disputed), the upgrade buys nothing alone."""
    end = aware(upgrade.period_end) - timedelta(days=1)
    return next((other for other in paid if other.subscription_id == upgrade.subscription_id and other.origin != UPGRADE
                 and not other.access_revoked and aware(other.period_end) >= end), None)


def share_paid(upgrade: PaddlePayment, base: PaddlePayment) -> float:
    end, start = aware(base.period_end), aware(base.period_start)
    start = start or end - timedelta(days=30)
    paid_at = aware(upgrade.paid_at)
    if not paid_at or end <= start:
        return 1.0
    return min(1.0, max(0.0, (end - paid_at) / (end - start)))


def resolve(subscriptions, payments, now: datetime) -> Entitlement:
    by_id = {item.subscription_id: item for item in subscriptions}
    paid = [item for item in payments if counts_as_payment(item)]
    best = Entitlement()
    for payment in paid:
        subscription = by_id.get(payment.subscription_id)
        if payment.access_revoked or subscription is None or subscription.status == "paused":
            continue
        end, plan_id, in_grace = aware(payment.period_end), payment.plan_id, False
        upgraded_from, share = None, 1.0
        if payment.origin == UPGRADE:
            base = paid_period(payment, paid)
            if base is None:
                continue
            upgraded_from, share = base.plan_id, share_paid(payment, base)
        if subscription.status == "canceled":
            end = min(end, aware(subscription.canceled_at) or end)
        elif now >= end and subscription.scheduled_action not in {"cancel", "pause"}:
            # Grace bridges the gap after the last payment only: never after a later
            # one was made (or refunded), and never above the plan being renewed.
            newer = any(other.subscription_id == payment.subscription_id and aware(other.period_end) > end for other in paid)
            if not newer:
                end, in_grace = end + GRACE, True
                plan_id = min(plan_id, subscription.plan_id or plan_id, key=lambda value: PLAN_RANK.get(value, 0))
        rank = PLAN_RANK.get(plan_id, 0)
        best_rank = PLAN_RANK[best.plan_id]
        if now < end and rank and (rank > best_rank or (rank == best_rank and (end, share) > (best.until, best.share))):
            best = Entitlement(plan_id, end, in_grace, upgraded_from, share)
    return best


def kept_plan(user: User) -> str | None:
    return user.kept_plan_id if PLAN_RANK.get(user.kept_plan_id, 0) else None


async def load_access(session: AsyncSession, user: User, settings: Settings) -> Entitlement:
    """The plan someone can use: what they paid for or the plan they keep, whichever is higher."""
    paid = await load_entitlement(session, user.user_id, settings)
    kept = kept_plan(user)
    return Entitlement(kept) if kept and PLAN_RANK[kept] >= PLAN_RANK[paid.plan_id] else paid


async def load_entitlement(session: AsyncSession, user_id: str, settings: Settings, now: datetime | None = None) -> Entitlement:
    """Only what Paddle payments cover. Use load_access for what someone can use."""
    # Test-mode payments must never count anywhere that test mode is switched off.
    if not settings.paddle_sandbox_enabled:
        return Entitlement()
    subscriptions = (await session.scalars(select(PaddleSubscription).where(PaddleSubscription.user_id == user_id))).all()
    if not subscriptions:
        return Entitlement()
    payments = (await session.scalars(select(PaddlePayment).where(
        PaddlePayment.user_id == user_id, PaddlePayment.status == "paid"))).all()
    return resolve(subscriptions, payments, now or datetime.now(timezone.utc))
