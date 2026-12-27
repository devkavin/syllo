"""An offline stand-in for Paddle's sandbox API, holding just enough state."""
import json
from datetime import datetime, timedelta, timezone

import httpx

from backend.app.services.paddle_billing import PaddleBillingService
from backend.tests.test_student_launch import enable, headers, person, signed

PRICES = {"pri_scholar": 899, "pri_deans": 1399}
START = datetime.now(timezone.utc).replace(microsecond=0)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


class FakePaddle:
    def __init__(self):
        self.transactions, self.subscriptions, self.customers, self.adjustments = {}, {}, {}, {}
        self.calls, self.failures, self.count, self.clock = [], {}, 0, START

    def tick(self):
        self.clock += timedelta(milliseconds=10)
        return stamp(self.clock)

    def new_id(self, prefix):
        self.count += 1
        return f"{prefix}_{self.count:04d}"

    def paths(self, method):
        return [path for verb, path, _ in self.calls if verb == method]

    def respond(self, request):
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else None
        self.calls.append((method, path, body))
        for (verb, part), failure in list(self.failures.items()):
            if verb == method and part in path:
                if isinstance(failure, Exception):
                    raise failure
                status, code = failure
                return httpx.Response(status, json={"error": {"code": code}})
        data = self.route(method, path, body, request.url.params)
        return httpx.Response(200, json={"data": data}) if data is not None else httpx.Response(404, json={"error": {"code": "not_found"}})

    def route(self, method, path, body, params):
        parts = path.strip("/").split("/")
        kind, key, action = parts[0], parts[1] if len(parts) > 1 else None, parts[2] if len(parts) > 2 else None
        if kind == "prices":
            return {"status": "active", "unit_price": {"amount": str(PRICES[key]), "currency_code": "USD"}, "billing_cycle": {"interval": "month", "frequency": 1}, "trial_period": None}
        if kind == "discounts":
            return {"status": "active", "type": "flat", "amount": "200", "currency_code": "USD", "recur": True, "maximum_recurring_intervals": 3, "restrict_to": list(PRICES)}
        if kind == "customers" and action == "portal-sessions":
            subs = [{"id": sub, "update_subscription_payment_method": f"https://portal.test/{sub}/card"} for sub in body.get("subscription_ids", [])]
            return {"urls": {"general": {"overview": "https://portal.test/overview"}, "subscriptions": subs}}
        if kind == "customers" and method == "POST":
            customer = self.new_id("ctm")
            self.customers[customer] = {"id": customer, **body}
            return self.customers[customer]
        if kind == "customers":
            return [row for row in self.customers.values() if row["email"] == params["email"]]
        if kind == "adjustments":
            return [row for row in self.adjustments.values() if row["subscription_id"] == params["subscription_id"]]
        if kind == "transactions" and key is None and method == "POST":
            assert not body.get("checkout"), "Paddle refuses a checkout.url on a domain it has not approved"
            return self.new_transaction(body["items"][0]["price_id"], "api", body.get("customer_id"), body["custom_data"], discount=bool(body.get("discount_id")))
        if kind == "transactions" and key is None:
            return [row for row in self.transactions.values() if row["subscription_id"] == params["subscription_id"]][::-1]  # Newest first.
        if kind == "transactions" and key not in self.transactions:
            return None
        if kind == "transactions" and action == "invoice":
            return {"url": f"https://invoice.test/{key}.pdf"}
        if kind == "transactions":
            if method == "PATCH":
                self.transactions[key].update(body, updated_at=self.tick())
            return self.transactions[key]
        if kind == "subscriptions" and key in self.subscriptions:
            return self.subscription_route(method, self.subscriptions[key], action, body)
        return None

    def subscription_route(self, method, sub, action, body):
        if action == "update-payment-method-transaction" and sub["status"] == "past_due":
            return next(row for row in reversed(self.transactions.values()) if row["subscription_id"] == sub["id"] and row["status"] == "past_due")
        if action == "update-payment-method-transaction":
            return self.new_transaction(sub["items"][0]["price"]["id"], "subscription_payment_method_change", sub["customer_id"], sub["custom_data"], sub["id"], amount=0)
        if action == "preview":
            price = PRICES[body["items"][0]["price_id"]]
            twice = body["proration_billing_mode"] == "full_next_billing_period"  # Adds the change to the usual renewal.
            return {**sub, "immediate_transaction": {"details": {"totals": {"grand_total": "300"}}} if body["proration_billing_mode"] == "prorated_immediately" else None,
                    "next_transaction": {"details": {"totals": {"grand_total": str(price * (2 if twice else 1))}}},
                    "recurring_transaction_details": {"totals": {"grand_total": str(price)}}}
        if action == "cancel" and body["effective_from"] == "immediately":
            sub.update(status="canceled", canceled_at=self.tick(), scheduled_change=None, next_billed_at=None)
        elif action == "cancel":
            sub.update(scheduled_change={"action": "cancel", "effective_at": sub["current_billing_period"]["ends_at"]}, next_billed_at=None)
        elif method == "PATCH" and "scheduled_change" in body:
            sub.update(scheduled_change=None, next_billed_at=sub["current_billing_period"]["ends_at"])
        elif method == "PATCH":
            old = sub["items"][0]["price"]["id"]
            sub["items"] = [{"price": {"id": body["items"][0]["price_id"]}, "quantity": 1}]
            if body["proration_billing_mode"] == "prorated_immediately":
                row = self.new_transaction(body["items"][0]["price_id"], "subscription_update", sub["customer_id"], sub["custom_data"], sub["id"], amount=300)
                row["items"].append({"price": {"id": old}, "quantity": 1})
                self.complete(row, sub)
        if method != "GET":
            sub["updated_at"] = self.tick()
        return sub

    def new_transaction(self, price, origin, customer, custom, subscription=None, amount=None, discount=False):
        amount = PRICES[price] - (200 if discount else 0) if amount is None else amount
        row = {"id": self.new_id("txn"), "status": "ready", "origin": origin, "customer_id": customer, "subscription_id": subscription, "custom_data": custom,
               "currency_code": "USD", "items": [{"price": {"id": price}, "quantity": 1}], "billing_period": None, "invoice_number": None, "payments": [],
               "details": {"totals": {"tax": "0", "total": str(amount), "grand_total": str(amount)}}, "updated_at": self.tick()}
        self.transactions[row["id"]] = row
        return row

    def complete(self, row, sub):
        row.update(status="completed", subscription_id=sub["id"], customer_id=sub["customer_id"], billing_period=dict(sub["current_billing_period"]),
                   invoice_number=f"INV-{row['id']}", billed_at=stamp(self.clock), updated_at=self.tick())
        return row

    # What the student or Paddle does outside Syllo.
    def pay(self, transaction_id, start=None):
        """The student pays an open checkout. Returns (transaction, subscription)."""
        row, start = self.transactions[transaction_id], start or datetime.now(timezone.utc).replace(microsecond=0)
        sub = {"id": self.new_id("sub"), "status": "active", "customer_id": row["customer_id"] or self.new_id("ctm"), "custom_data": row["custom_data"], "currency_code": "USD",
               "items": [{"price": row["items"][0]["price"], "quantity": 1}], "current_billing_period": {"starts_at": stamp(start), "ends_at": stamp(start + timedelta(days=30))},
               "next_billed_at": stamp(start + timedelta(days=30)), "scheduled_change": None, "canceled_at": None, "updated_at": self.tick()}
        self.subscriptions[sub["id"]] = sub
        return self.complete(row, sub), sub

    def renew(self, sub, paid=True):
        """Paddle opens the next period first, then takes (or fails to take) the payment."""
        end = datetime.fromisoformat(sub["current_billing_period"]["ends_at"].replace("Z", "+00:00"))
        sub.update(current_billing_period={"starts_at": stamp(end), "ends_at": stamp(end + timedelta(days=30))}, next_billed_at=stamp(end + timedelta(days=30)), updated_at=self.tick())
        row = self.new_transaction(sub["items"][0]["price"]["id"], "subscription_recurring", sub["customer_id"], sub["custom_data"], sub["id"])
        if paid:
            return self.complete(row, sub)
        sub.update(status="past_due", updated_at=self.tick())
        row.update(status="past_due", billing_period=dict(sub["current_billing_period"]), updated_at=self.tick(),
                   payments=[{"status": "error", "error_code": "declined", "created_at": stamp(self.clock)}])
        return row

    def adjust(self, row, action="refund", status="approved", kind="full", amount=None):
        item = {"id": self.new_id("adj"), "transaction_id": row["id"], "subscription_id": row["subscription_id"], "customer_id": row["customer_id"], "action": action, "status": status,
                "type": kind, "currency_code": "USD", "totals": {"total": str(amount if amount is not None else row["details"]["totals"]["grand_total"])}, "updated_at": self.tick()}
        self.adjustments[item["id"]] = item
        return item


