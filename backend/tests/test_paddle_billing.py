import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.app.config import Settings
from backend.app.models import AIUsageLog, PaddleAccount, PaddlePayment, PaddleSubscription, User
from backend.app.services.credits import CreditService
from backend.app.services.paddle_billing import PaddleError
from backend.tests.paddle_fake import make_world
from backend.tests.test_student_launch import headers, person

pytestmark = pytest.mark.asyncio


async def use_helps(world, count):
    async with world.factory() as session:
        for _ in range(count):
            await CreditService(session, world.app.state.settings).consume(world.user.user_id, commit=False)
            session.add(AIUsageLog(user_id=world.user.user_id, feature="chat", ok=True, credits=1))
        await session.commit()


async def test_checkout_is_built_by_the_server(sql_app):
    world = await make_world(sql_app)
    await world.checkout()
    body = next(body for method, path, body in world.paddle.calls if (method, path) == ("POST", "/transactions"))
    assert body["items"] == [{"price_id": "pri_scholar", "quantity": 1}] and body["discount_id"] == "dsc_intro"
    assert world.paddle.customers[body["customer_id"]]["email"] == "student@example.com"
    assert set(body["custom_data"]) == {"syllo_reference"}
    assert (await world.post("checkout", {"plan_id": "scholar", "price": 1})).status_code == 422
    assert (await world.post("checkout", {"plan_id": "freshman"})).status_code == 400
    assert (await world.client.post("/api/billing/checkout", json={"plan_id": "scholar"})).status_code == 401


async def test_same_plan_reopens_and_another_plan_replaces_the_checkout(sql_app):
    world = await make_world(sql_app)
    first = await world.checkout()
    assert await world.checkout() == first
    second = await world.checkout("deans_list")
    assert second != first and world.paddle.transactions[first]["status"] == "canceled"
    assert [row["id"] for row in world.paddle.transactions.values() if row["status"] == "ready"] == [second]


async def test_double_click_creates_one_checkout(sql_app):
    world = await make_world(sql_app)
    async with world.factory() as session:
        session.add(PaddleAccount(user_id=world.user.user_id, busy_until=datetime.now(timezone.utc) + timedelta(seconds=30)))
        await session.commit()
    response = await world.post("checkout", {"plan_id": "scholar"})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "busy"
    async with world.factory() as session:  # A crashed request lets go by itself.
        (await session.get(PaddleAccount, world.user.user_id)).busy_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        await session.commit()
    await world.checkout()
    assert (await world.post("checkout", {"plan_id": "scholar"})).status_code == 200


async def test_already_paid_checkout_goes_to_confirmation(sql_app):
    world = await make_world(sql_app)
    transaction = await world.checkout()
    world.paddle.pay(transaction)  # The webhook hasn't arrived.
    response = await world.post("checkout", {"plan_id": "deans_list"})
    assert response.json()["url"] == f"/payment/success?session_id={transaction}"
    assert await world.plan() == "scholar" and world.paddle.paths("POST").count("/transactions") == 1


async def test_checkout_recovers_from_paddle_failures(sql_app):
    world = await make_world(sql_app)
    world.paddle.failures[("POST", "/transactions")] = httpx.ReadTimeout("slow")
    response = await world.post("checkout", {"plan_id": "scholar"})
    assert response.status_code == 502 and "Paddle" in response.json()["detail"]["message"]
    world.paddle.failures[("POST", "/transactions")] = (400, "transaction_default_checkout_url_not_set")
    assert (await world.post("checkout", {"plan_id": "scholar"})).status_code == 502
    world.paddle.failures.clear()
    transaction = await world.checkout()
    world.paddle.failures[("PATCH", "/transactions")] = (400, "transaction_immutable_while_processing_payment")
    assert (await world.post("checkout", {"plan_id": "deans_list"})).json()["detail"]["code"] == "payment_processing"
    assert world.paddle.transactions[transaction]["status"] == "ready"


