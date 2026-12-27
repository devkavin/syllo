"""Paddle Billing, test mode only: checkout, webhook and the student's billing page."""
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.dependencies import get_current_user
from backend.app.database import get_session
from backend.app.models import PaddleAccount, PaddleEvent, PaddlePayment, PaddleSubscription, Plan, User
from backend.app.services.credits import CreditService, helps_with_upgrade
from backend.app.services.entitlements import CARD_UPDATE, FREE_PLAN, LIVE_STATUSES, PLAN_RANK, aware, kept_plan, load_access, load_entitlement
from backend.app.services.paddle_billing import PaddleBillingService, PaddleError, verify_signature
from backend.app.services.paddle_sync import APPLY, CHECKOUT_ORIGINS, fetch_all, find_user_id, instant, lock_user, mapping, refresh_plan, store, text, units

router = APIRouter(tags=["Paddle sandbox"])
log = logging.getLogger(__name__)

TRANSACTION_ID = re.compile(r"^txn_[a-z0-9_]{1,60}$")
BUSY_FOR = timedelta(minutes=3)  # Longer than the slowest run of calls to Paddle.
SYNC_EVERY = timedelta(seconds=8)
RENEWAL_LOCK = timedelta(minutes=30)
RETRYABLE_MYSQL_ERRORS = frozenset({1205, 1213})  # Lock wait timeout, deadlock.


class PlanChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=1, max_length=64)


class EmptyRequest(BaseModel):
    """Requiring JSON stops a form on another site from acting for the student."""
    model_config = ConfigDict(extra="forbid")


class QuotedChange(PlanChoice):
    """What the student was shown, so nobody is charged on an out-of-date quote."""
    upgrade: bool | None = None
    next_payment_at: datetime | None = None


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def adapter(request):
    return getattr(request.app.state, "paddle_service", None) or PaddleBillingService(request.app.state.settings)


def permitted(settings, user) -> bool:
    """Test checkout is open to all in development. On the public site it is limited
    to admins and named testers, because anyone could use Paddle's test cards.
    Testers must have used Google sign-in, which proves the email is theirs."""
    if settings.billing_provider != "paddle" or not settings.paddle_sandbox_enabled:
        return False
    if settings.environment != "production":
        return True
    testers = {email.strip().lower() for email in settings.paddle_sandbox_testers.split(",") if email.strip()}
    return bool(user and (user.role == "admin" or (user.google_sub and user.normalized_email in testers)))


async def billing_user(request: Request, user: User = Depends(get_current_user)) -> User:
    if not permitted(request.app.state.settings, user):
        raise fail(503, "not_available", "Paid plans are coming soon")
    return user


def refuse_if_kept(user: User, plan: Plan) -> None:
    """Never charge for a plan someone already has for free, or for a lower one."""
    kept = kept_plan(user)
    if kept and PLAN_RANK.get(plan.plan_id, 0) <= PLAN_RANK[kept]:
        raise fail(409, "already_included", f"You already have {plan.name} at no cost, so there's nothing to pay.")


def iso(value):
    return aware(value).isoformat() if value else None


async def intro_available(session, user_id: str) -> bool:
    """The introductory price is for a student's first subscription only."""
    used = await session.scalar(select(PaddleSubscription.subscription_id).where(PaddleSubscription.user_id == user_id).limit(1))
    return used is None


async def subscriptions_of(session, user_id: str) -> list[PaddleSubscription]:
    """Newest first, with any subscription that can still renew ahead of ended ones."""
    rows = (await session.scalars(select(PaddleSubscription).where(PaddleSubscription.user_id == user_id)
                                  .order_by(PaddleSubscription.created_at.desc()))).all()
    return sorted(rows, key=lambda row: row.status not in LIVE_STATUSES)


async def account_for(session, user_id: str) -> PaddleAccount:
    account = await session.get(PaddleAccount, user_id)
    if account is None:
        account = PaddleAccount(user_id=user_id)
        session.add(account)
    return account


