"""Sandbox-only Paddle adapter. Secrets and price selection stay on the server."""
import hashlib
import hmac
import logging
import time
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException

API_URL = "https://sandbox-api.paddle.com"
# Allows for clock drift and slow delivery. Replays inside it are caught by event ID.
SIGNATURE_TOLERANCE_SECONDS = 30
log = logging.getLogger(__name__)


class PaddleError(HTTPException):
    """A failed Paddle call. `code` is Paddle's own reason; never shown to students."""

    def __init__(self, status: int | None = None, code: str = "") -> None:
        super().__init__(502, {"code": "paddle_unavailable", "message": "We couldn't reach Paddle, our payment partner. Please try again in a moment."})
        self.status = status
        self.code = code

    @property
    def refused(self) -> bool:
        """Paddle definitely did not act. Timeouts and 5xx leave that unknown."""
        return self.status is not None and 400 <= self.status < 500


def verify_signature(raw: bytes, signature: str, secret: str, now: float | None = None) -> bool:
    parts = {}
    for item in signature.split(";"):
        key, _, value = item.strip().partition("=")
        parts.setdefault(key, []).append(value)
    try:
        timestamp = parts["ts"][0]
        if len(parts["ts"]) != 1 or abs((now if now is not None else time.time()) - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
            return False
        expected = hmac.new(secret.encode(), timestamp.encode() + b":" + raw, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, value) for value in parts.get("h1", []))
    except (KeyError, ValueError, TypeError):
        return False


class PaddleBillingService:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client

    async def call(self, method: str, path: str, body=None, timeout: float = 10):
        if not self.settings.paddle_sandbox_enabled:
            raise HTTPException(503, "Sandbox billing is not configured")
        headers = {"Authorization": f"Bearer {self.settings.paddle_api_key.get_secret_value()}"}
        try:
            if self.client:
                response = await self.client.request(method, API_URL + path, json=body, headers=headers, timeout=timeout)
            else:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    response = await client.request(method, API_URL + path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            log.warning("Paddle %s %s did not complete: %s", method, path.split("?")[0], type(exc).__name__)
            raise PaddleError() from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.is_success and isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        error = payload.get("error") if isinstance(payload, dict) else None
        code = str((error or {}).get("code") or "")
        log.warning("Paddle %s %s failed: %s %s", method, path.split("?")[0], response.status_code, code)
        raise PaddleError(None if response.is_success else response.status_code, code)

    def prices(self) -> dict[str, str | None]:
        return {"scholar": self.settings.paddle_price_scholar, "deans_list": self.settings.paddle_price_deans_list}

    def price_id(self, plan_id):
        value = self.prices().get(plan_id)
        if not value:
            raise HTTPException(400, "Plan is not available for checkout")
        return value

    def plan_for_price(self, price_id) -> str | None:
        return next((plan for plan, price in self.prices().items() if price and price == price_id), None)

    async def customer_for(self, user) -> str | None:
        """A Paddle customer that is certainly this user's, or None.

        Sign-up doesn't prove an email address, so an existing Paddle customer with
        the same email is only reused if Syllo created it for this very user.
        Otherwise someone could register a stranger's address and see their invoices.
        """
        try:
            created = await self.call("POST", "/customers", {"email": user.email, "name": user.name, "custom_data": {"syllo_user_id": user.user_id}})
            return created.get("id")
        except PaddleError as exc:
            if not exc.refused:
                raise
            if exc.code != "customer_already_exists":
                return None
        try:
            found = await self.call("GET", "/customers?" + urlencode({"email": user.email}))
        except PaddleError:
            return None
        return next((item.get("id") for item in found if (item.get("custom_data") or {}).get("syllo_user_id") == user.user_id), None)

    async def validate_catalog(self, plan, intro: bool):
        price = await self.call("GET", f"/prices/{self.price_id(plan.plan_id)}")
        if (price.get("status") != "active" or price.get("unit_price") != {"amount": str(plan.price_cents), "currency_code": "USD"}
                or price.get("billing_cycle") != {"interval": "month", "frequency": 1} or price.get("trial_period") is not None):
            raise HTTPException(503, "The sandbox price does not match the advertised plan")
        if intro:
            discount = await self.call("GET", f"/discounts/{self.settings.paddle_intro_discount_id}")
            restrict = set(discount.get("restrict_to") or [])
            if (discount.get("status") != "active" or discount.get("type") != "flat" or discount.get("amount") != "200"
                    or discount.get("currency_code") != "USD" or not discount.get("recur")
                    or discount.get("maximum_recurring_intervals") != 3
                    or self.price_id(plan.plan_id) not in restrict):
                raise HTTPException(503, "The sandbox introductory discount is not configured correctly")

    async def create_transaction(self, user, plan, reference, customer_id=None, intro=True):
        await self.validate_catalog(plan, intro)
        # No checkout.url: Paddle refuses domains it hasn't approved, such as localhost.
        # Syllo opens its own /checkout, and Paddle's emails use the default payment link.
        body = {"items": [{"price_id": self.price_id(plan.plan_id), "quantity": 1}],
                "collection_mode": "automatic", "custom_data": {"syllo_reference": reference}}
        if customer_id:
            body["customer_id"] = customer_id
        if intro:
            body["discount_id"] = self.settings.paddle_intro_discount_id
        return await self.call("POST", "/transactions", body)