async def test_checkout_lost_to_a_timeout_still_counts_when_paid(sql_app):
    world = await make_world(sql_app)
    world.paddle.failures[("POST", "/transactions")] = httpx.ReadTimeout("slow")
    await world.post("checkout", {"plan_id": "scholar"})
    async with world.factory() as session:
        reference = await session.scalar(select(PaddlePayment.reference))
    row, _ = world.paddle.pay(world.paddle.new_transaction("pri_scholar", "api", None, {"syllo_reference": reference})["id"])
    await world.send("transaction.completed", row)
    assert await world.plan() == "scholar"


async def test_existing_paddle_customer_is_never_linked_by_email_alone(sql_app):
    world = await make_world(sql_app)
    world.paddle.customers["ctm_victim"] = {"id": "ctm_victim", "email": "student@example.com", "custom_data": None}
    world.paddle.failures[("POST", "/customers")] = (409, "customer_already_exists")
    transaction = await world.checkout()
    assert world.paddle.transactions[transaction]["customer_id"] is None
    world.paddle.transactions[transaction]["customer_id"] = "ctm_victim"
    row, sub = world.paddle.pay(transaction)
    await world.send("transaction.completed", row)
    await world.send("subscription.created", sub)
    assert (await world.post("portal")).status_code == 400
    card = (await world.post("update-card")).json()["url"]
    assert card.startswith("/checkout?_ptxn=txn_")
    link = (await world.get("paddle/transaction/" + card.split("=")[1])).json()
    assert link["kind"] == "card" and link["status"] == "pending"
    assert not any("portal-sessions" in path for path in world.paddle.paths("POST"))


async def test_status_page_asks_paddle_when_the_webhook_is_lost(sql_app):
    world = await make_world(sql_app)
    transaction = await world.checkout()
    assert (await world.get(f"status/{transaction}")).json()["status"] == "pending"
    world.paddle.pay(transaction)
    async with world.factory() as session:
        (await session.scalar(select(PaddlePayment))).updated_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        await session.commit()
    assert (await world.get(f"status/{transaction}")).json()["status"] == "paid"
    assert await world.plan() == "scholar"


async def test_opening_the_success_page_unlocks_nothing(sql_app):
    world = await make_world(sql_app)
    transaction = await world.checkout()
    async with world.factory() as session:
        (await session.scalar(select(PaddlePayment))).updated_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        await session.commit()
    for _ in range(3):
        assert (await world.get(f"status/{transaction}")).json()["status"] == "pending"
    await world.post("refresh")
    assert await world.plan() == "freshman"


async def test_other_students_see_nothing(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    other = await person(world.factory, "other@example.com")
    for path in (f"status/{row['id']}", f"paddle/transaction/{row['id']}", f"payments/{row['id']}/invoice"):
        assert (await world.get(path)).status_code == 200
        assert (await world.get(path, other)).status_code == 404
    summary = await world.summary(other)
    assert summary["payments"] == [] and summary["subscription"] is None
    for path in ("cancel", "resume", "update-card"):
        assert (await world.post(path, user=other)).status_code == 409
    assert (await world.post("change-plan", {"plan_id": "deans_list"}, other)).status_code == 409
    assert world.paddle.paths("PATCH") == []


async def test_upgrade_waits_for_its_payment(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe()
    await use_helps(world, 5)
    preview = (await world.post("change-plan/preview", {"plan_id": "deans_list"})).json()
    assert (preview["upgrade"], preview["due_now"], preview["next_amount"], preview["helps_after"]) == (True, 300, 1399, 795)
    response = await world.post("change-plan", {"plan_id": "deans_list"})
    body = next(body for method, _, body in reversed(world.paddle.calls) if method == "PATCH")
    assert body == {"items": [{"price_id": "pri_deans", "quantity": 1}], "proration_billing_mode": "prorated_immediately", "on_payment_failure": "prevent_change"}
    assert response.json()["plan"]["id"] == "scholar" and response.json()["confirming"] is True
    charge = next(row for row in world.paddle.transactions.values() if row["origin"] == "subscription_update")
    await world.send("transaction.completed", charge)
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["confirming"], summary["helps_remaining"]) == ("deans_list", False, 795)
    assert (await world.post("change-plan", {"plan_id": "deans_list"})).json()["detail"]["code"] == "same_plan"
    await world.send("adjustment.updated", world.paddle.adjust(charge))
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["helps_remaining"], summary["confirming"]) == ("scholar", 245, False)