@asynccontextmanager
async def one_at_a_time(session, user_id: str):
    """Let one billing action per student run at once, without holding a database
    lock during calls to Paddle. The claim lapses by itself if the server stops."""
    await lock_user(session, user_id)
    account = await account_for(session, user_id)
    now = datetime.now(timezone.utc)
    if account.busy_until and aware(account.busy_until) > now:
        await session.rollback()
        raise fail(409, "busy", "We're still working on your last request. Please wait a moment and try again.")
    mine = account.busy_until = now + BUSY_FOR
    await session.commit()
    try:
        yield
    finally:
        await session.rollback()
        await lock_user(session, user_id)
        account = await session.get(PaddleAccount, user_id)
        if account and aware(account.busy_until) == mine:
            account.busy_until = None
        await session.commit()


# Checkout

async def pending_checkouts(session, user_id: str) -> list[PaddlePayment]:
    rows = (await session.scalars(select(PaddlePayment).where(
        PaddlePayment.user_id == user_id, PaddlePayment.status.in_(("pending", "processing"))).order_by(PaddlePayment.created_at.desc()))).all()
    return [row for row in rows if row.origin is None or row.origin in CHECKOUT_ORIGINS]


async def create_checkout(body, request, user, session):
    settings = request.app.state.settings
    if not permitted(settings, user):
        raise fail(503, "not_available", "Paid plans are coming soon")
    user_id, paddle = user.user_id, adapter(request)
    async with one_at_a_time(session, user_id):
        plan = await session.get(Plan, body.plan_id)
        if not plan or not plan.active or plan.price_cents <= 0:
            raise HTTPException(400, "Plan is not available for checkout")
        refuse_if_kept(await session.get(User, user_id), plan)
        if any(row.status in LIVE_STATUSES for row in await subscriptions_of(session, user_id)):
            raise fail(409, "already_subscribed", "You already have a plan. You can change it from your billing page.")
        # At most one payable checkout may exist, so nobody can pay for two plans.
        open_rows = [(row.reference, row.transaction_id, row.plan_id) for row in await pending_checkouts(session, user_id)]
        await session.commit()
        for reference, transaction_id, plan_id in open_rows:
            state = await checkout_state(paddle, transaction_id)
            if state and state["status"] in {"draft", "ready"}:
                if plan_id == body.plan_id:
                    return {"url": f"/checkout?_ptxn={transaction_id}", "session_id": transaction_id}
                try:
                    await paddle.call("PATCH", f"/transactions/{transaction_id}", {"status": "canceled"})
                except PaddleError as exc:
                    if exc.refused:
                        raise fail(409, "payment_processing", "A payment is already going through. Please check your billing page before trying again.") from exc
                    raise
            elif state and state["status"] != "canceled":
                await store(session, settings, paddle, user_id, [("transaction", state)])
                return {"url": f"/payment/success?session_id={transaction_id}", "session_id": transaction_id}
            row = await session.get(PaddlePayment, reference)
            row.status = "canceled" if transaction_id else "abandoned"
            await session.commit()

        user = await session.get(User, user_id)
        plan = await session.get(Plan, body.plan_id)
        intro = await intro_available(session, user_id)
        account = await account_for(session, user_id)
        await session.commit()
        await paddle.validate_catalog(plan, intro)
        customer_id = account.customer_id or await paddle.customer_for(user)
        if customer_id and not account.customer_id:
            account.customer_id = customer_id
            await session.commit()  # On its own, so locks are never taken in the opposite order to a page load.
        payment = PaddlePayment(user_id=user_id, plan_id=body.plan_id)
        session.add(payment)
        await session.commit()
        try:
            result = await paddle.create_transaction(user, plan, payment.reference, customer_id=customer_id, intro=intro)
        except PaddleError as exc:
            if exc.refused:
                payment.status = "abandoned"
                await session.commit()
            raise  # Otherwise unknown: the next attempt replaces this unfinished row.
        transaction_id = str(result.get("id", ""))
        if not TRANSACTION_ID.fullmatch(transaction_id):
            raise PaddleError()
        payment.transaction_id = transaction_id
        await session.commit()
        return {"url": f"/checkout?_ptxn={transaction_id}", "session_id": transaction_id}


async def checkout_state(paddle, transaction_id) -> dict | None:
    if not transaction_id:
        return None
    try:
        return await paddle.call("GET", f"/transactions/{transaction_id}")
    except PaddleError as exc:
        if exc.status == 404:
            return None
        raise


@router.get("/billing/paddle/config")
async def config(request: Request, _: User = Depends(billing_user)):
    return {"environment": "sandbox", "token": request.app.state.settings.paddle_client_token}


