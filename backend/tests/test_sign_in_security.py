import httpx
import pytest
from fastapi import HTTPException

from backend.app.services.google_oauth import safe_return_path
from backend.app.services.sign_in_guard import SignInGuard

pytestmark = pytest.mark.asyncio
ACCOUNT = {"email": "guarded@example.com", "password": "right-password", "name": "Guarded"}


async def test_password_guessing_is_stopped_without_locking_the_student_out(sql_app):
    app, _ = sql_app
    attacker = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("203.0.113.9", 1)), base_url="http://testserver")
    student = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("198.51.100.4", 1)), base_url="http://testserver")
    assert (await student.post("/api/auth/register", json=ACCOUNT)).status_code == 200
    guess = {"email": ACCOUNT["email"], "password": "wrong"}
    assert [(await attacker.post("/api/auth/login", json=guess)).status_code for _ in range(9)] == [401] * 8 + [429]
    blocked = await attacker.post("/api/auth/login", json={**guess, "password": ACCOUNT["password"]})
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    assert (await student.post("/api/auth/login", json=ACCOUNT)).status_code == 200


async def test_a_correct_password_clears_earlier_mistakes(sql_app):
    app, _ = sql_app
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    await client.post("/api/auth/register", json=ACCOUNT)
    for _ in range(3):
        for _ in range(7):
            assert (await client.post("/api/auth/login", json={**ACCOUNT, "password": "wrong"})).status_code == 401
        assert (await client.post("/api/auth/login", json=ACCOUNT)).status_code == 200


async def test_the_guard_forgets_after_its_window():
    now = [0.0]
    guard, rule = SignInGuard(lambda: now[0]), (("login", "a"), 1, 60)
    guard.record(rule)
    with pytest.raises(HTTPException):
        guard.check(rule)
    now[0] = 61
    guard.check(rule)
    assert not guard.hits


@pytest.mark.parametrize("path", ["//evil.test", "/\\evil.test", "/\t/evil.test", "/\n/evil.test", "https://evil.test", "evil.test"])
async def test_sign_in_never_returns_to_another_site(path):
    assert safe_return_path(path) == "/"


async def test_sign_in_returns_to_our_own_pages():
    assert safe_return_path("/upgrade?plan=scholar") == "/upgrade?plan=scholar"