async def test_downgrade_keeps_what_was_paid_for(sql_app):
    world = await make_world(sql_app)
    await world.subscribe("deans_list")
    preview = (await world.post("change-plan/preview", {"plan_id": "scholar"})).json()
    assert preview["upgrade"] is False and preview["due_now"] == 0
    summary = (await world.post("change-plan", {"plan_id": "scholar"})).json()
    assert summary["plan"]["id"] == "deans_list" and summary["subscription"]["changes_to"] == "Scholar"
    summary = (await world.post("change-plan", {"plan_id": "deans_list"})).json()  # Changed their mind: no charge.
    assert summary["subscription"]["changes_to"] is None
    assert preview["next_amount"] == 899  # Never the new price twice.
    modes = {body["proration_billing_mode"] for method, _, body in world.paddle.calls if method == "PATCH"}
    assert modes == {"do_not_bill"}
    assert not any(row["origin"] == "subscription_update" for row in world.paddle.transactions.values())


@pytest.mark.parametrize("failure,status,code", [
    ((400, "subscription_payment_declined"), 402, "payment_failed"),
    ((400, "subscription_locked_renewal"), 409, "renewing_soon"),
    ((400, "subscription_update_transaction_balance_less_than_charge_limit"), 409, "too_late"),
    ((400, "subscription_outstanding_pending_refund"), 409, "refund_pending"),
    ((400, "something_else"), 409, "change_refused"),
    ((500, "internal"), 502, "unknown_result"),
    (httpx.ReadTimeout("slow"), 502, "unknown_result"),
])
async def test_failed_upgrades_are_explained(sql_app, failure, status, code):
    world = await make_world(sql_app)
    await world.subscribe()
    world.paddle.failures[("PATCH", "/subscriptions")] = failure
    response = await world.post("change-plan", {"plan_id": "deans_list"})
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code)
    preview = (await world.post("change-plan/preview", {"plan_id": "deans_list"})).json()["detail"]["code"]
    assert preview == (code if code in {"too_late", "refund_pending", "renewing_soon"} else "preview_failed")
    assert await world.plan() == "scholar"
    world.paddle.failures.clear()
    assert (await world.post("change-plan", {"plan_id": "deans_list"})).status_code == 200


async def test_upgrade_that_worked_but_never_replied_is_recognised(sql_app, monkeypatch):
    world = await make_world(sql_app)
    await world.subscribe()
    paddle = world.app.state.paddle_service
    real = paddle.call

    async def lose_reply(method, path, body=None, **options):
        result = await real(method, path, body, **options)
        if method == "PATCH" and "items" in (body or {}):
            assert options["timeout"] == 30
            raise PaddleError()
        return result

    monkeypatch.setattr(paddle, "call", lose_reply)
    response = await world.post("change-plan", {"plan_id": "deans_list"})
    assert (response.status_code, response.json()["plan"]["id"]) == (200, "deans_list")


