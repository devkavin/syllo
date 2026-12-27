"""Stores verified Paddle data and refreshes the plan it pays for.

Webhooks and server-side lookups both end up here, so there is one set of rules.
Callers must hold the user's row lock. Each apply function returns
(outcome, detail) for the event log and never raises for odd but genuine data:
an error would only make Paddle resend something that can never succeed.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import PaddleAdjustment, PaddlePayment, PaddleSubscription, User
from backend.app.services.credits import CreditService
from backend.app.services.entitlements import CARD_UPDATE, PLAN_RANK, aware
from backend.app.services.paddle_billing import PaddleError

log = logging.getLogger(__name__)

SUBSCRIPTION_STATUSES = frozenset({"active", "trialing", "past_due", "paused", "canceled"})
PAYMENT_STATUS = {"draft": "pending", "ready": "pending", "billed": "processing", "paid": "processing",
                  "completed": "paid", "past_due": "past_due", "canceled": "canceled"}
CHECKOUT_ORIGINS = frozenset({"api", "web"})
PROCESSED = ("processed", None)


def instant(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def text(value, limit=64) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def units(value) -> int | None:
    """Paddle sends amounts as strings in the smallest currency unit."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def price_ids(data) -> list[str]:
    items = data.get("items")
    found = [text(mapping(mapping(item).get("price")).get("id")) for item in items] if isinstance(items, list) else []
    return [price for price in found if price]


def version(data, occurred: datetime) -> datetime:
    """When Paddle last changed the record. Comparable between webhooks and lookups."""
    return instant(data.get("updated_at")) or occurred


async def find_user_id(session: AsyncSession, kind: str, data: dict) -> str | None:
    """Whose data is this? Uses only IDs we stored, never a user ID in the message."""
    transaction_id = text(data.get("transaction_id")) if kind == "adjustment" else text(data.get("id")) if kind == "transaction" else None
    if transaction_id:
        owner = await session.scalar(select(PaddlePayment.user_id).where(PaddlePayment.transaction_id == transaction_id))
        if owner:
            return owner
    subscription_id = text(data.get("id") if kind == "subscription" else data.get("subscription_id"))
    if subscription_id:
        owner = await session.scalar(select(PaddleSubscription.user_id).where(PaddleSubscription.subscription_id == subscription_id))
        if owner:
            return owner
    reference = text(mapping(data.get("custom_data")).get("syllo_reference"), 36)
    if reference:
        return await session.scalar(select(PaddlePayment.user_id).where(PaddlePayment.reference == reference))
    return None


async def apply_subscription(session, adapter, user_id: str, data: dict, occurred: datetime):
    subscription_id, status = text(data.get("id")), text(data.get("status"))
    if not subscription_id or status not in SUBSCRIPTION_STATUSES:
        return "rejected", "Subscription ID or status is missing"
    row = await session.get(PaddleSubscription, subscription_id)
    if row and row.user_id != user_id:
        return "rejected", "Subscription belongs to another account"
    changed = version(data, occurred)
    if row and row.last_event_at and (changed < aware(row.last_event_at) or (row.status == "canceled" and status != "canceled")):
        return "stale", None
    if row is None:
        row = PaddleSubscription(subscription_id=subscription_id, user_id=user_id, status=status)
        session.add(row)
    row.status, row.last_event_at = status, changed
    row.customer_id = text(data.get("customer_id")) or row.customer_id
    known = next(((price, plan) for price in price_ids(data) if (plan := adapter.plan_for_price(price))), None)
    period = mapping(data.get("current_billing_period"))
    row.current_period_start = instant(period.get("starts_at")) or row.current_period_start
    row.current_period_end = instant(period.get("ends_at")) or row.current_period_end
    next_billed_at = instant(data.get("next_billed_at"))
    upcoming = units(mapping(mapping(mapping(data.get("next_transaction")).get("details")).get("totals")).get("grand_total"))
    if upcoming is not None:
        row.next_amount = upcoming
    elif next_billed_at != aware(row.next_billed_at) or (known and known[1] != row.plan_id):
        row.next_amount = None  # Out of date, and webhooks don't carry the new amount.
    row.currency = text(data.get("currency_code"), 3) or row.currency
    row.next_billed_at = next_billed_at
    if known:
        row.price_id, row.plan_id = known
    scheduled = mapping(data.get("scheduled_change"))
    row.scheduled_action, row.scheduled_at = text(scheduled.get("action"), 32), instant(scheduled.get("effective_at"))
    if status == "canceled":
        row.canceled_at = instant(data.get("canceled_at")) or row.canceled_at or occurred
    await session.flush()
    if price_ids(data) and not known and row.plan_id is None:
        return "rejected", "Subscription price is not one of our plans"
    return PROCESSED


