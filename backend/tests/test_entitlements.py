from datetime import datetime, timedelta, timezone

import pytest

from backend.app.models import PaddlePayment, PaddleSubscription
from backend.app.services.entitlements import GRACE, resolve

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def sub(status="active", plan="scholar", key="sub_1", **values):
    return PaddleSubscription(subscription_id=key, user_id="u", plan_id=plan, status=status, **values)


def pay(end, plan="scholar", key="sub_1", **values):
    return PaddlePayment(**{"user_id": "u", "plan_id": plan, "subscription_id": key, "status": "paid", "total": 899, "period_end": end, "access_revoked": False, **values})


@pytest.mark.parametrize("subscriptions,payments,plan", [
    ([], [], "freshman"),
    ([sub()], [], "freshman"),  # An active status alone never opens access.
    ([sub()], [pay(NOW + DAY)], "scholar"),
    ([sub("trialing")], [], "freshman"),
    ([], [pay(NOW + DAY)], "freshman"),
    ([sub()], [pay(NOW + DAY, status="pending")], "freshman"),
    ([sub()], [pay(NOW + DAY, total=0)], "freshman"),
    ([sub()], [pay(NOW + DAY, origin="subscription_payment_method_change")], "freshman"),
    ([sub()], [pay(NOW + DAY, plan="invented")], "freshman"),
    ([sub()], [pay(NOW + DAY, access_revoked=True)], "freshman"),
    # Grace after a late or failed renewal, to the second.
    ([sub()], [pay(NOW)], "scholar"),
    ([sub("past_due")], [pay(NOW - GRACE + timedelta(seconds=1))], "scholar"),
    ([sub("past_due")], [pay(NOW - GRACE)], "freshman"),
    ([sub(scheduled_action="cancel")], [pay(NOW)], "freshman"),
    ([sub(scheduled_action="cancel")], [pay(NOW + DAY)], "scholar"),
    ([sub("canceled", canceled_at=NOW)], [pay(NOW + DAY)], "freshman"),
    ([sub("canceled", canceled_at=NOW + DAY)], [pay(NOW + DAY)], "scholar"),
    ([sub("paused")], [pay(NOW + DAY)], "freshman"),
    # A refunded renewal must not fall back to grace from the month before.
    ([sub()], [pay(NOW - DAY), pay(NOW + 29 * DAY, access_revoked=True)], "freshman"),
    # Downgrade: the dearer plan lasts to the end of its paid period, with no grace above the new plan.
    ([sub(plan="scholar")], [pay(NOW + DAY, plan="deans_list")], "deans_list"),
    ([sub(plan="scholar")], [pay(NOW - DAY, plan="deans_list")], "scholar"),
    ([sub(plan="scholar")], [pay(NOW - DAY, plan="deans_list"), pay(NOW + 29 * DAY)], "scholar"),
    # Upgrade refunded: back to the plan that is still paid for.
    ([sub(plan="deans_list")], [pay(NOW + DAY), pay(NOW + DAY, plan="deans_list", access_revoked=True)], "scholar"),
    # An upgrade only tops up a full payment, so it is worth nothing once that is taken back.
    ([sub(plan="deans_list")], [pay(NOW + DAY, access_revoked=True), pay(NOW + DAY, plan="deans_list", origin="subscription_update")], "freshman"),
    ([sub(plan="deans_list")], [pay(NOW + DAY), pay(NOW + DAY, plan="deans_list", origin="subscription_update")], "deans_list"),
    ([sub("canceled", canceled_at=NOW - DAY), sub(key="sub_2", plan="deans_list")], [pay(NOW + DAY), pay(NOW + DAY, plan="deans_list", key="sub_2")], "deans_list"),
])
def test_access_rule(subscriptions, payments, plan):
    assert resolve(subscriptions, payments, NOW).plan_id == plan


def test_naive_database_times_are_utc():
    assert resolve([sub()], [pay((NOW + DAY).replace(tzinfo=None))], NOW).until == NOW + DAY
