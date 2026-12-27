"""Real row locks, so opt-in: see test_circle_mysql_concurrency for the two variables."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from backend.app.models import AIUsageLog, PaddleEvent, PaddlePayment, PaddleSubscription, Plan, User
from backend.app.services.credits import CreditService
from backend.tests.paddle_fake import make_world
from backend.tests.test_circle_mysql_concurrency import mysql_app  # noqa: F401

pytestmark = pytest.mark.asyncio


async def ready(mysql_app):  # noqa: F811
    async with mysql_app[1]() as session:
        session.add_all([Plan(plan_id="scholar", name="Scholar", price_cents=899, credits=250), Plan(plan_id="deans_list", name="Dean's List", price_cents=1399, credits=800)])
        await session.commit()
    return await make_world(mysql_app)


async def total(world, model):
    async with world.factory() as session:
        return await session.scalar(select(func.count()).select_from(model))


async def test_many_tabs_create_one_checkout(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    results = await asyncio.gather(*(world.post("checkout", {"plan_id": plan}) for plan in ["scholar", "deans_list"] * 3))
    assert all(row.status_code in (200, 409) for row in results) and any(row.status_code == 200 for row in results)
    assert sum(row["status"] == "ready" for row in world.paddle.transactions.values()) == 1


async def test_parallel_and_repeated_deliveries(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    row, sub = world.paddle.pay(await world.checkout())
    created = json.loads(json.dumps(sub))
    sub["updated_at"] = world.paddle.tick()
    events = [("transaction.completed", row, "evt_paid"), ("subscription.created", created, "evt_new"), ("subscription.updated", sub, "evt_upd")]
    await asyncio.gather(*(world.send(*event) for event in events * 4))
    assert await world.plan() == "scholar"
    assert [await total(world, model) for model in (PaddleEvent, PaddlePayment, PaddleSubscription)] == [3, 1, 1]


async def test_same_unknown_event_in_parallel(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    await asyncio.gather(*(world.send("customer.updated", {"id": "ctm_x"}, "evt_same") for _ in range(6)))
    assert await total(world, PaddleEvent) == 1


async def test_payment_arriving_while_helps_are_used(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    row, _ = world.paddle.pay(await world.checkout())

    async def ask():
        async with world.factory() as session:
            await CreditService(session, world.app.state.settings).consume(world.user.user_id, commit=False)
            session.add(AIUsageLog(user_id=world.user.user_id, feature="chat", ok=True, credits=1))
            await session.commit()

    await asyncio.gather(*(ask() for _ in range(5)), world.send("transaction.completed", row), *(ask() for _ in range(4)))
    async with world.factory() as session:
        user = await session.get(User, world.user.user_id)
        assert (user.plan_id, user.ai_credits_remaining) == ("scholar", 241)


async def test_two_changes_at_once(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    await world.subscribe()
    results = await asyncio.gather(*(world.post("change-plan", {"plan_id": "deans_list"}) for _ in range(4)))
    assert sorted(row.status_code for row in results) == [200, 409, 409, 409]
    assert sum(row["origin"] == "subscription_update" for row in world.paddle.transactions.values()) == 1


async def test_full_helps_after_a_renewal_are_added_once(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=24))
    await world.post("change-plan", {"plan_id": "deans_list"})
    await world.send("transaction.completed", next(row for row in world.paddle.transactions.values() if row["origin"] == "subscription_update"))
    assert (await world.summary())["helps_remaining"] == 360
    row = world.paddle.renew(sub)
    await asyncio.gather(*(world.get("usage") for _ in range(6)), world.send("transaction.completed", row), *(world.get("usage") for _ in range(6)))
    await asyncio.gather(*(world.get("usage") for _ in range(6)))
    assert (await world.summary())["helps_remaining"] == 800


async def test_first_checkout_does_not_deadlock_page_loads(mysql_app):  # noqa: F811
    world = await ready(mysql_app)
    results = await asyncio.gather(world.post("checkout", {"plan_id": "scholar"}), *(world.get("usage") for _ in range(16)))
    assert [row.status_code for row in results] == [200] * 17
