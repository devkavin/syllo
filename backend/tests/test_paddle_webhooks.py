import json
import time
from datetime import datetime, timedelta, timezone
from itertools import permutations

import pytest
from sqlalchemy import func, select

from backend.app.models import AIUsageLog, PaddleEvent, PaddlePayment, PaddleSubscription, User
from backend.app.services.credits import CreditService
from backend.tests.paddle_fake import make_world
from backend.tests.test_student_launch import signed

pytestmark = pytest.mark.asyncio


async def outcome(world, event_id):
    async with world.factory() as session:
        row = await session.get(PaddleEvent, event_id)
        return row and row.outcome


async def test_payment_unlocks_only_after_a_verified_webhook(sql_app):
    world = await make_world(sql_app)
    transaction = await world.checkout()
    row, sub = world.paddle.pay(transaction)
    assert await world.plan() == "freshman"
    await world.send("subscription.created", sub)
    await world.send("subscription.activated", sub)
    assert await world.plan() == "freshman"
    await world.send("transaction.completed", row)
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["status"], summary["helps_remaining"]) == ("scholar", "active", 250)
    assert summary["payments"][0]["amount"] == 699 and summary["payments"][0]["status"] == "paid"


async def test_wrong_signatures_and_malformed_bodies(sql_app):
    world = await make_world(sql_app)
    row, _ = world.paddle.pay(await world.checkout())
    event = {"event_id": "evt_x", "event_type": "transaction.completed", "occurred_at": row["updated_at"], "data": row}
    raw, good = signed(event)
    old = good["Paddle-Signature"].replace(good["Paddle-Signature"][3:13], str(int(time.time()) - 3600))
    for body, header in ((raw, {}), (raw + b" ", good), (raw, {"Paddle-Signature": "ts=1;h1=abc"}), (raw, {"Paddle-Signature": old}),
                         (raw.replace(b"pri_scholar", b"pri_deans"), good)):
        assert (await world.client.post("/api/webhooks/paddle", content=body, headers=header)).status_code == 400
    for bad in ([], {}, {**event, "data": []}, {**event, "occurred_at": "soon"}, {**event, "event_id": 5}, {**event, "event_id": "e" * 65}):
        body, header = signed(bad)
        assert (await world.client.post("/api/webhooks/paddle", content=body, headers=header)).status_code == 400
    assert await world.plan() == "freshman"
    async with world.factory() as session:
        assert await session.scalar(select(func.count()).select_from(PaddleEvent)) == 0


