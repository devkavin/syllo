import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from backend.app.config import Settings
from backend.app.models import AIUsageLog, Referral, User
from backend.app.security import TokenService
from backend.app.services.gemini import GenerationResult, estimate_cost_microusd, reserve_cost_microusd
from backend.app.services.google_oauth import GoogleIdentity
from backend.app.api.routes.google_auth import resolve_google_user
from backend.app.services.paddle_billing import verify_signature
from backend.app.services.gemini import GoogleGeminiProvider, EmptyGenerationError
from backend.app.services import gemini


async def person(factory, email, admin=False):
    async with factory() as session:
        user = User(email=email, normalized_email=email, name=email.split("@")[0], referral_code=email.split("@")[0], role="admin" if admin else "user", onboarded=True)
        session.add(user)
        await session.commit()
        return user


def headers(app, user):
    return {"Authorization": "Bearer " + TokenService(app.state.settings).issue_pair(user.user_id).access_token}


def enable(app):
    settings = app.state.settings
    settings.billing_provider = "paddle"
    settings.billing_enabled = False
    settings.paddle_sandbox_enabled = True
    settings.paddle_api_key = SecretStr("pdl_sdbx_apikey_test")
    settings.paddle_webhook_secret = SecretStr("test-secret")
    settings.paddle_client_token = "test_client"
    settings.paddle_price_scholar = "pri_scholar"
    settings.paddle_price_deans_list = "pri_deans"
    settings.paddle_intro_discount_id = "dsc_intro"


def signed(event):
    raw = json.dumps(event).encode()
    ts = str(int(time.time()))
    digest = hmac.new(b"test-secret", ts.encode() + b":" + raw, hashlib.sha256).hexdigest()
    return raw, {"Paddle-Signature": f"ts={ts};h1={digest}", "Content-Type": "application/json"}


def test_signature_raw_body_and_expiration():
    event = {"x": "é"}
    raw, values = signed(event)
    assert verify_signature(raw, values["Paddle-Signature"], "test-secret")
    assert not verify_signature(raw + b" ", values["Paddle-Signature"], "test-secret")
    assert not verify_signature(raw, values["Paddle-Signature"], "wrong")
    assert not verify_signature(raw, values["Paddle-Signature"], "test-secret", now=time.time() + 60)
    assert not verify_signature(raw, "ts=oops;h1=no", "test-secret")


def test_cost_includes_thinking_and_reserves_unicode():
    ordinary = GenerationResult("ok", "gemini-3.1-flash-lite", 100, 100)
    thinking = GenerationResult("ok", "gemini-3.1-flash-lite", 100, 100, thinking_tokens=100)
    assert estimate_cost_microusd(thinking) == 325
    assert estimate_cost_microusd(thinking) > estimate_cost_microusd(ordinary)
    assert reserve_cost_microusd(model=ordinary.model, prompt="界" * 100, system="", max_tokens=100) == 225


def test_dated_price_increase_and_conservative_cached_input(monkeypatch):
    result = GenerationResult("ok", "gemini-3.8-flash", 100, 100)
    monkeypatch.setattr(gemini, "datetime", SimpleNamespace(now=lambda *_: datetime(2026, 10, 5, tzinfo=timezone.utc)))
    assert estimate_cost_microusd(result) == 450
    monkeypatch.setattr(gemini, "datetime", SimpleNamespace(now=lambda *_: datetime(2027, 1, 1, tzinfo=timezone.utc)))
    assert estimate_cost_microusd(result) == 900
    assert estimate_cost_microusd(GenerationResult("ok", "gemini-3.1-flash-lite", 100, cached_input_tokens=100)) == 25


def test_sandbox_rejects_live_keys_and_public_enable():
    with pytest.raises(ValidationError, match="Public Paddle"):
        Settings(billing_enabled=True, _env_file=None)
    with pytest.raises(ValidationError, match="sandbox credentials"):
        Settings(paddle_sandbox_enabled=True, paddle_api_key="pdl_live_apikey_x", paddle_client_token="live_x", paddle_webhook_secret="x", paddle_price_scholar="x", paddle_price_deans_list="y", paddle_intro_discount_id="z", _env_file=None)