async def test_failed_renewal_can_be_paid_from_our_checkout_page(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe()
    row = world.paddle.renew(sub, paid=False)
    await world.send("subscription.past_due", sub)
    await world.send("transaction.past_due", row)
    async with world.factory() as session:  # No portal, so the card is updated on our page.
        (await session.get(PaddleAccount, world.user.user_id)).customer_id = None
        await session.commit()
    assert (await world.post("update-card")).json()["url"] == f"/checkout?_ptxn={row['id']}"
    found = (await world.get(f"paddle/transaction/{row['id']}")).json()
    assert (found["status"], found["kind"]) == ("pending", "card")
    stranger = await person(world.factory, "other@example.com")
    assert (await world.get(f"paddle/transaction/{row['id']}", stranger)).status_code == 404


@pytest.mark.parametrize("upgraded,cancelled_first", [(False, False), (False, True), (True, False)])
async def test_refunded_student_can_start_again_at_once(sql_app, upgraded, cancelled_first):
    world = await make_world(sql_app)
    row, sub = await world.subscribe()
    if upgraded:
        await world.post("change-plan", {"plan_id": "deans_list"})
        await world.send("transaction.completed", next(item for item in world.paddle.transactions.values() if item["origin"] == "subscription_update"))
    if cancelled_first:
        await world.post("cancel")
    await world.send("adjustment.updated", world.paddle.adjust(row))
    summary = await world.summary()
    assert (summary["status"], summary["has_access"], summary["confirming"]) == ("refunded", False, False)
    assert (await world.post("change-plan/preview", {"plan_id": "deans_list" if not upgraded else "scholar"})).json()["detail"]["code"] == "refunded"
    assert (await world.post("cancel")).json()["status"] == "ended"
    await world.checkout()


async def test_refunded_upgrade_can_be_bought_again(sql_app):
    world = await make_world(sql_app)
    await world.subscribe()
    await world.post("change-plan", {"plan_id": "deans_list"})
    upgrade = next(item for item in world.paddle.transactions.values() if item["origin"] == "subscription_update")
    await world.send("transaction.completed", upgrade)
    await world.send("adjustment.updated", world.paddle.adjust(upgrade))
    assert (await world.summary())["status"] == "active" and await world.plan() == "scholar"
    refused = (await world.post("change-plan", {"plan_id": "deans_list"})).json()["detail"]
    assert refused["code"] == "same_plan" and "change back" in refused["message"]
    assert (await world.post("change-plan", {"plan_id": "scholar"})).status_code == 200
    assert (await world.post("change-plan", {"plan_id": "deans_list"})).status_code == 200


async def test_payments_are_listed_by_date_however_they_arrive(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=69))
    first, last = world.paddle.renew(sub), world.paddle.renew(sub)
    first["billed_at"] = (datetime.now(timezone.utc) - timedelta(days=29)).isoformat()
    last["billed_at"] = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    world.paddle.adjust(last)
    summary = (await world.post("refresh")).json()  # Both webhooks were lost.
    assert summary["payments"][0]["id"] == last["id"]
    assert summary["refunded_but_renewing"] is True


async def test_cancel_keep_and_resubscribe_without_the_intro_price(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe()
    summary = (await world.post("cancel")).json()
    assert (summary["status"], summary["plan"]["id"]) == ("ending", "scholar") and summary["subscription"]["ends_at"]
    assert (await world.post("cancel")).status_code == 200  # Second click.
    assert sum(path.endswith("/cancel") for path in world.paddle.paths("POST")) == 1
    assert (await world.post("change-plan", {"plan_id": "deans_list"})).json()["detail"]["code"] == "plan_ending"
    assert (await world.post("checkout", {"plan_id": "deans_list"})).json()["detail"]["code"] == "already_subscribed"
    assert (await world.post("resume")).json()["status"] == "active"
    await use_helps(world, 10)
    sub.update(status="canceled", canceled_at=world.paddle.tick(), updated_at=world.paddle.tick())
    await world.send("subscription.canceled", sub)
    summary = await world.summary()
    assert (summary["status"], summary["plan"]["id"], summary["helps_remaining"]) == ("ended", "freshman", 0)
    assert all("intro_offer" not in plan for plan in (await world.get("plans")).json()["plans"])
    row, new = await world.subscribe()
    assert row["details"]["totals"]["total"] == "899" and new["id"] != sub["id"]
    summary = await world.summary()
    assert (summary["status"], summary["plan"]["id"], summary["helps_remaining"]) == ("active", "scholar", 240)
    sub.update(updated_at=world.paddle.tick())
    await world.send("subscription.updated", sub)  # Late news about the old one.
    assert await world.plan() == "scholar"


async def test_cancel_during_a_payment_problem_ends_at_once(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc) - timedelta(days=31))
    world.paddle.renew(sub, paid=False)
    await world.send("subscription.past_due", sub)
    assert (await world.post("change-plan", {"plan_id": "deans_list"})).json()["detail"]["code"] == "payment_problem"
    assert (await world.post("update-card")).json()["url"] == f"https://portal.test/{sub['id']}/card"
    summary = (await world.post("cancel")).json()
    assert (summary["status"], summary["plan"]["id"]) == ("ended", "freshman")


