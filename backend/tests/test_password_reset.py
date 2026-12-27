import re

import httpx
import pytest
from sqlalchemy import select

from backend.app.api.routes import password_reset
from backend.app.config import Settings
from backend.app.models import User
from backend.app.services import mailer

pytestmark = pytest.mark.asyncio
ACCOUNT = {"email": "student@example.com", "password": "first-password", "name": "Student"}
MAIL = {"smtp_host": "smtp.example", "smtp_username": "u", "smtp_password": "p", "mail_from": "Syllo <hi@example.com>"}


def browser(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.fixture
def mailed(sql_app, test_settings_values, monkeypatch):
    app, factory = sql_app
    app.state.settings = Settings(**test_settings_values, **MAIL, _env_file=None)
    sent = []
    monkeypatch.setattr(password_reset, "send_email", lambda settings, to, subject, text: sent.append((to, text)))
    return app, factory, sent


def token_in(message):
    return re.search(r"http://testserver/reset-password#(\S+)", message[1])[1]


async def test_reset_changes_the_password_once_and_ends_other_sign_ins(mailed):
    app, _, sent = mailed
    old_device, fresh = browser(app), browser(app)
    await old_device.post("/api/auth/register", json=ACCOUNT)
    for _ in range(2):
        assert (await fresh.post("/api/auth/password/forgot", json={"email": "Student@Example.com"})).json() == {"ok": True}
    assert [to for to, _ in sent] == [ACCOUNT["email"]] * 2
    body = {"token": token_in(sent[0]), "password": "second-password"}
    assert (await fresh.post("/api/auth/password/reset", json=body)).status_code == 200
    assert (await fresh.get("/api/auth/me")).status_code == 200
    assert (await old_device.get("/api/auth/me")).status_code == 401
    assert (await fresh.post("/api/auth/password/reset", json=body)).status_code == 400
    assert (await fresh.post("/api/auth/password/reset", json={**body, "token": token_in(sent[1])})).status_code == 400
    assert (await fresh.post("/api/auth/login", json=ACCOUNT)).status_code == 401
    assert (await fresh.post("/api/auth/login", json={**ACCOUNT, "password": "second-password"})).status_code == 200


async def test_a_google_account_can_add_a_password_and_keep_google(mailed):
    app, factory, sent = mailed
    client = browser(app)
    await client.post("/api/auth/register", json=ACCOUNT)
    async with factory() as session:
        user = await session.scalar(select(User))
        user.google_sub, user.password_hash, user.auth_provider = "google-1", None, "google"
        await session.commit()
    await client.post("/api/auth/password/forgot", json={"email": ACCOUNT["email"]})
    await client.post("/api/auth/password/reset", json={"token": token_in(sent[0]), "password": "added-password"})
    assert (await client.post("/api/auth/login", json={**ACCOUNT, "password": "added-password"})).status_code == 200
    async with factory() as session:
        assert (await session.scalar(select(User))).google_sub == "google-1"


async def test_unknown_emails_get_the_same_answer_and_inboxes_cannot_be_flooded(mailed):
    app, _, sent = mailed
    client = browser(app)
    assert (await client.post("/api/auth/password/forgot", json={"email": "nobody@example.com"})).json() == {"ok": True}
    assert not sent
    await client.post("/api/auth/register", json=ACCOUNT)
    codes = [(await client.post("/api/auth/password/forgot", json={"email": ACCOUNT["email"]})).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429] and len(sent) == 3


async def test_reset_and_sign_in_tokens_are_not_interchangeable(mailed):
    app, _, sent = mailed
    client = browser(app)
    access = (await client.post("/api/auth/register", json=ACCOUNT)).json()["access_token"]
    assert (await client.post("/api/auth/password/reset", json={"token": access, "password": "other-password"})).status_code == 400
    await client.post("/api/auth/password/forgot", json={"email": ACCOUNT["email"]})
    assert (await browser(app).get("/api/auth/me", headers={"Authorization": f"Bearer {token_in(sent[0])}"})).status_code == 401


async def test_reset_is_off_until_email_is_set_up(sql_app):
    app, _ = sql_app
    assert (await browser(app).post("/api/auth/password/forgot", json={"email": "a@example.com"})).status_code == 503


@pytest.mark.parametrize("port", [465, 587])
async def test_email_is_always_encrypted_and_failures_do_not_raise(test_settings_values, monkeypatch, port):
    steps = []

    class Server:
        def __init__(self, host, port, timeout, context=None): steps.append("tls" if context else "plain")
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def starttls(self, context): steps.append("tls")
        def login(self, *_): steps.append("login")
        def send_message(self, message):
            assert message["To"] == "a@example.com"
            raise OSError("down")

    monkeypatch.setattr(mailer.smtplib, "SMTP", Server)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", Server)
    mailer.send_email(Settings(**test_settings_values, **MAIL, smtp_port=port, _env_file=None), "a@example.com", "Hi", "Text")
    assert steps[-2:] == ["tls", "login"]
