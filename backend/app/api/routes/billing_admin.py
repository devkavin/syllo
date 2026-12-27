"""Read-only billing overview for the owner. Refunds and edits happen in Paddle."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.dependencies import require_owner
from backend.app.api.routes.paddle import iso, payment_date, sync_user
from backend.app.database import get_session
from backend.app.models import PaddleEvent, PaddlePayment, PaddleSubscription, Plan, User
from backend.app.services.entitlements import CARD_UPDATE, LIVE_STATUSES, resolve

router = APIRouter(prefix="/admin/billing", tags=["admin"])
LIMIT = 500


def category(subscription: PaddleSubscription) -> str:
    if subscription.status == "past_due":
        return "failed"
    if subscription.status in {"canceled", "paused"}:
        return "ended"
    return "ending" if subscription.scheduled_action == "cancel" else "paying"


async def overview(session: AsyncSession) -> dict:
    names = {row.plan_id: row.name for row in (await session.scalars(select(Plan))).all()}
    subscriptions = (await session.scalars(select(PaddleSubscription).order_by(PaddleSubscription.updated_at.desc()).limit(LIMIT))).all()
    declined = (await session.scalars(select(PaddlePayment).where(
        PaddlePayment.failed_at.is_not(None), PaddlePayment.subscription_id.is_(None), PaddlePayment.status != "paid")
        .order_by(PaddlePayment.updated_at.desc()).limit(LIMIT))).all()
    user_ids = {row.user_id for row in [*subscriptions, *declined]}
    users = {row.user_id: row for row in (await session.scalars(select(User).where(User.user_id.in_(user_ids)))).all()} if user_ids else {}
    payments: dict[str, list[PaddlePayment]] = {}
    for row in (await session.scalars(select(PaddlePayment).where(PaddlePayment.user_id.in_(user_ids)))).all() if user_ids else []:
        payments.setdefault(row.user_id, []).append(row)
    for own in payments.values():
        own.sort(key=payment_date, reverse=True)
    now = datetime.now(timezone.utc)

    def student(user_id):
        user = users.get(user_id)
        return {"user_id": user_id, "name": user.name if user else "", "email": user.email if user else ""}

    live_count: dict[str, int] = {}
    for row in subscriptions:
        live_count[row.user_id] = live_count.get(row.user_id, 0) + (row.status in LIVE_STATUSES)
    rows = []
    for row in subscriptions:
        own = [item for item in payments.get(row.user_id, []) if item.subscription_id == row.subscription_id and item.origin != CARD_UPDATE and item.total != 0]
        last = next((item for item in own if item.status == "paid"), None)
        problem = next((item for item in own if item.failed_at and item.status != "paid"), None)
        notes = []
        if live_count[row.user_id] > 1 and row.status in LIVE_STATUSES:
            notes.append("Has more than one live subscription")
        if last and last.refunded:
            notes.append("Last payment refunded" if last.access_revoked else "Last payment partly refunded")
            if last.access_revoked and category(row) == "paying":
                notes.append("Still set to renew")
        rows.append({**student(row.user_id), "category": category(row), "plan": names.get(row.plan_id), "status": row.status,
            "has_access": resolve([row], own, now).plan_id != "freshman", "customer_id": row.customer_id, "subscription_id": row.subscription_id,
            "last_payment": {"amount": last.charged if last.charged is not None else last.total, "currency": last.currency, "date": iso(last.paid_at)} if last else None,
            "failure": {"code": problem.failure_code, "date": iso(problem.failed_at)} if problem else None,
            "next_payment_at": iso(row.next_billed_at) if category(row) in {"paying", "failed"} else None,
            "ends_at": iso(row.scheduled_at) if category(row) == "ending" else iso(row.canceled_at), "notes": notes})
    subscribed = {row.user_id for row in subscriptions}
    seen = set()
    for row in declined:
        if row.user_id in subscribed or row.user_id in seen:
            continue
        seen.add(row.user_id)
        rows.append({**student(row.user_id), "category": "failed", "plan": names.get(row.plan_id), "status": "checkout_declined", "has_access": False,
            "customer_id": None, "subscription_id": None, "last_payment": None, "failure": {"code": row.failure_code, "date": iso(row.failed_at)},
            "next_payment_at": None, "ends_at": None, "notes": ["Never completed a first payment"]})
    rejected = (await session.scalars(select(PaddleEvent).where(PaddleEvent.outcome == "rejected").order_by(PaddleEvent.created_at.desc()).limit(20))).all()
    counts = {name: sum(row["category"] == name for row in rows) for name in ("paying", "failed", "ending", "ended")}
    return {"counts": counts, "rows": rows, "limit_reached": len(subscriptions) == LIMIT,
            "problems": [{"event_id": row.event_id, "type": row.event_type, "entity_id": row.entity_id, "detail": row.detail, "date": iso(row.created_at)} for row in rejected]}


@router.get("")
async def billing_overview(_=Depends(require_owner), session: AsyncSession = Depends(get_session)) -> dict:
    return await overview(session)


@router.post("/{user_id}/refresh")
async def refresh_student(user_id: str, request: Request, _=Depends(require_owner), session: AsyncSession = Depends(get_session)) -> dict:
    if await session.get(User, user_id) is None:
        raise HTTPException(404, "User not found")
    await sync_user(request, session, user_id)
    return await overview(session)