@pytest.mark.asyncio
async def test_circle_privacy_permissions_rotation_and_no_rewards(sql_app):
    app, factory = sql_app
    owner = await person(factory, "owner@example.com")
    friend = await person(factory, "friend@example.com")
    stranger = await person(factory, "stranger@example.com")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        create = await client.post("/api/circles", headers=headers(app, owner), json={"title": "Physics friends"})
        assert create.status_code == 201
        cid = create.json()["id"]
        result = (await client.get(f"/api/circles/{cid}", headers=headers(app, owner))).json()
        token = result["invite_url"].split("/join/")[1].split("?")[0]
        assert result["members"][0]["weekly_minutes"] is None
        assert (await client.get(f"/api/circles/{cid}", headers=headers(app, stranger))).status_code == 404
        preview = (await client.get(f"/api/circles/invite/{token}")).json()
        assert set(preview) == {"name", "referral_code"}
        for _ in range(2):
            assert (await client.post(f"/api/circles/invite/{token}/join", headers=headers(app, friend))).status_code == 200
        goal = (await client.post(f"/api/circles/{cid}/goals", headers=headers(app, owner), json={"title": "Read chapter 2"})).json()["id"]
        assert (await client.patch(f"/api/circles/{cid}/goals/{goal}", headers=headers(app, friend), json={"completed": True})).status_code == 404
        assert (await client.patch(f"/api/circles/{cid}/privacy", headers=headers(app, friend), json={"share_weekly_time": True})).status_code == 200
        result = (await client.get(f"/api/circles/{cid}", headers=headers(app, owner))).json()
        assert len(result["members"]) == 2
        assert next(m for m in result["members"] if m["id"] == friend.user_id)["weekly_minutes"] == 0
        assert (await client.post(f"/api/circles/{cid}/rotate-invite", headers=headers(app, friend))).status_code == 403
        assert (await client.post(f"/api/circles/{cid}/rotate-invite", headers=headers(app, owner))).status_code == 200
        assert (await client.get(f"/api/circles/invite/{token}")).status_code == 404
        assert (await client.delete(f"/api/circles/{cid}/members/{friend.user_id}", headers=headers(app, friend))).status_code == 204
        assert (await client.get(f"/api/circles/{cid}", headers=headers(app, friend))).status_code == 404
        assert (await client.post(f"/api/circles/{cid}/goals", headers=headers(app, friend), json={"title": "Should not survive removal"})).status_code == 404
    async with factory() as session:
        assert (await session.scalars(select(Referral))).all() == []


@pytest.mark.asyncio
async def test_google_new_signup_reward_is_not_repeatable(sql_app):
    app, factory = sql_app
    owner = await person(factory, "owner@example.com")
    identity = GoogleIdentity(subject="google-friend", email="google@example.com", name="Friend", picture=None)
    async with factory() as session:
        user = await resolve_google_user(session, identity, 10, app.state.settings, owner.referral_code)
        assert user.ai_credits_remaining == 20
        user = await resolve_google_user(session, identity, 10, app.state.settings, owner.referral_code)
        assert user.ai_credits_remaining == 20
        assert len((await session.scalars(select(Referral))).all()) == 1


@pytest.mark.asyncio
async def test_provider_reports_thinking_and_rejects_truncated_answer():
    response = SimpleNamespace(text="An unfinished explanation", usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=40, thoughts_token_count=200, cached_content_token_count=10, total_token_count=340), candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")])
    class Models:
        async def generate_content(self, **kwargs):
            return response
    provider = GoogleGeminiProvider(api_key="unused", client=SimpleNamespace(aio=SimpleNamespace(models=Models())))
    with pytest.raises(EmptyGenerationError) as raised:
        await provider.generate(model="gemini-3.1-flash-lite", prompt="explain", system="short")
    result = raised.value.result
    assert (result.thinking_tokens, result.cached_input_tokens, result.total_tokens) == (200, 10, 340)
    assert estimate_cost_microusd(result) == 385


@pytest.mark.asyncio
async def test_truncated_request_refunds_help_but_keeps_billed_cost(sql_app):
    app, factory = sql_app
    user = await person(factory, "student@example.com")
    class Provider:
        async def generate(self, **kwargs):
            raise EmptyGenerationError("truncated", GenerationResult("partial", kwargs["model"], 100, 40, thinking_tokens=200, total_tokens=340, finish_reason="MAX_TOKENS"))
    app.state.gemini_service = Provider()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/api/ai/chat", headers=headers(app, user), json={"message": "Explain limits"})
        assert response.status_code == 502
    async with factory() as session:
        log = await session.scalar(select(AIUsageLog))
        assert log.credits == 0 and log.ok is False
        assert log.thinking_tokens == 200
        assert log.estimated_cost_microusd == 385
        assert (await session.get(User, user.user_id)).ai_credits_remaining == 10