async def apply_transaction(session, adapter, user_id: str, data: dict, occurred: datetime):
    transaction_id, status = text(data.get("id")), PAYMENT_STATUS.get(text(data.get("status")))
    if not transaction_id or not status:
        return "rejected", "Transaction ID or status is missing"
    origin, subscription_id = text(data.get("origin"), 48), text(data.get("subscription_id"))
    subscription = await session.get(PaddleSubscription, subscription_id) if subscription_id else None
    if subscription and subscription.user_id != user_id:
        return "rejected", "Subscription belongs to another account"

    row = await session.scalar(select(PaddlePayment).where(PaddlePayment.transaction_id == transaction_id))
    if row is None and (origin is None or origin in CHECKOUT_ORIGINS):
        # Our reference finds a checkout whose ID was lost to a timeout. Paddle also
        # copies it onto every later renewal, so it must not match a used payment.
        reference = text(mapping(data.get("custom_data")).get("syllo_reference"), 36)
        candidate = await session.get(PaddlePayment, reference) if reference else None
        row = candidate if candidate and candidate.transaction_id is None else None
    if row and row.user_id != user_id:
        return "rejected", "Payment belongs to another account"

    prices = price_ids(data)
    plans = {plan for price in prices if (plan := adapter.plan_for_price(price))}
    if not plans and subscription and subscription.plan_id and subscription.price_id in prices:
        plans = {subscription.plan_id}  # An older price this student still renews on.
    # An upgrade lists the old plan's credit beside the new plan's charge.
    plan_id = max(plans, key=lambda plan: PLAN_RANK.get(plan, 0)) if plans else None
    if plan_id is None and origin != CARD_UPDATE:
        return "rejected", "Transaction price is not one of our plans"
    if row is None:
        if plan_id is None:
            return "ignored", "Card update without a payment"
        if status == "pending" and origin in CHECKOUT_ORIGINS:
            return "ignored", "Checkout was not started by Syllo"
        row = PaddlePayment(user_id=user_id, plan_id=plan_id)
        session.add(row)

    changed = version(data, occurred)
    completed = status == "paid"
    # Completed is final, so it counts even if it arrives after a newer message.
    if row.last_event_at and changed < aware(row.last_event_at) and not (completed and row.status != "paid"):
        return "stale", None
    if row.status == "paid" and not completed:  # Never undo a finished payment.
        return "stale", None

    row.transaction_id, row.status = transaction_id, status
    row.last_event_at = max(changed, aware(row.last_event_at) or changed)
    row.plan_id = plan_id or row.plan_id
    row.origin, row.subscription_id = origin or row.origin, subscription_id or row.subscription_id
    row.invoice_number = text(data.get("invoice_number")) or row.invoice_number
    totals = mapping(mapping(data.get("details")).get("totals"))
    row.currency = text(data.get("currency_code"), 3) or row.currency
    for field, name in (("tax", "tax"), ("total", "total"), ("charged", "grand_total")):
        amount = units(totals.get(name))
        if amount is not None:
            setattr(row, field, amount)
    period = mapping(data.get("billing_period"))
    row.period_start = instant(period.get("starts_at")) or row.period_start
    row.period_end = instant(period.get("ends_at")) or row.period_end
    attempts = data.get("payments") if isinstance(data.get("payments"), list) else []
    failure = next((mapping(item) for item in attempts if mapping(item).get("status") == "error"), None)
    if completed:
        row.failure_code = row.failed_at = None
        row.paid_at = row.paid_at or instant(data.get("billed_at")) or occurred
    elif failure or status == "past_due":
        row.failure_code = text((failure or {}).get("error_code")) or row.failure_code
        row.failed_at = instant((failure or {}).get("created_at")) or row.failed_at or occurred

    if completed and subscription_id and subscription is None:
        # The payment can arrive before the subscription. Its own event fills in the rest.
        session.add(PaddleSubscription(subscription_id=subscription_id, user_id=user_id, customer_id=text(data.get("customer_id")),
            plan_id=plan_id, price_id=next((price for price in prices if adapter.plan_for_price(price) == plan_id), None),
            status="active", current_period_start=row.period_start, current_period_end=row.period_end, next_billed_at=row.period_end))
    await session.flush()
    await apply_refunds(session, row)
    if completed and not (subscription_id and row.period_end):
        return "rejected", "Payment has no subscription or paid period"
    return PROCESSED