async def test_helps_cannot_be_farmed_by_switching(sql_app):
    world = await make_world(sql_app)
    await use_helps(world, 10)
    row, _ = await world.subscribe()
    assert (await world.summary())["helps_remaining"] == 240
    await world.send("adjustment.updated", world.paddle.adjust(row))
    assert (await world.summary())["helps_remaining"] == 0


async def test_public_site_limits_test_checkout_to_testers(sql_app):
    world = await make_world(sql_app)
    settings = world.app.state.settings
    settings.environment = "production"
    settings.paddle_sandbox_testers = " Friend@Example.com, claimed@example.com"
    friend, admin = await person(world.factory, "friend@example.com"), await person(world.factory, "admin@example.com", True)
    claimed = await person(world.factory, "claimed@example.com")  # A password sign-up proves nothing about the email.
    async with world.factory() as session:
        (await session.get(User, friend.user_id)).google_sub = "google-friend"
        await session.commit()
    assert (await world.client.get("/api/billing/plans")).json()["checkout_available"] is False
    for user, allowed in ((world.user, False), (claimed, False), (friend, True), (admin, True)):
        assert (await world.get("plans", user)).json()["checkout_available"] is allowed
        assert (await world.get("usage", user)).json()["billing_enabled"] is allowed
        assert (await world.get("paddle/config", user)).status_code == (200 if allowed else 503)
    for path in ("checkout", "change-plan", "change-plan/preview"):
        assert (await world.post(path, {"plan_id": "scholar"})).status_code == 503
    for path in ("cancel", "resume", "refresh", "update-card", "portal"):
        assert (await world.post(path)).status_code == 503


async def test_owner_page_is_for_the_owner_only(sql_app):
    world = await make_world(sql_app)
    row, sub = await world.subscribe()
    owner, admin = await person(world.factory, "owner@example.com", True), await person(world.factory, "admin@example.com", True)

    async def look(user):
        return await world.client.get("/api/admin/billing", headers=headers(world.app, user))

    assert (await look(owner)).status_code == 403  # ADMIN_EMAIL is not set.
    world.app.state.settings.admin_email = "Owner@example.com"
    assert (await world.client.get("/api/admin/billing")).status_code == 401
    assert [(await look(user)).status_code for user in (world.user, admin, owner)] == [403, 403, 200]
    assert (await world.client.post(f"/api/admin/billing/{world.user.user_id}/refresh", headers=headers(world.app, admin))).status_code == 403
    async with world.factory() as session:  # The right email without the admin role is not enough.
        (await session.get(User, owner.user_id)).role = "user"
        await session.commit()
    assert (await look(owner)).status_code == 403
    async with world.factory() as session:
        (await session.get(User, owner.user_id)).role = "admin"
        await session.commit()
    assert (await look(owner)).json()["counts"] == {"paying": 1, "failed": 0, "ending": 0, "ended": 0}
    await world.send("adjustment.updated", world.paddle.adjust(row))
    assert "Still set to renew" in (await look(owner)).json()["rows"][0]["notes"]
    sub.update(status="past_due", updated_at=world.paddle.tick())
    await world.send("subscription.past_due", sub)
    assert (await look(owner)).json()["counts"]["failed"] == 1


async def test_owner_sees_declined_first_payments(sql_app):
    world = await make_world(sql_app)
    transaction = world.paddle.transactions[await world.checkout()]
    transaction.update(payments=[{"status": "error", "error_code": "declined", "created_at": transaction["updated_at"]}], updated_at=world.paddle.tick())
    await world.send("transaction.payment_failed", transaction)
    assert (await world.get(f"status/{transaction['id']}")).json()["declined"] is True
    owner = await person(world.factory, "owner@example.com", True)
    world.app.state.settings.admin_email = "owner@example.com"
    body = (await world.client.get("/api/admin/billing", headers=headers(world.app, owner))).json()
    assert body["counts"]["failed"] == 1 and body["rows"][0]["failure"]["code"] == "declined"


