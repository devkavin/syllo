from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from jwt import PyJWTError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_session
from backend.app.models import User
from backend.app.security import TokenService


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    authorization = request.headers.get("Authorization", "")
    token = authorization[7:] if authorization.startswith("Bearer ") else None
    token = token or request.cookies.get("access_token")
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        payload = TokenService(request.app.state.settings).decode(token, "access")
    except PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired token") from exc

    user = await session.get(User, payload["sub"])
    if user is None:
        raise HTTPException(status_code=401, detail="User not found")
    if payload.get("ver", 0) != (user.token_version or 0):
        raise HTTPException(status_code=401, detail="Please sign in again")
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


async def require_owner(request: Request, user: User = Depends(require_admin)) -> User:
    """The one administrator named by ADMIN_EMAIL. Other admins are turned away."""
    owner = request.app.state.settings.admin_email
    if not owner or user.normalized_email != str(owner).strip().lower():
        raise HTTPException(status_code=403, detail="Only the owner can open this page")
    return user
