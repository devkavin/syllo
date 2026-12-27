from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import Settings
from backend.app.models import AIUsageLog, PaddleAccount, Plan, Referral, User
from backend.app.services.entitlements import PLAN_RANK, Entitlement, load_access

BONUS_QUESTS = (
    {"id": "onboarded", "label": "Finish setting up", "credits": 10},
    {"id": "first_subject", "label": "Add your first subject", "credits": 5},
    {"id": "first_session", "label": "Log your first focus session", "credits": 5},
    {"id": "first_lesson", "label": "Mark your first lesson done", "credits": 5},
    {"id": "first_review", "label": "Complete your first review", "credits": 5},
)


def current_period() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def referral_month_bounds() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    return start, (start + timedelta(days=32)).replace(day=1)


def monthly_allowance(user: User, plan: Plan | None, settings: Settings) -> int:
    if user.plan_id == "freshman" and all(
        (user.credit_bonuses or {}).get(quest["id"]) for quest in BONUS_QUESTS
    ):
        return settings.free_plan_milestone_max_credits
    return plan.credits if plan else 0


def helps_with_upgrade(lower: int, higher: int, share: float) -> int:
    """A mid-period upgrade costs part of the price, so it adds part of the extra helps."""
    return min(higher, lower + round(max(0, higher - lower) * share))