async def apply_adjustment(session, adapter, user_id: str | None, data: dict, occurred: datetime):
    adjustment_id, transaction_id = text(data.get("id")), text(data.get("transaction_id"))
    action, status = text(data.get("action"), 32), text(data.get("status"), 32)
    if not adjustment_id or not transaction_id or not action or not status:
        return "rejected", "Refund details are incomplete"
    row = await session.get(PaddleAdjustment, adjustment_id)
    changed = version(data, occurred)
    if row and row.last_event_at and changed < aware(row.last_event_at):
        return "stale", None
    if row is None:
        row = PaddleAdjustment(adjustment_id=adjustment_id, transaction_id=transaction_id)
        session.add(row)
    row.action, row.status, row.last_event_at = action, status, changed
    row.type = text(data.get("type"), 16) or row.type
    row.total = units(mapping(data.get("totals")).get("total")) or row.total or 0
    row.currency = text(data.get("currency_code"), 3) or row.currency
    await session.flush()
    payment = await session.scalar(select(PaddlePayment).where(PaddlePayment.transaction_id == transaction_id))
    if payment is None:
        return "processed", "Waiting for the payment it belongs to"
    await apply_refunds(session, payment)
    return PROCESSED


async def apply_refunds(session, payment: PaddlePayment) -> None:
    """Worked out from every stored refund each time, so repeats can't add up twice."""
    rows = (await session.scalars(select(PaddleAdjustment).where(
        PaddleAdjustment.transaction_id == payment.transaction_id, PaddleAdjustment.status == "approved"))).all()
    refunds, disputes, returned = ([row for row in rows if row.action == action] for action in ("refund", "chargeback", "chargeback_reverse"))
    paid = payment.charged if payment.charged is not None else payment.total or 0
    # A won dispute gives back only what that dispute took, never a separate refund.
    amount = sum(row.total for row in refunds) + max(0, sum(row.total for row in disputes) - sum(row.total for row in returned))
    payment.refunded = min(amount, paid) if paid else amount
    full = any(row.type == "full" for row in refunds) or sum(row.type == "full" for row in disputes) > sum(row.type == "full" for row in returned)
    payment.access_revoked = full or bool(paid and amount >= paid)
    await session.flush()


APPLY = {"transaction": apply_transaction, "subscription": apply_subscription, "adjustment": apply_adjustment}


async def lock_user(session: AsyncSession, user_id: str) -> User | None:
    """Always the first lock taken, so billing actions can't deadlock each other.

    Ends the current snapshot first: MySQL would otherwise keep showing rows as
    they were before we waited for the lock.
    """
    await session.commit()
    session.expire_all()
    return await session.scalar(select(User).where(User.user_id == user_id).with_for_update().execution_options(populate_existing=True))


async def refresh_plan(session: AsyncSession, settings, user_id: str) -> None:
    await CreditService(session, settings).refill_if_needed(user_id, commit=False)


async def store(session, settings, adapter, user_id: str, records) -> None:
    """Apply records fetched from Paddle's API, as [(kind, data)]."""
    if not records or await lock_user(session, user_id) is None:
        return
    now = datetime.now(timezone.utc)
    for kind, data in records:
        if isinstance(data, dict):
            outcome, detail = await APPLY[kind](session, adapter, user_id, data, now)
            if outcome == "rejected":
                log.warning("Paddle %s %s not applied: %s", kind, data.get("id"), detail)
    await refresh_plan(session, settings, user_id)
    await session.commit()


async def fetch_all(adapter, subscription_ids, transaction_ids, strict: bool = False) -> list:
    """Ask Paddle directly, for when a webhook is late or lost. Strict: fail rather
    than carry on without a subscription's payments."""
    records = []
    for transaction_id in transaction_ids:
        try:
            data = await adapter.call("GET", f"/transactions/{transaction_id}")
        except PaddleError as exc:
            if not exc.refused:
                raise
            continue
        records.append(("transaction", data))
        if data.get("subscription_id") and data["subscription_id"] not in subscription_ids:
            subscription_ids = [*subscription_ids, data["subscription_id"]]
    for subscription_id in subscription_ids:
        for kind, path in (("subscription", f"/subscriptions/{subscription_id}?include=next_transaction"),
                           ("transaction", f"/transactions?subscription_id={subscription_id}&per_page=10"),
                           ("adjustment", f"/adjustments?subscription_id={subscription_id}&per_page=10")):
            try:
                data = await adapter.call("GET", path)
            except PaddleError as exc:
                if not exc.refused or (strict and kind == "transaction"):
                    raise
                continue
            records.extend((kind, item) for item in (data if isinstance(data, list) else [data]))
    return records