async def test_webhook_closed_when_sandbox_is_off(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    world.app.state.settings.paddle_sandbox_enabled = False
    await world.send("transaction.completed", row, expect=503)
    assert await world.plan() == "freshman"  # Test payments stop counting too.


async def test_repeated_events_change_nothing(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    async with world.factory() as session:
        await CreditService(session, world.app.state.settings).consume(world.user.user_id)
        session.add(AIUsageLog(user_id=world.user.user_id, feature="chat", ok=True, credits=1))
        await session.commit()
    for _ in range(3):
        await world.send("transaction.completed", row, event_id="evt_same")
    await world.send("transaction.completed", row, event_id="evt_resent_with_new_id")
    summary = await world.summary()
    assert summary["helps_remaining"] == 249 and len(summary["payments"]) == 1


@pytest.mark.parametrize("order", list(permutations(range(4))))
async def test_first_purchase_in_any_order(sql_app, order):
    world = await make_world(sql_app)
    transaction = await world.checkout()
    ready = json.loads(json.dumps(world.paddle.transactions[transaction]))
    row, sub = world.paddle.pay(transaction)
    created = json.loads(json.dumps(sub))
    sub["updated_at"] = world.paddle.tick()
    events = [("transaction.updated", ready), ("transaction.completed", row), ("subscription.created", created), ("subscription.updated", sub)]
    for index in order:
        await world.send(*events[index])
    assert await world.plan() == "scholar"
    async with world.factory() as session:
        assert await session.scalar(select(func.count()).select_from(PaddleSubscription)) == 1
        assert await session.scalar(select(func.count()).select_from(PaddlePayment)) == 1


async def test_renewal_extends_access_and_adds_a_payment(sql_app):
    world = await make_world(sql_app)
    start = datetime.now(timezone.utc) - timedelta(days=31)
    first, sub = await world.subscribe(start=start)
    assert (await world.summary())["in_grace"] is True
    renewal = world.paddle.renew(sub)
    assert renewal["custom_data"] == first["custom_data"]  # Paddle copies our reference.
    await world.send("subscription.updated", sub)
    assert (await world.summary())["in_grace"] is True  # A new period isn't proof of payment.
    await world.send("transaction.completed", renewal)
    summary = await world.summary()
    assert summary["in_grace"] is False and len(summary["payments"]) == 2
    assert summary["access_until"][:10] == sub["current_billing_period"]["ends_at"][:10]


async def test_failed_renewal_then_recovery(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe(start=datetime.now(timezone.utc) - timedelta(days=31))
    failed = world.paddle.renew(sub, paid=False)
    await world.send("transaction.past_due", failed)
    await world.send("subscription.past_due", sub)
    summary = await world.summary()
    assert (summary["status"], summary["plan"]["id"], summary["in_grace"]) == ("payment_problem", "scholar", True)
    assert summary["payments"][0]["status"] == "failed"
    async with world.factory() as session:  # Grace runs out.
        for row in (await session.scalars(select(PaddlePayment).where(PaddlePayment.status == "paid"))).all():
            row.period_end -= timedelta(days=5)
        await session.commit()
    summary = await world.summary()
    assert (summary["status"], summary["plan"]["id"]) == ("payment_problem", "freshman")
    world.paddle.complete(failed, sub)
    sub.update(status="active", updated_at=world.paddle.tick())
    await world.send("subscription.updated", sub)
    await world.send("transaction.completed", failed)
    summary = await world.summary()
    assert (summary["status"], summary["plan"]["id"], summary["payments"][0]["status"]) == ("active", "scholar", "paid")


async def test_cancellation_is_final_whatever_arrives_later(sql_app):
    world = await make_world(sql_app)
    row, sub = world.paddle.pay(await world.checkout())
    active = json.loads(json.dumps(sub))
    sub.update(status="canceled", canceled_at=world.paddle.tick(), updated_at=world.paddle.tick())
    await world.send("subscription.canceled", sub)
    await world.send("transaction.completed", row)
    await world.send("subscription.created", active)
    active["updated_at"] = "2099-01-01T00:00:00Z"
    await world.send("subscription.updated", active)
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["status"]) == ("freshman", "ended")


async def test_paused_then_resumed(sql_app):
    world = await make_world(sql_app)
    _, sub = await world.subscribe()
    sub.update(status="paused", updated_at=world.paddle.tick())
    await world.send("subscription.paused", sub)
    assert await world.plan() == "freshman"
    sub.update(status="active", updated_at=world.paddle.tick())
    await world.send("subscription.resumed", sub)
    assert await world.plan() == "scholar"


@pytest.mark.parametrize("changes,plan,label", [
    ({}, "freshman", "refunded"),
    ({"action": "chargeback"}, "freshman", "refunded"),
    ({"kind": "partial", "amount": 100}, "scholar", "partly_refunded"),
    ({"kind": "partial", "amount": 699}, "freshman", "refunded"),
    ({"status": "pending_approval"}, "scholar", "paid"),
    ({"status": "rejected"}, "scholar", "paid"),
    ({"action": "credit"}, "scholar", "paid"),
    ({"action": "chargeback_warning"}, "scholar", "paid"),
])
@pytest.mark.parametrize("refund_first", [False, True])
async def test_refunds_and_chargebacks(sql_app, changes, plan, label, refund_first):
    world = await make_world(sql_app)
    row, sub = world.paddle.pay(await world.checkout())
    refund = world.paddle.adjust(row, **changes)
    events = [("transaction.completed", row), ("adjustment.created", refund)]
    for event in reversed(events) if refund_first else events:
        await world.send(*event)
    await world.send("adjustment.updated", refund)  # Repeats never add up twice.
    summary = await world.summary()
    assert (summary["plan"]["id"], summary["payments"][0]["status"]) == (plan, label)
    assert summary["refunded_but_renewing"] is (plan == "freshman")


async def test_refund_approved_later_and_chargeback_reversed(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    refund = world.paddle.adjust(row, status="pending_approval")
    await world.send("adjustment.created", refund)
    assert await world.plan() == "scholar"
    pending = json.loads(json.dumps(refund))
    refund.update(status="approved", updated_at=world.paddle.tick())
    await world.send("adjustment.updated", refund)
    await world.send("adjustment.created", pending)
    assert await world.plan() == "freshman"
    refund.update(status="reversed", updated_at=world.paddle.tick())
    await world.send("adjustment.updated", refund)
    assert await world.plan() == "scholar"
    await world.send("adjustment.created", world.paddle.adjust(row, action="chargeback"))
    assert await world.plan() == "freshman"
    await world.send("adjustment.created", world.paddle.adjust(row, action="chargeback_reverse"))
    assert await world.plan() == "scholar"


async def test_genuine_but_unusable_events_grant_nothing_and_are_recorded(sql_app):
    world = await make_world(sql_app)
    row, sub = world.paddle.pay(await world.checkout())
    await world.send("transaction.completed", {**row, "items": [{"price": {"id": "pri_other"}, "quantity": 1}]}, event_id="evt_price")
    await world.send("transaction.completed", {**row, "id": "txn_stranger", "custom_data": None, "subscription_id": "sub_stranger"}, event_id="evt_stranger")
    await world.send("transaction.completed", {**row, "billing_period": None, "subscription_id": None}, event_id="evt_no_period")
    await world.send("subscription.updated", {**sub, "status": "mystery"}, event_id="evt_status")
    await world.send("customer.created", {"id": "ctm_1"}, event_id="evt_customer")
    assert [await outcome(world, key) for key in ("evt_price", "evt_stranger", "evt_no_period", "evt_status", "evt_customer")] == ["rejected", "ignored", "rejected", "rejected", "ignored"]
    assert await world.plan() == "freshman"


async def test_odd_field_types_never_crash_the_webhook(sql_app):
    world = await make_world(sql_app)
    row, sub = await world.subscribe()
    for junk in (None, [], "x", 7, {"a": []}):
        for kind, data in (("transaction.updated", row), ("subscription.updated", sub), ("adjustment.created", world.paddle.adjust(row, status="rejected"))):
            for field in ("items", "custom_data", "details", "billing_period", "current_billing_period", "scheduled_change", "payments", "totals", "updated_at", "subscription_id"):
                await world.send(kind, {**data, field: junk}, occurred=data["updated_at"])
    assert await world.plan() == "scholar"


async def test_one_students_event_cannot_touch_another(sql_app):
    from backend.tests.test_student_launch import person
    world = await make_world(sql_app)
    row, sub = await world.subscribe()
    other = await person(world.factory, "other@example.com")
    await world.send("transaction.completed", {**row, "custom_data": {"user_id": other.user_id, "syllo_reference": "nope"}})
    assert (await world.summary(other))["plan"]["id"] == "freshman"
    async with world.factory() as session:
        assert (await session.get(User, other.user_id)).plan_id == "freshman"
        assert (await session.get(PaddleSubscription, sub["id"])).user_id == world.user.user_id


async def test_refund_after_a_won_dispute_still_ends_access(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    dispute = world.paddle.adjust(row, action="chargeback")
    await world.send("adjustment.created", dispute)
    dispute.update(status="reversed", updated_at=world.paddle.tick())
    await world.send("adjustment.updated", dispute)
    await world.send("adjustment.created", world.paddle.adjust(row, action="chargeback_reverse"))
    assert await world.plan() == "scholar"
    await world.send("adjustment.created", world.paddle.adjust(row))
    assert await world.plan() == "freshman"


@pytest.mark.parametrize("change", [{"status": ["active"]}, {"status": {}}, {"updated_at": "0001-01-01T00:00:00+05:00"}])
async def test_odd_signed_data_never_breaks_the_webhook(sql_app, change):
    world = await make_world(sql_app)
    row, sub = await world.subscribe()
    for kind, data in (("subscription.updated", sub), ("transaction.updated", row)):
        await world.send(kind, {**data, **change}, occurred=world.paddle.tick())
    assert await world.plan() == "scholar"


async def test_text_that_cannot_be_stored_is_refused(sql_app):
    world = await make_world(sql_app)
    row, _ = await world.subscribe()
    await world.send("transaction.updated", {**row, "invoice_number": "\ud800"}, expect=400)