async def test_plans_cannot_be_granted_by_hand(sql_app):
    world = await make_world(sql_app)
    admin = await person(world.factory, "admin@example.com", True)
    auth = headers(world.app, admin)
    path = f"/api/admin/users/{admin.user_id}"
    assert (await world.client.patch(path, json={"plan": "deans_list"}, headers=auth)).status_code == 400
    plan = {"id": "scholar", "name": "Scholar", "price_cents": 1, "credits": 250}
    assert (await world.client.patch("/api/admin/settings", json={"plans": [plan]}, headers=auth)).status_code == 400
    async with world.factory() as session:  # Left over from before Paddle.
        (await session.get(User, world.user.user_id)).plan_id = "deans_list"
        await session.commit()
    assert await world.plan() == "freshman"
    assert (await world.client.post("/api/webhook/stripe", content=b"{}")).status_code == 404


async def test_live_paddle_stays_impossible(sql_app):
    values = {"paddle_sandbox_enabled": True, "app_url": "http://x.test", "paddle_api_key": "pdl_sdbx_apikey_x", "paddle_client_token": "test_x", "paddle_webhook_secret": "x",
              "paddle_price_scholar": "x", "paddle_price_deans_list": "y", "paddle_intro_discount_id": "z", "_env_file": None}
    Settings(**values)
    for change in ({"paddle_api_key": "pdl_live_apikey_x"}, {"paddle_client_token": "live_x"}, {"app_url": None}, {"billing_enabled": True}):
        with pytest.raises(ValidationError):
            Settings(**{**values, **change})


async def test_simultaneous_requests_share_one_claim(sql_app):
    world = await make_world(sql_app)
    results = await asyncio.gather(*(world.post("checkout", {"plan_id": "scholar"}) for _ in range(2)), return_exceptions=True)
    assert world.paddle.paths("POST").count("/transactions") <= 1, results


async def test_unknown_subscription_rows_have_no_access(sql_app):
    world = await make_world(sql_app)
    async with world.factory() as session:
        session.add(PaddleSubscription(subscription_id="sub_x", user_id=world.user.user_id, plan_id="deans_list", status="active"))
        await session.commit()
    assert await world.plan() == "freshman"


async def grant(world):
    async with world.factory() as session:
        return (await session.get(PaddleAccount, world.user.user_id)).helps_granted


async def test_late_upgrade_adds_only_the_helps_it_paid_for(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=24))
    await use_helps(world, 250)
    preview = (await world.post("change-plan/preview", {"plan_id": "deans_list"})).json()
    assert (preview["helps_after"], preview["monthly_helps"]) == (110, 800)  # A fifth of the period is left.
    await world.post("change-plan", {"plan_id": "deans_list"})
    upgrade = next(row for row in world.paddle.transactions.values() if row["origin"] == "subscription_update")
    await world.send("transaction.completed", upgrade)
    for _ in range(2):
        assert (await world.summary())["helps_remaining"] == 110
    assert (await world.get("usage")).json()["monthly_allowance"] == 360

    # The next full payment brings the rest, once.
    row = world.paddle.renew(sub)
    await world.send("transaction.completed", row)
    for _ in range(2):
        assert (await world.summary())["helps_remaining"] == 550
    assert await grant(world) == 800


async def test_new_month_after_a_late_upgrade_gets_the_same_share(sql_app):
    world = await make_world(sql_app)
    await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=24))
    await world.post("change-plan", {"plan_id": "deans_list"})
    await world.send("transaction.completed", next(row for row in world.paddle.transactions.values() if row["origin"] == "subscription_update"))
    async with world.factory() as session:
        user = await session.get(User, world.user.user_id)
        user.credit_period, user.ai_credits_remaining = "2000-01", 0
        await session.commit()
    assert (await world.summary())["helps_remaining"] == 360


async def test_disputing_the_main_payment_also_ends_the_upgrade(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    await world.post("change-plan", {"plan_id": "deans_list"})
    await world.send("transaction.completed", next(item for item in world.paddle.transactions.values() if item["origin"] == "subscription_update"))
    assert await world.plan() == "deans_list"
    await world.send("adjustment.created", world.paddle.adjust(row, action="chargeback"))
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["has_access"], summary["helps_remaining"]) == ("freshman", False, 10)


