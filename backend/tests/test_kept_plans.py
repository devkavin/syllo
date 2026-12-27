"""Plans people had before Paddle billing stay theirs, at no cost."""
import pytest

from backend.app.models import User
from backend.tests.paddle_fake import make_world

pytestmark = pytest.mark.asyncio


async def keeper(sql_app, plan):
    world = await make_world(sql_app)
    async with world.factory() as session:
        user = await session.get(User, world.user.user_id)
        user.plan_id = user.kept_plan_id = plan
        await session.commit()
    return world


async def test_a_kept_plan_survives_refills_and_costs_nothing(sql_app):
    world = await keeper(sql_app, "deans_list")
    summary = await world.summary()
    assert summary["plan"]["id"] == "deans_list" and summary["kept_plan"]["id"] == "deans_list"
    assert summary["helps_remaining"] == 800 and summary["status"] == "free"
    for plan in ("scholar", "deans_list"):
        response = await world.post("checkout", {"plan_id": plan})
        assert response.status_code == 409 and response.json()["detail"]["code"] == "already_included"
    assert not world.paddle.transactions


async def test_a_kept_plan_survives_with_test_checkout_switched_off(sql_app):
    world = await keeper(sql_app, "scholar")
    world.app.state.settings = world.app.state.settings.model_copy(update={"paddle_sandbox_enabled": False})
    assert await world.plan() == "scholar"


async def test_paying_for_more_then_leaving_returns_to_the_kept_plan(sql_app):
    world = await keeper(sql_app, "scholar")
    row, sub = await world.subscribe("deans_list")
    assert await world.plan() == "deans_list"
    response = await world.post("change-plan/preview", {"plan_id": "scholar"})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "already_included"
    await world.send("adjustment.created", world.paddle.adjust(row))
    summary = await world.summary()
    assert summary["plan"]["id"] == "scholar" and summary["status"] == "refunded"
    assert (await world.post("cancel")).status_code == 200
    assert sub["status"] == "canceled" and await world.plan() == "scholar"


async def test_people_without_a_kept_plan_still_need_a_payment(sql_app):
    world = await make_world(sql_app)
    async with world.factory() as session:
        (await session.get(User, world.user.user_id)).plan_id = "deans_list"
        await session.commit()
    assert await world.plan() == "freshman"