@router.get("/billing/paddle/transaction/{transaction_id}")
async def owned_transaction(transaction_id: str, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    """Confirms a checkout link belongs to this student before it is opened."""
    if not TRANSACTION_ID.fullmatch(transaction_id):
        raise HTTPException(404, "Payment not found")
    payment = await session.scalar(select(PaddlePayment).where(PaddlePayment.transaction_id == transaction_id))
    if payment and payment.user_id == user.user_id and payment.status == "past_due":
        # Paddle has the student pay a failed renewal through this same page.
        return {"id": transaction_id, "status": "pending", "kind": "card"}
    if payment and payment.user_id == user.user_id and payment.origin != CARD_UPDATE:
        plan = await session.get(Plan, payment.plan_id)
        first = not payment.subscription_id and await intro_available(session, user.user_id)
        return {"id": transaction_id, "status": payment.status, "kind": "payment", "plan": plan.name, "price_cents": plan.price_cents,
                "intro_offer": {"price_cents": plan.price_cents - 200, "months": 3} if first else None}
    # Paddle makes its own transactions for card updates and sends them to our page.
    owned = {row.subscription_id for row in await subscriptions_of(session, user.user_id)}
    await session.commit()
    if payment is None or payment.user_id == user.user_id:
        state = await checkout_state(adapter(request), transaction_id) if owned else None
        if state and state.get("subscription_id") in owned:
            open_now = state.get("status") in {"draft", "ready", "past_due"}
            return {"id": transaction_id, "status": "pending" if open_now else "closed", "kind": "card"}
    raise HTTPException(404, "Payment not found")


@router.get("/billing/paddle/pending")
async def pending(user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    rows = [row for row in await pending_checkouts(session, user.user_id) if row.transaction_id]
    return {"transaction_id": rows[0].transaction_id if rows else None}


async def payment_status(transaction_id: str, request, user, session):
    """Never unlocks anything. If the webhook is slow it asks Paddle directly."""
    query = select(PaddlePayment).where(PaddlePayment.transaction_id == transaction_id, PaddlePayment.user_id == user.user_id)
    payment = await session.scalar(query)
    if payment is None:
        raise HTTPException(404, "Payment not found")
    user_id = user.user_id
    waiting = datetime.now(timezone.utc) - aware(payment.updated_at) > timedelta(seconds=5)
    if payment.status in {"pending", "processing"} and waiting and permitted(request.app.state.settings, user):
        await sync_user(request, session, user_id)
        payment = await session.scalar(query.execution_options(populate_existing=True))
    return {"session_id": transaction_id, "status": payment.status, "payment_status": payment.status, "declined": payment.failed_at is not None}


async def sync_user(request, session, user_id: str, force: bool = False) -> bool:
    """Bring one student's billing up to date from Paddle's API. Limited per student."""
    if await lock_user(session, user_id) is None:
        return False
    account = await account_for(session, user_id)
    now = datetime.now(timezone.utc)
    if not force and account.synced_at and now - aware(account.synced_at) < SYNC_EVERY:
        await session.rollback()
        return False
    account.synced_at = now
    subscriptions = [row.subscription_id for row in await subscriptions_of(session, user_id)][:3]
    transactions = [row.transaction_id for row in await pending_checkouts(session, user_id) if row.transaction_id][:3]
    await session.commit()
    paddle = adapter(request)
    try:
        records = await fetch_all(paddle, subscriptions, transactions, strict=force)
    except PaddleError:
        return False
    await store(session, request.app.state.settings, paddle, user_id, records)
    return True


# Billing page

def payment_label(payment: PaddlePayment) -> str:
    if payment.status == "paid" and payment.refunded:
        return "refunded" if payment.access_revoked else "partly_refunded"
    return {"paid": "paid", "past_due": "failed", "processing": "processing"}.get(payment.status, payment.status)


def payment_date(payment: PaddlePayment) -> datetime:
    """When it happened, because rows can be stored in any order."""
    return aware(payment.paid_at or payment.failed_at or payment.created_at)


async def last_payment_refunded(session, subscription) -> bool:
    """Was any payment for the newest paid period taken back in full?"""
    rows = (await session.scalars(select(PaddlePayment).where(PaddlePayment.subscription_id == subscription.subscription_id, PaddlePayment.status == "paid"))).all()
    rows = [row for row in rows if row.origin != CARD_UPDATE and row.total != 0 and row.period_end]
    # One period can hold two payments: the main one and an upgrade.
    newest = max((aware(row.period_end) for row in rows), default=None)
    return any(row.access_revoked and aware(row.period_end) >= newest - timedelta(days=1) for row in rows)


def plan_state(subscription, entitled, refunded=False) -> str:
    if subscription is None:
        return "free"
    if subscription.status in {"canceled", "paused"}:
        return "ended" if subscription.status == "canceled" else "paused"
    if subscription.status == "past_due":
        return "payment_problem"
    if refunded and entitled.plan_id == FREE_PLAN:
        return "refunded"
    return "ending" if subscription.scheduled_action == "cancel" else "active"


async def payment_problem(session, settings, user_id: str) -> dict | None:
    """For the notice shown across the app while a renewal payment is failing."""
    if settings.billing_provider != "paddle" or not settings.paddle_sandbox_enabled:
        return None
    current = next(iter(await subscriptions_of(session, user_id)), None)
    if current is None or current.status != "past_due":
        return None
    plan = await session.get(Plan, current.plan_id) if current.plan_id else None
    entitled = await load_entitlement(session, user_id, settings)
    return {"plan": plan.name if plan else "your plan", "has_access": entitled.plan_id != FREE_PLAN}


async def build_summary(request, session, user_id: str) -> dict:
    settings = request.app.state.settings
    user = await CreditService(session, settings).refill_if_needed(user_id)
    entitled = await load_entitlement(session, user_id, settings)
    usable, kept = await load_access(session, user, settings), kept_plan(user)
    names = {row.plan_id: row.name for row in (await session.scalars(select(Plan))).all()}
    rows = await subscriptions_of(session, user_id)
    current = rows[0] if rows else None
    payments = (await session.scalars(select(PaddlePayment).where(
        PaddlePayment.user_id == user_id, PaddlePayment.status.in_(("paid", "past_due", "processing")))
        .order_by(PaddlePayment.created_at.desc()).limit(100))).all()
    payments = sorted((row for row in payments if row.origin != CARD_UPDATE and row.total != 0), key=payment_date, reverse=True)
    waiting = [row for row in await pending_checkouts(session, user_id) if row.transaction_id]
    live = current is not None and current.status in LIVE_STATUSES
    now = datetime.now(timezone.utc)
    next_month = (now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)
    refunded = bool(current and await last_payment_refunded(session, current))
    upgrade_waiting = live and current.status == "active" and not entitled.in_grace and not refunded and entitled.plan_id != FREE_PLAN and (
        PLAN_RANK.get(current.plan_id, 0) > PLAN_RANK[entitled.plan_id])
    unfinished = next((row for row in waiting if row.status == "pending"), None) if not live else None
    return {
        "sandbox": permitted(settings, user),
        "plan": {"id": usable.plan_id, "name": names.get(usable.plan_id)},
        "kept_plan": {"id": kept, "name": names.get(kept)} if kept else None,
        "status": plan_state(current, entitled, refunded),
        "has_access": entitled.plan_id != FREE_PLAN,
        "access_until": iso(entitled.until),
        "in_grace": entitled.in_grace,
        "subscription": {
            "plan": {"id": current.plan_id, "name": names.get(current.plan_id)},
            "next_payment_at": iso(current.next_billed_at) if live else None,
            "next_amount": current.next_amount if live else None, "currency": current.currency,
            "ends_at": iso(current.scheduled_at) if current.scheduled_action == "cancel" else iso(current.canceled_at),
            # A cheaper plan starts once the period already paid for is over.
            "changes_to": names.get(current.plan_id) if live and PLAN_RANK.get(current.plan_id, 0) < PLAN_RANK[entitled.plan_id] else None,
        } if current else None,
        # Not once the student has moved to a plan that is paid for.
        "refunded_but_renewing": bool(live and current.scheduled_action != "cancel" and refunded
                                      and PLAN_RANK.get(current.plan_id, 0) > PLAN_RANK[entitled.plan_id]),
        "confirming": bool(any(row.status == "processing" for row in payments) or upgrade_waiting),
        "unfinished_checkout": {"id": unfinished.transaction_id, "plan": names.get(unfinished.plan_id)} if unfinished else None,
        "intro_used": bool(rows),
        "helps_remaining": user.ai_credits_remaining,
        "helps_refill_at": next_month.isoformat(),
        "payments": [{
            "id": row.transaction_id, "date": iso(row.paid_at or row.failed_at or row.created_at), "plan": names.get(row.plan_id),
            "amount": row.charged if row.charged is not None else row.total, "currency": row.currency, "refunded": row.refunded,
            "status": payment_label(row), "invoice": row.status == "paid" and row.total is not None,
        } for row in payments],
    }


@router.get("/billing/summary")
async def summary(request: Request, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    return await build_summary(request, session, user.user_id)


@router.post("/billing/refresh")
async def refresh(_: EmptyRequest, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    user_id = user.user_id
    await sync_user(request, session, user_id)
    return await build_summary(request, session, user_id)


async def live_subscription(session, user_id: str) -> PaddleSubscription:
    rows = await subscriptions_of(session, user_id)
    if not rows or rows[0].status not in LIVE_STATUSES:
        raise fail(409, "no_plan", "You don't have a paid plan to change.")
    return rows[0]


async def plan_change(body, request, session, user_id: str):
    """Check a change is allowed. Returns (subscription ID, Paddle request, is upgrade)."""
    subscription = await live_subscription(session, user_id)
    entitled = await load_entitlement(session, user_id, request.app.state.settings)
    target = await session.get(Plan, body.plan_id)
    if not target or not target.active or target.price_cents <= 0:
        raise HTTPException(400, "Plan is not available for checkout")
    refuse_if_kept(await session.get(User, user_id), target)
    if subscription.status == "past_due":
        raise fail(409, "payment_problem", "Update your card before changing plan.")
    if entitled.plan_id == FREE_PLAN and await last_payment_refunded(session, subscription):
        raise fail(409, "refunded", "Your payment was refunded. End this plan on your billing page, then choose a new one.")
    if subscription.scheduled_action:
        raise fail(409, "plan_ending", "Your plan is set to end. Choose Keep my plan first, then change it.")
    if subscription.plan_id == body.plan_id and PLAN_RANK[entitled.plan_id] < PLAN_RANK.get(body.plan_id, 0) and await last_payment_refunded(session, subscription):
        raise fail(409, "same_plan", f"Your upgrade was refunded, but your plan is still set to renew as {target.name}. To upgrade again now, change back to your current plan first.")
    if subscription.plan_id == body.plan_id:
        raise fail(409, "same_plan", f"You're already set to {target.name}.")
    if subscription.status != "active" or entitled.plan_id == FREE_PLAN or entitled.in_grace:
        raise fail(409, "confirming", "We're still confirming your last payment. Please try again later.")
    if subscription.next_billed_at and aware(subscription.next_billed_at) - datetime.now(timezone.utc) < RENEWAL_LOCK:
        raise fail(409, "renewing_soon", "Your plan is about to renew. Please try again in an hour.")
    # Compare with what is paid for now: undoing a planned downgrade costs nothing today.
    # "do_not_bill" only skips a charge for the change itself. The next renewal bills the
    # new price; "full_next_billing_period" could add a second charge on top of it.
    upgrade = PLAN_RANK.get(body.plan_id, 0) > PLAN_RANK[entitled.plan_id]
    change = {"items": [{"price_id": adapter(request).price_id(body.plan_id), "quantity": 1}],
              "proration_billing_mode": "prorated_immediately" if upgrade else "do_not_bill"}
    if upgrade:
        change["on_payment_failure"] = "prevent_change"
    return subscription.subscription_id, change, upgrade


async def costs_more(session, settings, user_id: str, plan_id: str) -> bool:
    return PLAN_RANK.get(plan_id, 0) > PLAN_RANK[(await load_entitlement(session, user_id, settings)).plan_id]


async def payment_processing(session, user_id: str) -> bool:
    return bool(await session.scalar(select(PaddlePayment.reference).where(PaddlePayment.user_id == user_id, PaddlePayment.status == "processing").limit(1)))


async def check_no_payment_is_waiting(request, session, user_id: str) -> None:
    """Before charging a card, make sure an earlier charge isn't still on its way to us."""
    if not await sync_user(request, session, user_id, force=True):
        raise fail(502, "not_checked", "We couldn't reach Paddle, so nothing has changed and you haven't been charged. Please try again in a moment.")
    if await payment_processing(session, user_id):
        raise fail(409, "confirming", "We're still confirming your last payment. Please try again later.")


def change_failed(exc: PaddleError) -> HTTPException:
    if not exc.refused:
        return fail(502, "unknown_result", "We're not sure the change went through. Check your billing page before trying again.")
    if "less_than_charge_limit" in exc.code:
        return fail(409, "too_late", "Your plan renews in a few days, so it's too late to upgrade this time. Please try again after your next payment.")
    if "pending_refund" in exc.code:
        return fail(409, "refund_pending", "A refund is still being processed. You can change plan once it's finished.")
    if "declined" in exc.code or "payment" in exc.code:
        return fail(402, "payment_failed", "The payment didn't go through, so your plan hasn't changed. Update your card and try again.")
    if "renewal" in exc.code:
        return fail(409, "renewing_soon", "Your plan is about to renew. Please try again in an hour.")
    return fail(409, "change_refused", "Paddle couldn't make this change, so nothing has changed. Please try again later.")


@router.post("/billing/change-plan/preview")
async def preview_change(body: PlanChoice, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    user_id = user.user_id
    if await costs_more(session, request.app.state.settings, user_id, body.plan_id):
        await sync_user(request, session, user_id)  # Best effort: the change itself insists on it.
        user = await session.get(User, user_id, populate_existing=True)
    subscription_id, change, upgrade = await plan_change(body, request, session, user_id)
    credits = CreditService(session, request.app.state.settings)
    used = await credits.used_this_month(user_id)
    plan, today = await session.get(Plan, body.plan_id), await session.get(Plan, user.plan_id)
    subscription = await session.get(PaddleSubscription, subscription_id)
    end = aware(subscription.current_period_end)
    start = aware(subscription.current_period_start) or (end and end - timedelta(days=30))
    share = min(1, max(0, (end - datetime.now(timezone.utc)) / (end - start))) if end and end > start else 1
    allowance = helps_with_upgrade(today.credits, plan.credits, share)
    await session.commit()
    try:
        result = await adapter(request).call("PATCH", f"/subscriptions/{subscription_id}/preview", change)
    except PaddleError as exc:
        known = change_failed(exc)
        if known.detail["code"] in {"too_late", "refund_pending", "renewing_soon"}:
            raise known from exc
        raise fail(502, "preview_failed", "We couldn't work out the cost, so nothing has changed. Please try again.") from exc

    def amount(name):
        return units(mapping(mapping(mapping(result.get(name)).get("details")).get("totals")).get("grand_total"))

    due_now, later = amount("immediate_transaction"), amount("next_transaction")  # Includes anything added to the renewal.
    if later is None:
        later = amount("recurring_transaction_details")
    if later is None:
        later = units(mapping(mapping(result.get("recurring_transaction_details")).get("totals")).get("grand_total"))
    if upgrade and due_now is None:
        raise fail(502, "preview_failed", "We couldn't work out the cost, so nothing has changed. Please try again.")
    period_end = mapping(result.get("current_billing_period")).get("ends_at")
    return {"plan": plan.name, "upgrade": upgrade, "due_now": due_now if upgrade else 0, "next_amount": later,
            "currency": text(result.get("currency_code"), 3) or "USD",
            "next_payment_at": iso(instant(result.get("next_billed_at")) or instant(period_end)),
            "helps_used": used, "helps_after": max(0, allowance - used) if upgrade else None,
            "monthly_helps": plan.credits}


@router.post("/billing/change-plan")
async def change_plan(body: QuotedChange, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    user_id = user.user_id
    async with one_at_a_time(session, user_id):
        await plan_change(body, request, session, user_id)
        if await costs_more(session, request.app.state.settings, user_id, body.plan_id):
            await check_no_payment_is_waiting(request, session, user_id)
        subscription_id, change, upgrade = await plan_change(body, request, session, user_id)
        renewal = aware((await session.get(PaddleSubscription, subscription_id)).next_billed_at)
        moved = body.next_payment_at and renewal and abs(renewal - aware(body.next_payment_at)) > timedelta(days=1)
        if upgrade and (body.upgrade is False or moved):
            raise fail(409, "quote_changed", "The cost has changed since you opened this, so nothing has changed and you haven't been charged. Please check it again.")
        await session.commit()
        try:
            # Paddle may charge a card before it replies, which can be slow.
            result = await adapter(request).call("PATCH", f"/subscriptions/{subscription_id}", change, timeout=30)
        except PaddleError as exc:
            if not exc.refused and await sync_user(request, session, user_id, force=True):
                changed = await session.get(PaddleSubscription, subscription_id, populate_existing=True)
                if changed and changed.plan_id == body.plan_id:  # It did go through.
                    return await build_summary(request, session, user_id)
            raise change_failed(exc) from exc
        # Access still waits for the completed payment, not for this reply.
        await store(session, request.app.state.settings, adapter(request), user_id, [("subscription", result)])
    return await build_summary(request, session, user_id)


async def refunded_without_access(request, session, user_id: str, subscription) -> bool:
    entitled = await load_entitlement(session, user_id, request.app.state.settings)
    return entitled.plan_id == FREE_PLAN and await last_payment_refunded(session, subscription)


@router.post("/billing/cancel")
async def cancel_plan(_: EmptyRequest, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    user_id = user.user_id
    async with one_at_a_time(session, user_id):
        subscription = await live_subscription(session, user_id)
        refunded = await refunded_without_access(request, session, user_id, subscription)
        if refunded or subscription.status == "past_due":
            # Ending at once would throw away a payment we haven't heard about yet.
            if not await sync_user(request, session, user_id, force=True):
                raise fail(502, "cancel_failed", "We couldn't reach Paddle, so your plan hasn't been cancelled yet. Please try again in a moment.")
            subscription = (await subscriptions_of(session, user_id))[0]
            if subscription.status not in LIVE_STATUSES:  # Paddle had already ended it.
                return await build_summary(request, session, user_id)
            if await payment_processing(session, user_id):
                raise fail(409, "confirming", "A payment is going through right now, so your plan hasn't been cancelled yet. Please try again in a few minutes.")
            refunded = await refunded_without_access(request, session, user_id, subscription)
        if subscription.scheduled_action != "cancel" or refunded:
            # With no paid time left to keep, the plan ends straight away.
            when = "immediately" if refunded or subscription.status in {"past_due", "paused"} else "next_billing_period"
            subscription_id = subscription.subscription_id
            await session.commit()
            try:
                result = await adapter(request).call("POST", f"/subscriptions/{subscription_id}/cancel", {"effective_from": when})
            except PaddleError as exc:
                raise fail(502, "cancel_failed", "We couldn't confirm the cancellation. Check your billing page, then try again or email hello@heysyntax.com.") from exc
            await store(session, request.app.state.settings, adapter(request), user_id, [("subscription", result)])
    return await build_summary(request, session, user_id)


@router.post("/billing/resume")
async def keep_plan(_: EmptyRequest, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    user_id = user.user_id
    async with one_at_a_time(session, user_id):
        subscription = await live_subscription(session, user_id)
        if subscription.scheduled_action == "cancel":
            subscription_id = subscription.subscription_id
            await session.commit()
            try:
                result = await adapter(request).call("PATCH", f"/subscriptions/{subscription_id}", {"scheduled_change": None})
            except PaddleError as exc:
                raise fail(502, "resume_failed", "We couldn't restore your plan. Please try again before it ends.") from exc
            await store(session, request.app.state.settings, adapter(request), user_id, [("subscription", result)])
    return await build_summary(request, session, user_id)


async def portal_links(request, session, user_id: str, subscription=None) -> dict | None:
    """Paddle's portal shows everything under a customer, so it only opens for a
    customer Syllo created for this student (see PaddleBillingService.customer_for)."""
    account = await session.get(PaddleAccount, user_id)
    customer_id = account.customer_id if account else None
    if not customer_id or (subscription and subscription.customer_id != customer_id):
        return None
    wanted = [subscription.subscription_id] if subscription else []
    await session.commit()
    return (await adapter(request).call("POST", f"/customers/{customer_id}/portal-sessions", {"subscription_ids": wanted} if wanted else {})).get("urls")


def safe_link(url) -> str:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise PaddleError()
    return url


async def portal(request, user, session):
    if not permitted(request.app.state.settings, user):
        raise fail(503, "not_available", "Paid plans are coming soon")
    links = await portal_links(request, session, user.user_id)
    if links is None:
        raise fail(400, "no_portal", "There is no Paddle account to open yet.")
    return {"url": safe_link(mapping(links.get("general")).get("overview"))}


@router.post("/billing/update-card")
async def update_card(_: EmptyRequest, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    user_id = user.user_id
    subscription = await live_subscription(session, user_id)
    subscription_id = subscription.subscription_id
    try:
        links = await portal_links(request, session, user_id, subscription)
        item = next((item for item in (links or {}).get("subscriptions") or [] if item.get("id") == subscription_id), None)
        if item and item.get("update_subscription_payment_method"):
            return {"url": safe_link(item["update_subscription_payment_method"])}
    except PaddleError as exc:
        if not exc.refused:
            raise
    result = await adapter(request).call("GET", f"/subscriptions/{subscription_id}/update-payment-method-transaction")
    if not TRANSACTION_ID.fullmatch(str(result.get("id", ""))):
        raise PaddleError()
    return {"url": f"/checkout?_ptxn={result['id']}"}


@router.get("/billing/payments/{transaction_id}/invoice")
async def invoice(transaction_id: str, request: Request, user: User = Depends(billing_user), session: AsyncSession = Depends(get_session)):
    payment = await session.scalar(select(PaddlePayment).where(
        PaddlePayment.transaction_id == transaction_id, PaddlePayment.user_id == user.user_id, PaddlePayment.status == "paid"))
    if payment is None or not TRANSACTION_ID.fullmatch(transaction_id):
        raise HTTPException(404, "Payment not found")
    await session.commit()
    result = await adapter(request).call("GET", f"/transactions/{transaction_id}/invoice?disposition=inline")
    return {"url": safe_link(result.get("url"))}


# Webhook

def parse_event(raw: bytes) -> tuple[str, str, dict, datetime]:
    try:
        event = json.loads(raw)
        json.dumps(event, ensure_ascii=False).encode()  # Refuses text no database can store.
        event_id, kind, data, occurred = event["event_id"], event["event_type"], event["data"], instant(event["occurred_at"])
    except (KeyError, ValueError, TypeError) as exc:
        raise HTTPException(400, "Invalid Paddle event") from exc
    if not (isinstance(data, dict) and isinstance(kind, str) and isinstance(event_id, str)
            and 0 < len(event_id) <= 64 and 0 < len(kind) <= 100 and occurred):
        raise HTTPException(400, "Invalid Paddle event")
    return event_id, kind, data, occurred


async def handle_event(session, settings, paddle, event_id: str, kind: str, data: dict, occurred: datetime) -> None:
    entity = kind.split(".")[0]
    user_id = await find_user_id(session, entity, data) if entity in APPLY else None
    if user_id:
        await lock_user(session, user_id)  # Duplicates now queue here, one by one.
    if await session.get(PaddleEvent, event_id):
        await session.rollback()
        return
    record = PaddleEvent(event_id=event_id, event_type=kind, entity_id=text(data.get("id")), user_id=user_id, occurred_at=occurred)
    session.add(record)
    try:
        await session.flush()
    except IntegrityError:  # The same event was stored by a parallel delivery.
        await session.rollback()
        return
    if user_id:
        record.outcome, record.detail = await APPLY[entity](session, paddle, user_id, data, occurred)
        await refresh_plan(session, settings, user_id)
    elif entity == "adjustment":
        record.outcome, record.detail = await APPLY[entity](session, paddle, None, data, occurred)
    else:
        record.outcome = "ignored"
        record.detail = "No matching Syllo account" if entity in APPLY else None
    if record.outcome == "rejected":
        log.warning("Paddle event %s (%s) not applied: %s", event_id, kind, record.detail)
    await session.commit()


@router.post("/webhooks/paddle")
async def webhook(request: Request, session: AsyncSession = Depends(get_session)):
    settings = request.app.state.settings
    if settings.billing_provider != "paddle" or not settings.paddle_sandbox_enabled or not settings.paddle_webhook_secret:
        raise HTTPException(503, "Sandbox billing is not configured")
    raw = await request.body()
    if len(raw) > 1_000_000 or not verify_signature(raw, request.headers.get("Paddle-Signature", ""), settings.paddle_webhook_secret.get_secret_value()):
        raise HTTPException(400, "Invalid Paddle signature")
    event_id, kind, data, occurred = parse_event(raw)
    for attempt in range(3):
        try:
            await handle_event(session, settings, adapter(request), event_id, kind, data, occurred)
            break
        except DBAPIError as exc:
            await session.rollback()
            code = exc.orig.args[0] if exc.orig is not None and exc.orig.args else None
            if code not in RETRYABLE_MYSQL_ERRORS or attempt == 2:
                raise
    return {"ok": True}