async def test_unpaid_renewal_does_not_refill_helps(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=31))
    async with world.factory() as session:
        user = await session.get(User, world.user.user_id)
        user.credit_period, user.ai_credits_remaining = "2000-01", 7
        await session.commit()
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["in_grace"], summary["helps_remaining"]) == ("scholar", True, 7)
    await world.send("transaction.completed", world.paddle.renew(sub))
    assert (await world.summary())["helps_remaining"] == 250


@pytest.mark.parametrize("path", ["cancel", "resume", "refresh", "update-card", "portal"])
async def test_forms_on_other_sites_cannot_act_for_the_student(sql_app, path):
    world = await make_world(sql_app)
    await world.subscribe()
    token = headers(world.app, world.user)["Authorization"][7:]
    for kind in ("application/x-www-form-urlencoded", "text/plain"):
        response = await world.client.post(f"/api/billing/{path}", content="{}", headers={"Cookie": f"access_token={token}", "Content-Type": kind, "Origin": "https://other.example.com"})
        assert response.status_code == 422
    assert (await world.summary())["status"] == "active"


async def test_other_admins_cannot_remove_the_owner(sql_app):
    world = await make_world(sql_app)
    world.app.state.settings.admin_email = "owner@example.com"
    owner, admin = await person(world.factory, "owner@example.com", True), await person(world.factory, "admin@example.com", True)

    async def patch(user, role):
        return (await world.client.patch(f"/api/admin/users/{user.user_id}", json={"role": role}, headers=headers(world.app, admin))).status_code

    assert await patch(owner, "user") == 400
    assert (await patch(world.user, "admin"), await patch(world.user, "user")) == (200, 200)


def upgrades(world):
    return [row for row in world.paddle.transactions.values() if row["origin"] == "subscription_update"]


@pytest.mark.parametrize("refund_first", [False, True])
async def test_an_unconfirmed_upgrade_is_never_charged_twice(sql_app, refund_first):
    world = await make_world(sql_app)
    await world.subscribe()
    if refund_first:
        await world.post("change-plan", {"plan_id": "deans_list"})
        await world.send("transaction.completed", upgrades(world)[0])
        await world.send("adjustment.updated", world.paddle.adjust(upgrades(world)[0]))
        await world.post("change-plan", {"plan_id": "scholar"})
        assert (await world.summary())["refunded_but_renewing"] is False
    before = len(upgrades(world))
    # Charged, but no webhook arrives. The student then tries every way round.
    for plan in ("deans_list", "deans_list", "scholar", "deans_list"):
        await world.post("change-plan", {"plan_id": plan})
    assert len(upgrades(world)) == before + 1
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["refunded_but_renewing"]) == ("deans_list", False)


@pytest.mark.parametrize("failure", [(500, "internal"), (429, "too_many_requests"), httpx.ReadTimeout("slow")])
async def test_upgrade_waits_when_paddle_cannot_be_checked(sql_app, failure):
    world = await make_world(sql_app)
    await world.subscribe()
    world.paddle.failures[("GET", "/transactions")] = failure
    response = await world.post("change-plan", {"plan_id": "deans_list"})
    assert (response.status_code, response.json()["detail"]["code"]) == (502, "not_checked") and not upgrades(world)


async def test_payment_still_processing_blocks_another_upgrade(sql_app):
    world = await make_world(sql_app)
    await world.subscribe()
    await world.post("change-plan", {"plan_id": "deans_list"})
    upgrades(world)[0].update(status="paid", updated_at=world.paddle.tick())
    await world.post("change-plan", {"plan_id": "scholar"})
    assert (await world.post("change-plan", {"plan_id": "deans_list"})).json()["detail"]["code"] == "confirming"
    assert len(upgrades(world)) == 1


async def test_ending_a_refunded_plan_keeps_a_renewal_just_paid(sql_app):
    world = await make_world(sql_app)
    row, sub = await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=30, minutes=1))
    await world.send("adjustment.updated", world.paddle.adjust(row))
    assert (await world.summary())["status"] == "refunded"
    world.paddle.renew(sub)  # Its webhook hasn't arrived.
    summary = (await world.post("cancel")).json()
    assert (summary["status"], summary["plan"]["id"]) == ("ending", "scholar")