class CreditService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    async def _locked_user(self, user_id: str) -> User:
        user = await self.session.scalar(
            select(User).where(User.user_id == user_id).with_for_update().execution_options(populate_existing=True)
        )
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        return user

    async def used_this_month(self, user_id: str) -> int:
        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        # A help being answered right now is already spent, but is logged as 0 until done.
        answering = and_(AIUsageLog.error_code == "pending", AIUsageLog.created_at >= now - timedelta(minutes=10))
        rows = (await self.session.execute(select(AIUsageLog.credits, AIUsageLog.error_code).where(
            AIUsageLog.user_id == user_id, AIUsageLog.created_at >= month_start,
            or_(AIUsageLog.credits > 0, answering)))).all()
        return sum(max(credits, 1 if error == "pending" else 0) for credits, error in rows)

    async def allowance(self, user: User, entitled: Entitlement | None = None) -> int:
        """This month's helps for the user's current plan."""
        plan = await self.session.get(Plan, user.plan_id)
        full = monthly_allowance(user, plan, self.settings)
        if entitled is None and self.settings.billing_provider == "paddle" and user.plan_id != "freshman":
            entitled = await load_access(self.session, user, self.settings)
        if entitled is None or not entitled.upgraded_from or entitled.plan_id != user.plan_id:
            return full
        before = await self.session.get(Plan, entitled.upgraded_from)
        return helps_with_upgrade(before.credits if before else 0, full, entitled.share)

    async def _change_plan(self, user: User, entitled: Entitlement) -> None:
        """Move to a plan without ever handing back helps already used this month."""
        lower = PLAN_RANK.get(entitled.plan_id, 0) < PLAN_RANK.get(user.plan_id, 0)
        same_month = user.credit_period == current_period()
        user.plan_id = entitled.plan_id
        left = max(0, await self.allowance(user, entitled) - await self.used_this_month(user.user_id))
        if entitled.in_grace and not same_month:
            # A new month's helps wait until the renewal is paid.
            user.ai_credits_remaining, user.bonus_credits_remaining = min(user.ai_credits_remaining, left), 0
            return
        user.ai_credits_remaining = min(user.ai_credits_remaining, left) if lower and same_month else left
        user.bonus_credits_remaining = 0
        user.credit_period = current_period()

    async def _apply_refill(self, user: User) -> None:
        entitled = account = None
        period = current_period()
        if self.settings.billing_provider == "paddle":
            entitled = await load_access(self.session, user, self.settings)
            account = await self.session.scalar(select(PaddleAccount).where(PaddleAccount.user_id == user.user_id)
                                                .with_for_update().execution_options(populate_existing=True))
            granted = account.helps_granted if account and user.credit_period == period and user.plan_id == entitled.plan_id else None
            if entitled.plan_id != user.plan_id:
                await self._change_plan(user, entitled)
            elif granted is not None:
                # The renewal after an upgrade pays the full price: add the rest. If one
                # of two upgrades is refunded, its share goes back.
                allowance = await self.allowance(user, entitled)
                if allowance != granted:
                    left, now = max(0, allowance - await self.used_this_month(user.user_id)), user.ai_credits_remaining
                    user.ai_credits_remaining = min(now + allowance - granted, max(now, left)) if allowance > granted else min(now, left)
            if user.credit_period != period and entitled.in_grace:
                return  # The renewal isn't paid yet, so a new month's helps wait for it.
        recurring = await self.allowance(user, entitled)
        if account:
            account.helps_granted = recurring if user.plan_id != "freshman" else None
        if user.credit_period == period:
            return
        if user.plan_id == "freshman":
            user.bonus_credits_remaining = min(
                max(0, user.bonus_credits_remaining),
                max(0, self.settings.free_plan_max_credits - recurring),
            )
            user.ai_credits_remaining = recurring + user.bonus_credits_remaining
        else:
            user.bonus_credits_remaining = 0
            user.ai_credits_remaining = recurring
        user.credit_period = period

    async def refill_if_needed(self, user_id: str, *, commit: bool = True) -> User:
        user = await self._locked_user(user_id)
        await self._apply_refill(user)
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return user

    async def consume(
        self, user_id: str, amount: int = 1, *, commit: bool = True
    ) -> int:
        remaining, _ = await self.consume_with_source(user_id, amount, commit=commit)
        return remaining

    async def consume_with_source(
        self, user_id: str, amount: int = 1, *, commit: bool = True
    ) -> tuple[int, int]:
        if amount < 1:
            raise ValueError("Credit amount must be positive")
        user = await self._locked_user(user_id)
        await self._apply_refill(user)
        if user.ai_credits_remaining < amount:
            await self.session.rollback()
            raise HTTPException(
                status_code=402,
                detail="You've used all your study companion helps for this month.",
            )
        recurring_remaining = max(0, user.ai_credits_remaining - user.bonus_credits_remaining)
        bonus_used = max(0, amount - recurring_remaining)
        user.ai_credits_remaining -= amount
        user.bonus_credits_remaining -= bonus_used
        remaining = user.ai_credits_remaining
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return remaining, bonus_used

    async def grant_bonus(
        self, user_id: str, amount: int, cap: int, *, commit: bool = True
    ) -> int:
        user = await self._locked_user(user_id)
        await self._apply_refill(user)
        awarded = max(0, min(amount, cap - user.ai_credits_remaining))
        user.ai_credits_remaining += awarded
        if user.plan_id == "freshman":
            user.bonus_credits_remaining += awarded
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return awarded

    async def award_signup_referral(
        self, referrer_id: str, referred_user_id: str, *, commit: bool = True
    ) -> int:
        # Lock the referrer across count, award, and referral insert so two
        # simultaneous signups cannot both claim the final monthly reward.
        referrer = await self._locked_user(referrer_id)
        start, end = referral_month_bounds()
        rewarded_this_month = await self.session.scalar(
            select(func.count())
            .select_from(Referral)
            .where(
                Referral.referrer_id == referrer_id,
                Referral.credits_awarded > 0,
                Referral.created_at >= start,
                Referral.created_at < end,
            )
        )
        awarded = 0
        if rewarded_this_month < self.settings.referral_monthly_limit:
            await self._apply_refill(referrer)
            plan = await self.session.get(Plan, referrer.plan_id)
            cap = (
                self.settings.free_plan_max_credits
                if referrer.plan_id == "freshman"
                else (plan.credits if plan else referrer.ai_credits_remaining)
            )
            awarded = max(
                0,
                min(self.settings.referral_bonus_credits, cap - referrer.ai_credits_remaining),
            )
            referrer.ai_credits_remaining += awarded
            if referrer.plan_id == "freshman":
                referrer.bonus_credits_remaining += awarded
        self.session.add(
            Referral(
                referrer_id=referrer_id,
                referred_user_id=referred_user_id,
                credits_awarded=awarded,
            )
        )
        if commit:
            await self.session.commit()
        else:
            await self.session.flush()
        return awarded

    async def refund(self, user_id: str, amount: int = 1, *, bonus_amount: int = 0) -> int:
        user = await self._locked_user(user_id)
        plan = await self.session.get(Plan, user.plan_id)
        cap = (
            self.settings.free_plan_max_credits
            if user.plan_id == "freshman"
            else (plan.credits if plan else user.ai_credits_remaining + amount)
        )
        restored = min(amount, max(0, cap - user.ai_credits_remaining))
        user.ai_credits_remaining += restored
        user.bonus_credits_remaining += min(restored, bonus_amount)
        remaining = user.ai_credits_remaining
        await self.session.commit()
        return remaining