class World:
    """A student, their browser and Paddle."""

    def __init__(self, app, factory, paddle, client, user):
        self.app, self.factory, self.paddle, self.client, self.user = app, factory, paddle, client, user
        self.events = 0

    async def send(self, kind, data, event_id=None, expect=200, occurred=None):
        self.events += 1
        event = {"event_id": event_id or f"evt_{self.events:04d}", "event_type": kind, "occurred_at": occurred or data.get("updated_at") or stamp(datetime.now(timezone.utc)), "data": json.loads(json.dumps(data))}
        raw, values = signed(event)
        response = await self.client.post("/api/webhooks/paddle", content=raw, headers=values)
        assert response.status_code == expect, response.text
        return response

    async def post(self, path, body=None, user=None):
        return await self.client.post(f"/api/billing/{path}", json=body or {}, headers=headers(self.app, user or self.user))

    async def get(self, path, user=None):
        return await self.client.get(f"/api/billing/{path}", headers=headers(self.app, user or self.user))

    async def summary(self, user=None):
        response = await self.get("summary", user)
        assert response.status_code == 200, response.text
        return response.json()

    async def plan(self):
        return (await self.summary())["plan"]["id"]

    async def checkout(self, plan="scholar"):
        response = await self.post("checkout", {"plan_id": plan})
        assert response.status_code == 200, response.text
        return response.json()["session_id"]

    async def subscribe(self, plan="scholar", start=None):
        row, sub = self.paddle.pay(await self.checkout(plan), start)
        await self.send("subscription.created", sub)
        await self.send("transaction.completed", row)
        return row, sub


async def make_world(sql_app, email="student@example.com"):
    app, factory = sql_app
    enable(app)
    paddle = FakePaddle()
    app.state.paddle_service = PaddleBillingService(app.state.settings, client=httpx.AsyncClient(transport=httpx.MockTransport(paddle.respond)))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    return World(app, factory, paddle, client, await person(factory, email))