async def test_unpaid_downgrade_does_not_refill_helps(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe("deans_list", start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=31))
    sub.update(items=[{"price": {"id": "pri_scholar"}, "quantity": 1}], updated_at=world.paddle.tick())
    async with world.factory() as session:
        user = await session.get(User, world.user.user_id)
        user.plan_id, user.credit_period, user.ai_credits_remaining = "deans_list", "2000-01", 3
        await session.commit()
    await world.send("subscription.updated", sub)
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["in_grace"], summary["helps_remaining"]) == ("scholar", True, 3)
    await world.send("transaction.completed", world.paddle.renew(sub))
    assert (await world.summary())["helps_remaining"] == 250


async def test_refunding_one_of_two_upgrades_gives_its_helps_back(sql_app):
    world = await make_world(sql_app)
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=15)
    _, sub = await world.subscribe(start=start)
    await world.post("change-plan", {"plan_id": "deans_list"})
    early = upgrades(world)[0]
    late = json.loads(json.dumps({**early, "id": "txn_late", "updated_at": world.paddle.tick()}))
    early["billed_at"], late["billed_at"] = (start + timedelta(days=3)).isoformat(), (start + timedelta(days=15)).isoformat()
    await world.send("transaction.completed", early)
    await world.send("transaction.completed", late)
    assert (await world.summary())["helps_remaining"] == 745
    await world.send("adjustment.updated", world.paddle.adjust(early))
    assert (await world.summary())["helps_remaining"] == 525


@pytest.mark.parametrize("quoted_free", [True, False])
async def test_an_out_of_date_quote_never_charges(sql_app, quoted_free):
    world = await make_world(sql_app)
    _, sub = await world.subscribe("deans_list" if quoted_free else "scholar", start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=29))
    if quoted_free:
        await world.post("change-plan", {"plan_id": "scholar"})
    quote = (await world.post("change-plan/preview", {"plan_id": "deans_list"})).json()
    assert quote["upgrade"] is not quoted_free
    change = {"plan_id": "deans_list", "upgrade": quote["upgrade"], "next_payment_at": quote["next_payment_at"]}
    if quoted_free:  # The plan it was free against is taken back while the dialog is open.
        sub.update(current_billing_period={"starts_at": sub["current_billing_period"]["starts_at"], "ends_at": sub["current_billing_period"]["ends_at"]})
        async with world.factory() as session:
            for row in (await session.scalars(select(PaddlePayment))).all():
                row.plan_id = "scholar"
            await session.commit()
        for row in world.paddle.transactions.values():
            row["items"] = [{"price": {"id": "pri_scholar"}, "quantity": 1}]
    else:
        await world.send("transaction.completed", world.paddle.renew(sub))
        await world.send("subscription.updated", sub)
    response = await world.post("change-plan", change)
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "quote_changed") and not upgrades(world)
    fresh = (await world.post("change-plan/preview", {"plan_id": "deans_list"})).json()
    again = {**change, "upgrade": fresh["upgrade"], "next_payment_at": fresh["next_payment_at"]}
    assert (await world.post("change-plan", again)).status_code == 200 and len(upgrades(world)) == 1


async def test_cancel_waits_for_a_retry_that_is_going_through(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=30, minutes=1))
    row = world.paddle.renew(sub, paid=False)
    await world.send("subscription.past_due", sub)
    await world.send("transaction.past_due", row)
    row.update(status="paid", updated_at=world.paddle.tick())
    assert (await world.post("cancel")).json()["detail"]["code"] == "confirming"
    assert not any(path.endswith("/cancel") for path in world.paddle.paths("POST"))


async def test_cancelling_a_plan_paddle_already_ended_is_not_an_error(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe()
    sub.update(status="past_due", updated_at=world.paddle.tick())
    await world.send("subscription.past_due", sub)
    sub.update(status="canceled", canceled_at=world.paddle.tick(), updated_at=world.paddle.tick())
    response = await world.post("cancel")
    assert (response.status_code, response.json()["status"]) == (200, "ended")
