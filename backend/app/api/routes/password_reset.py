from __future__ import annotations

import asyncio

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from jwt import PyJWTError
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.auth import authenticated_response
from backend.app.database import get_session
from backend.app.models import User
from backend.app.security import RESET_TTL_MINUTES, TokenService, hash_password
from backend.app.services.mailer import send_email
from backend.app.services.sign_in_guard import reset_rules

router = APIRouter(prefix="/auth/password", tags=["auth"])


class ForgotPassword(BaseModel):
    email: EmailStr


class ResetPassword(BaseModel):
    token: str = Field(min_length=20, max_length=2000)
    password: str = Field(min_length=8, max_length=128)


@router.post("/forgot")
async def forgot(
    body: ForgotPassword,
    request: Request,
    tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    settings = request.app.state.settings
    if not settings.mail_ready:
        raise HTTPException(503, "Password reset by email isn't available yet. If you used Google before, choose Continue with Google.")
    email = str(body.email).strip().lower()
    guard, rules = request.app.state.sign_in_guard, reset_rules(request, email)
    guard.check(*rules)
    guard.record(*rules)
    user = await session.scalar(select(User).where(User.normalized_email == email))
    if user is not None:
        token = TokenService(settings).issue_reset(user.user_id, user.token_version or 0)
        # After the "#", so the token never reaches server logs or other sites.
        link = f"{str(settings.app_url).rstrip('/')}/reset-password#{token}"
        tasks.add_task(
            send_email, settings, user.email, "Reset your Syllo password",
            f"Someone asked to reset the password for your Syllo account.\n\n"
            f"Choose a new password here. The link works once, for {RESET_TTL_MINUTES} minutes:\n{link}\n\n"
            "If this wasn't you, ignore this email and your password stays the same.\n",
        )
    # The same answer either way, so this can't be used to find out who has an account.
    return {"ok": True}


@router.post("/reset")
async def reset(
    body: ResetPassword,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    expired = HTTPException(400, "This link has expired or was already used. Ask for a new one.")
    try:
        payload = TokenService(request.app.state.settings).decode(body.token, "reset")
    except PyJWTError as exc:
        raise expired from exc
    password_hash = await asyncio.to_thread(hash_password, body.password)
    user = await session.scalar(
        select(User).where(User.user_id == payload["sub"]).with_for_update().execution_options(populate_existing=True)
    )
    if user is None or payload.get("ver") != (user.token_version or 0):
        await session.rollback()
        raise expired
    user.password_hash = password_hash
    # Ends every other sign-in and makes this link, and any other one sent, stop working.
    user.token_version = (user.token_version or 0) + 1
    await session.commit()
    await session.refresh(user)
    return authenticated_response(user, response, request)
